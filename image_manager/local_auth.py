# -*- coding: utf-8 -*-
"""本地 HTTP 服务的最小安全防护（图片库 / 工作台 / 提示词生成器共用）。

背景：三个服务都绑在 127.0.0.1 且原本零鉴权。本机任意网页都可以用 CSRF 触发它们的
POST 接口（读任意本地图片、os.startfile 打开任意目录、改写翻译服务的 base_url 从而
骗走 API Key）。这里补三道防线：

1. Host 校验 —— 只接受回环地址的 Host 头，挡掉 DNS rebinding（攻击者把自己的域名
   解析到 127.0.0.1 后就能同源读取接口返回）。
2. Origin / Referer 校验 —— POST 必须来自本机页面。
3. 一次性 token —— POST 必须带 `X-Huishi-Token` 头（或 `?t=` 查询参数）。token 落盘到
   本目录 `.session_token`，同一台机器上多个进程（图片库 + 工作台同时开）共用一份；
   服务端在返回 HTML 时把 token 注入页面，页面里的 fetch 被自动包一层加上该头。

注意：token 只保护「写操作 + 会外泄的 POST」。GET 的 JSON 接口仍只靠 Host/同源策略保护
——因为 <img> 之类的标签拿不到 token，强制要求会打断图片显示。

环境变量：
  HUISHI_ALLOWED_HOSTS  额外允许的 Host（逗号/分号分隔），仅在确实要局域网访问时设置
  HUISHI_SPLIT_ROOTS    /api/split 额外允许的目录
  HUISHI_TEMPLATE_ROOTS 模板 PNG 导入额外允许的目录
"""

import hmac
import json
import os
import secrets
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
TOKEN_FILE = HERE / ".session_token"
TOKEN_HEADER = "X-Huishi-Token"

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


# ---------------- token ----------------

def load_token():
    """读取或生成一次性 token。失败时退化为进程内随机 token（重启后页面需刷新）。"""
    try:
        if TOKEN_FILE.exists():
            t = TOKEN_FILE.read_text(encoding="utf-8").strip()
            if len(t) >= 32:
                return t
    except Exception:
        pass
    t = secrets.token_urlsafe(32)
    try:
        TOKEN_FILE.write_text(t, encoding="utf-8")
        try:
            os.chmod(str(TOKEN_FILE), 0o600)
        except Exception:
            pass
    except Exception:
        pass
    return t


TOKEN = load_token()


def token_ok(value):
    return bool(value) and hmac.compare_digest(str(value), TOKEN)


# ---------------- Host / Origin ----------------

def _extra_hosts():
    raw = os.environ.get("HUISHI_ALLOWED_HOSTS", "")
    return {x.strip().lower() for x in raw.replace(";", ",").split(",") if x.strip()}


def _host_only(netloc):
    """去掉端口，只留主机名；IPv6 字面量保留方括号。"""
    h = (netloc or "").strip().lower()
    if not h:
        return ""
    if h.startswith("["):
        end = h.find("]")
        return h[:end + 1] if end > 0 else h
    if h.count(":") == 1:
        return h.rsplit(":", 1)[0]
    return h


def _host_allowed(host):
    return host in LOOPBACK_HOSTS or host in _extra_hosts()


def host_ok(host_header):
    h = _host_only(host_header)
    return bool(h) and _host_allowed(h)


def origin_ok(origin, referer):
    """Origin / Referer 只要出现就必须指向本机；两个都没带也放行（token 才是主防线）。"""
    for raw in (origin, referer):
        raw = (raw or "").strip()
        if not raw:
            continue
        try:
            u = urlsplit(raw)
        except Exception:
            return False
        if u.scheme not in ("http", "https"):
            return False
        if not _host_allowed(_host_only(u.netloc)):
            return False
    return True


# ---------------- 统一入口 ----------------

def check(handler, write=False):
    """校验一个请求。返回 (是否放行, 拒绝原因)。

    write=True 用于 POST：额外要求 Origin/Referer 合法且携带正确 token。
    """
    if not host_ok(handler.headers.get("Host")):
        return False, "bad host"
    if not write:
        return True, ""
    if not origin_ok(handler.headers.get("Origin"), handler.headers.get("Referer")):
        return False, "bad origin"
    tok = handler.headers.get(TOKEN_HEADER) or ""
    if not tok:
        try:
            tok = (parse_qs(urlsplit(handler.path).query).get("t") or [""])[0]
        except Exception:
            tok = ""
    if not token_ok(tok):
        return False, "bad token"
    return True, ""


# ---------------- HTML 注入 ----------------

def bootstrap_script():
    """注入到页面 <head> 最前面：给同源 fetch 自动补 token 头，业务代码零改动。"""
    return (
        "<script>(function(){var T=%s;window.__HUISHI_TOKEN__=T;var f=window.fetch;"
        "window.fetch=function(i,o){try{var u=(typeof i==='string')?i:((i&&i.url)||'');"
        "if(u.indexOf('http')!==0||u.indexOf(location.origin)===0){o=o||{};"
        "var h=new Headers(o.headers||{});if(!h.has('%s'))h.set('%s',T);o.headers=h;}}catch(e){}"
        "return f.call(this,i,o);};})();</script>\n"
        % (json.dumps(TOKEN), TOKEN_HEADER, TOKEN_HEADER)
    )


def inject_html(data):
    """把 bootstrap 脚本插到 <head> 之后（找不到 <head> 就插到最前面）。"""
    if isinstance(data, str):
        data = data.encode("utf-8")
    boot = bootstrap_script().encode("utf-8")
    low = data.lower()
    i = low.find(b"<head>")
    if i >= 0:
        j = i + len(b"<head>")
        return data[:j] + b"\n" + boot + data[j:]
    return boot + data


# ---------------- 路径白名单 ----------------

def env_roots(name):
    raw = os.environ.get(name, "")
    return [Path(x.strip()) for x in raw.replace(";", ",").split(",") if x.strip()]


def path_allowed(path, roots):
    """path 是否落在 roots 中任意一个目录之下（解析符号链接后比较）。"""
    try:
        rp = Path(str(path)).expanduser().resolve()
    except Exception:
        return False
    for root in roots:
        if not root:
            continue
        try:
            rp.relative_to(Path(str(root)).expanduser().resolve())
            return True
        except Exception:
            continue
    return False
