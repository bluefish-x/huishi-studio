# -*- coding: utf-8 -*-
"""绘世出图工作台 · 桌面应用（pywebview）。Phase 1：应用骨架 + 工作流库。"""

import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent

# pythonw 无控制台：必须在 import webview 前重定向 stdout/stderr
try:
    _log = open(HERE / "studio_app.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = _log
    sys.stderr = _log
except Exception:
    pass

import webview  # noqa: E402

sys.path.insert(0, str(HERE))
import studio_workflows as sw  # noqa: E402
import studio_server as ss  # noqa: E402

TITLE = "绘世出图工作台"
PORT = 8766
URL = f"http://127.0.0.1:{PORT}/"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
GALLERY_PORT = 8775
PROMPTLAB_PORT = 8777


def _port_ready(port, path):
    try:
        with OPENER.open(f"http://127.0.0.1:{port}/{path}", timeout=1.0) as r:
            return r.status == 200
    except Exception:
        return False


def start_side_servers():
    """顺带拉起图片库（8775）和提示词生成器（8777），供工作台里的 iframe 使用。

    这里刻意使用与独立启动不同的端口（各服务默认 8765 / 8767），
    避免与用户单独打开的桌面窗口或浏览器版抢端口；studio.html 的 EMBED 与之配套。

    任一个起不来都不影响工作台本身——对应页面会显示「未启动」提示。
    """
    from http.server import ThreadingHTTPServer
    started = []
    # 提示词生成器：同目录
    try:
        if not _port_ready(PROMPTLAB_PORT, "api/config"):
            import prompt_generator as pg
            httpd = ThreadingHTTPServer(("127.0.0.1", PROMPTLAB_PORT), pg.Handler)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            started.append("提示词生成器 :%d" % PROMPTLAB_PORT)
    except Exception as e:
        print("[studio_app] 提示词生成器未启动：%r" % (e,))
    # 图片库：在 ../image_manager
    try:
        if not _port_ready(GALLERY_PORT, "api/facets"):
            side = HERE.parent / "image_manager"
            if not (side / "gallery_server.py").exists():
                raise RuntimeError("找不到 image_manager/gallery_server.py")
            if str(side) not in sys.path:
                sys.path.insert(0, str(side))
            import gallery_server as gs
            if not gs.DB.exists():
                import subprocess
                subprocess.run([sys.executable, str(gs.INDEX_SCRIPT), "--output", str(gs.OUTPUT)], check=False)

            class _Reuse(ThreadingHTTPServer):
                allow_reuse_address = True
                daemon_threads = True

            httpd = _Reuse(("127.0.0.1", GALLERY_PORT), gs.Handler)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            started.append("图片库 :%d" % GALLERY_PORT)
    except Exception as e:
        print("[studio_app] 图片库未启动：%r" % (e,))
    if started:
        print("[studio_app] 已启动：" + "、".join(started))


def server_ready():
    try:
        with OPENER.open(URL + "api/overview", timeout=1.0) as r:
            return r.status == 200
    except Exception:
        return False


def start_server():
    if server_ready():
        return None
    sw.scan_workflows()
    try:
        httpd = ss.make_server(PORT)
    except OSError:
        for _ in range(40):
            if server_ready():
                return None
            time.sleep(0.2)
        return None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    for _ in range(60):
        if server_ready():
            break
        time.sleep(0.1)
    return httpd


def _find_window(title):
    import ctypes
    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = ctypes.c_void_p
    user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    return user32.FindWindowW(None, title)


def apply_caption_theme(theme):
    """按主题设置 Windows 原生标题栏/边框/标题文字颜色（DWM）。"""
    try:
        import ctypes
        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
        hwnd = _find_window(TITLE)
        if not hwnd:
            return False
        light = (theme == 'light')
        # DWMWA_USE_IMMERSIVE_DARK_MODE（20 新 / 19 旧）
        for attr in (20, 19):
            v = ctypes.c_int(0 if light else 1)
            dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
        # COLORREF = 0x00BBGGRR。浅色对齐页面 --surface-1 / --border / --text-1；深色维持原样。
        caption, border, text = (
            (0x00FAF7F6, 0x00EAE3DF, 0x00261B16) if light
            else (0x000000, 0x000000, 0xFFFFFF)
        )
        for attr, val in ((35, caption), (34, border), (36, text)):
            v = ctypes.c_int(val)
            dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
        return True
    except Exception:
        return False


def apply_window_style():
    try:
        import ctypes
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        user32.FindWindowW.restype = ctypes.c_void_p
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        dwmapi.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        hwnd = None
        for _ in range(100):
            hwnd = user32.FindWindowW(None, TITLE)
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd:
            return
        # 启动初始按深色；网页就绪后会用真实主题回调 apply_caption_theme 覆盖
        apply_caption_theme('dark')
        ico = str(HERE / "studio.ico")
        if os.path.exists(ico):
            for size, which in ((32, 1), (16, 0)):
                hicon = user32.LoadImageW(None, ico, 1, size, size, 0x10)
                if hicon:
                    user32.SendMessageW(hwnd, 0x0080, which, hicon)
        user32.SetWindowPos(hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0020)
    except Exception:
        pass


class AppApi:
    def __init__(self):
        self._on_top = False

    def _window(self):
        return webview.windows[0] if webview.windows else None

    def pick_png(self):
        try:
            w = self._window()
            if not w:
                return ""
            res = w.create_file_dialog(webview.OPEN_DIALOG, file_types=("PNG 图片 (*.png)",))
            if res and len(res) > 0:
                return res[0]
        except Exception:
            pass
        return ""

    def set_on_top(self, on=True):
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.FindWindowW.restype = ctypes.c_void_p
            user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
            hwnd = user32.FindWindowW(None, TITLE)
            if not hwnd:
                return False
            on = bool(on)
            user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-1 if on else -2), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            self._on_top = on
            return on
        except Exception:
            return False

    def is_on_top(self):
        return self._on_top

    def set_theme(self, theme):
        """网页切换主题时回调：同步 Windows 原生窗口标题栏颜色。"""
        return apply_caption_theme('light' if theme == 'light' else 'dark')


def main():
    start_server()
    start_side_servers()
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HuishiAutoDirector.App")
    except Exception:
        pass
    # 可选启动参数（调试/直达页面）：--page workflows / --detail 48
    url = URL
    page = detail = topic = ""
    for i, a in enumerate(sys.argv):
        if a == "--page" and i + 1 < len(sys.argv):
            page = sys.argv[i + 1]
        elif a == "--detail" and i + 1 < len(sys.argv):
            detail = sys.argv[i + 1]
        elif a == "--topic" and i + 1 < len(sys.argv):
            topic = sys.argv[i + 1]
    if topic:
        url += "#topic=" + topic
    elif detail:
        url += "#detail=" + detail
    elif page:
        url += "#page=" + page
    webview.create_window(
        TITLE, url, width=1500, height=950, min_size=(1000, 640),
        background_color="#0f1116", text_select=True, confirm_close=False, js_api=AppApi(),
    )
    storage = HERE / "studio_webview_data"
    storage.mkdir(exist_ok=True)
    icon = HERE / "studio.ico"
    webview.start(apply_window_style, private_mode=False, storage_path=str(storage),
                  icon=str(icon) if icon.exists() else None)


if __name__ == "__main__":
    main()
