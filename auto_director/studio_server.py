# -*- coding: utf-8 -*-
"""绘世出图工作台 · 本地服务（Phase 1：工作流库 API + 静态页面）。"""

import base64
import json
import mimetypes
import os
import re
import sys
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
HTML = HERE / "studio.html"
PORT = 8766

import local_auth as la  # noqa: E402
import studio_workflows as sw  # noqa: E402
import studio_topics as st  # noqa: E402
import studio_tasks as stk  # noqa: E402
import studio_translate as stx  # noqa: E402
import studio_runner as sr  # noqa: E402
import studio_ai as sai  # noqa: E402
import prompt_generator as pg  # noqa: E402
import studio_redraw as srd  # noqa: E402 重绘闭环（阶段 4/5）
import studio_upscale as sup  # noqa: E402 超分队列
import studio_artists as sart  # noqa: E402 画师库
import shortcuts as scuts  # noqa: E402 共享快捷键配置

RUNNER = sr.Runner()

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 模板 PNG 导入允许的来源目录（防任意文件读取链：import_template 会把文件复制进
# workflows/ 目录，随后 /api/workflows/{id}/template-png 又能读回来）
TEMPLATE_ROOTS = [sw.OUTPUT, sw.WF_DIR, Path.home()] + la.env_roots("HUISHI_TEMPLATE_ROOTS")


def comfy_status():
    try:
        with OPENER.open("http://127.0.0.1:8188/system_stats", timeout=2) as r:
            j = json.loads(r.read().decode("utf-8", errors="replace"))
            dev = (j.get("devices") or [{}])[0]
            return {"ok": True, "version": (j.get("system") or {}).get("comfyui_version", ""),
                    "vram_free_gb": round((dev.get("vram_free") or 0) / (1024 ** 3), 2),
                    "vram_total_gb": round((dev.get("vram_total") or 0) / (1024 ** 3), 2)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _provider_options():
    """给任务页「用哪个模型生成」用：只列已填好 Key（或本机 Ollama）的服务商。"""
    out = []
    try:
        cfg = stx.load_config()
    except Exception:
        cfg = {}
    default_provider = str(cfg.get("provider") or "").lower()
    for key, meta in stx.PROVIDERS.items():
        pc = cfg.get(key) or {}
        ready = bool(pc.get("api_key")) if key != "ollama" else True
        out.append({
            "key": key, "label": meta.get("label", key), "ready": ready,
            "model": pc.get("model") or meta.get("model", ""),
            "needs_key": key != "ollama",
            "default": (key == default_provider),
        })
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "AutoDirector/0.1"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path: Path, ctype=None, cache=False):
        try:
            data = path.read_bytes()
        except Exception:
            self.send_error(404)
            return
        ctype = ctype or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=3600" if cache else "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_html(self, path: Path):
        """返回页面 HTML，并把一次性 token 注入 <head>，让页面里的 fetch 自动带上。"""
        try:
            data = la.inject_html(path.read_bytes())
        except Exception:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def read_json(self):
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n > 32 * 1024 * 1024:  # 请求体硬上限，防止超大 body 吃满内存
                return {}
            body = self.rfile.read(n) if n else b""
            return json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            return {}

    # ---------- GET ----------
    def do_GET(self):
        ok, why = la.check(self, write=False)
        if not ok:
            self.send_json({"ok": False, "error": "forbidden: %s" % why}, 403)
            return
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        p = u.path
        try:
            if p in ("/", "/index.html"):
                self.send_html(HTML)
            elif p == "/ui.css":
                self.send_file(HERE.parent / "huishi-ui.css", "text/css; charset=utf-8", cache=True)
            elif p == "/favicon.ico":
                self.send_response(204); self.end_headers()
            elif p == "/api/overview":
                con = st.connect()
                try:
                    ov = sw.overview(con)
                    ov.update(st.counts(con))
                finally:
                    con.close()
                ov["comfy"] = comfy_status()
                ov["phase"] = 2
                self.send_json({"ok": True, **ov})
            elif p == "/api/assets":
                items = st.list_assets(kind=(q.get("kind", [""])[0] or "").strip(),
                                       q=(q.get("q", [""])[0] or "").strip(),
                                       favorite=(q.get("fav", [""])[0] == "1"))
                self.send_json({"ok": True, "total": len(items), "items": items})
            elif re.fullmatch(r"/api/assets/\d+", p):
                a = st.get_asset(int(p.rsplit("/", 1)[1]))
                self.send_json({"ok": bool(a), "item": a})
            elif p == "/api/topics":
                items = st.list_topics(q=(q.get("q", [""])[0] or "").strip(),
                                       status=(q.get("status", [""])[0] or "").strip(),
                                       favorite=(q.get("fav", [""])[0] == "1"))
                self.send_json({"ok": True, "total": len(items), "items": items})
            elif re.fullmatch(r"/api/topics/\d+", p):
                t = st.get_topic(int(p.rsplit("/", 1)[1]))
                self.send_json({"ok": bool(t), "item": t})
            elif p == "/api/settings/translate":
                self.send_json({"ok": True, "settings": stx.public_config()})
            elif p == "/api/shortcuts":
                self.send_json({"ok": True, **scuts.public()})
            elif p == "/api/redraw/config":
                self.send_json({"ok": True, "item": srd.get_config(),
                                "workflows": srd.i2i_workflows(),
                                "targets": [{"key": k, "label": v["label"]} for k, v in pg.TARGETS.items()]})
            elif p == "/api/redraw/queue":
                self.send_json({"ok": True, "items": srd.queue_list(
                    status=(q.get("status") or [""])[0], limit=300)})
            elif p == "/api/redraw/history":
                self.send_json({"ok": True, "items": srd.history_list(limit=300)})
            elif p == "/api/redraw/result-image":
                # 结果图缩略图：run_jobs.output_path 是相对 OUTPUT 的路径，做 containment 校验后返回
                rel = urllib.parse.unquote((q.get("path") or [""])[0])
                src = (srd.OUTPUT / rel).resolve()
                if not rel or not la.path_allowed(src, [srd.OUTPUT]) or not src.is_file():
                    self.send_error(404); return
                self.send_file(src, cache=True)
            elif p == "/api/upscale/config":
                self.send_json({"ok": True, "item": sup.get_config(),
                                "workflows": sup.upscale_workflows()})
            elif p == "/api/upscale/queue":
                self.send_json({"ok": True, "items": sup.queue_list(limit=300)})
            elif p == "/api/upscale/history":
                self.send_json({"ok": True, "items": sup.history_list(limit=300)})
            elif p == "/api/upscale/result-image":
                rel = urllib.parse.unquote((q.get("path") or [""])[0])
                src = (sup.OUTPUT / rel).resolve()
                if not rel or not la.path_allowed(src, [sup.OUTPUT]) or not src.is_file():
                    self.send_error(404); return
                self.send_file(src, cache=True)
            elif p == "/api/artists":
                items = sart.list_artists(q=(q.get("q", [""])[0] or "").strip())
                self.send_json({"ok": True, "total": len(items), "items": items, "limit": sart.MAX_ARTISTS})
            elif p == "/api/artists/export":
                self.send_json({"ok": True, "data": sart.export_data()})
            elif re.fullmatch(r"/api/artists/\d+/image", p):
                aid = int(p.split("/")[3])
                src = sart.image_path(aid).resolve()
                if not la.path_allowed(src, [sart.IMAGE_DIR]) or not src.is_file():
                    self.send_error(404); return
                self.send_file(src, cache=False)
            elif p == "/api/tasks/meta":
                self.send_json({
                    "ok": True,
                    "targets": [{"key": k, "label": v["label"], "desc": v["desc"]} for k, v in pg.TARGETS.items()],
                    "combo_modes": [{"key": k, "label": v} for k, v in stk.COMBO_MODES],
                    "limits": {"max_combos": stk.MAX_COMBOS, "max_variants": stk.MAX_VARIANTS,
                               "max_prompts": stk.MAX_PROMPTS, "max_images": stk.MAX_IMAGES,
                               "max_images_per_prompt": stk.MAX_IMAGES_PER_PROMPT},
                    "aspects": list(getattr(sw.cr, "ASPECTS", []) or []),
                    "statuses": [{"key": k, "label": v} for k, v in stk.TASK_STATUS_LABEL.items()],
                    "providers": _provider_options(),
                })
            elif p == "/api/tasks":
                items = stk.list_tasks(q=(q.get("q", [""])[0] or "").strip(),
                                       status=(q.get("status", [""])[0] or "").strip())
                self.send_json({"ok": True, "total": len(items), "items": items})
            elif re.fullmatch(r"/api/tasks/\d+", p):
                t = stk.get_task(int(p.rsplit("/", 1)[1]))
                self.send_json({"ok": bool(t), "item": t, "error": "" if t else "任务不存在"})
            elif p == "/api/batches":
                self.send_json({"ok": True, "items": RUNNER.list_batches()})
            elif re.fullmatch(r"/api/batches/\d+", p):
                d = RUNNER.batch_detail(int(p.rsplit("/", 1)[1]))
                self.send_json({"ok": bool(d), "item": d, "error": "" if d else "批次不存在"})
            elif p == "/api/runs":
                self.send_json({"ok": True, "items": RUNNER.list_runs(status=(q.get("status", [""])[0] or "").strip())})
            elif re.fullmatch(r"/api/runs/\d+", p):
                d = RUNNER.detail(int(p.rsplit("/", 1)[1]), with_comfy=True)
                self.send_json({"ok": bool(d), "item": d, "error": "" if d else "运行不存在"})
            elif re.fullmatch(r"/api/run-image/\d+/\d+", p):
                rid, jid = p.split("/")[3], p.split("/")[4]
                fp = RUNNER.image_path(int(rid), int(jid))
                if not fp:
                    self.send_error(404)
                else:
                    self.send_file(fp, "image/png", cache=False)
            elif p == "/api/workflows":
                self.api_list(q)
            elif p == "/api/folders":
                self.send_json({"ok": True, "folders": sw.workflow_folders()})
            elif re.fullmatch(r"/api/workflows/\d+", p):
                self.api_detail(int(p.rsplit("/", 1)[1]))
            elif re.fullmatch(r"/api/workflows/\d+/cover", p):
                self.api_cover(int(p.split("/")[3]))
            elif re.fullmatch(r"/api/workflows/\d+/template-png", p):
                self.api_template_png(int(p.split("/")[3]))
            else:
                self.send_error(404)
        except Exception as e:
            try:
                self.send_json({"ok": False, "error": repr(e)}, 500)
            except Exception:
                pass

    def api_list(self, q):
        def one(k):
            return (q.get(k, [""])[0] or "").strip()
        items = sw.list_workflows(q=one("q"), status=one("status"), ready_only=one("ready") == "1", folder=one("folder"))
        self.send_json({"ok": True, "total": len(items), "items": items})

    def api_detail(self, wid):
        wf = sw.get_workflow(wid)
        if not wf:
            self.send_json({"ok": False, "error": "not found"}, 404)
            return
        self.send_json({"ok": True, "item": wf})

    def _wf_file(self, wid, field):
        con = sw.connect()
        try:
            row = con.execute("SELECT * FROM workflows WHERE id = ?", (int(wid),)).fetchone()
        finally:
            con.close()
        if not row:
            return None
        try:
            mapping = json.loads(row["mapping_json"] or "{}")
        except Exception:
            mapping = {}
        if field == "cover":
            rel = mapping.get("cover") or row["template_png"]
        else:
            rel = row["template_png"]
        if not rel:
            return None
        p = (HERE / rel).resolve()
        try:
            p.relative_to(HERE.resolve())
        except Exception:
            return None
        return p if p.exists() else None

    def api_cover(self, wid):
        p = self._wf_file(wid, "cover")
        if not p:
            self.send_error(404); return
        self.send_file(p, "image/jpeg" if p.suffix.lower() in (".jpg", ".jpeg") else "image/png", cache=True)

    def api_template_png(self, wid):
        p = self._wf_file(wid, "template")
        if not p:
            self.send_error(404); return
        self.send_file(p, "image/png", cache=False)

    # ---------- POST ----------
    def do_POST(self):
        ok, why = la.check(self, write=True)
        if not ok:
            self.send_json({"ok": False, "error": "forbidden: %s" % why}, 403)
            return
        u = urllib.parse.urlparse(self.path)
        p = u.path
        try:
            if p == "/api/batches":
                d = self.read_json()
                item, err = RUNNER.start_batch(d.get("items") or [])
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/batches/\d+/skip", p):
                item, err = RUNNER.skip_batch(int(p.split("/")[3]))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/batches/\d+/stop", p):
                item, err = RUNNER.stop_batch(int(p.split("/")[3]))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif p == "/api/runs":
                d = self.read_json()
                item, err = RUNNER.start_run(int(d.get("topic_id") or 0), d.get("mode", "auto"))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/runs/\d+/pause", p):
                item, err = RUNNER.pause_run(int(p.split("/")[3]))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/runs/\d+/resume", p):
                item, err = RUNNER.resume_run(int(p.split("/")[3]))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/runs/\d+/stop", p):
                item, err = RUNNER.stop_run(int(p.split("/")[3]))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/runs/\d+/continue", p):
                d = self.read_json()
                item, err = RUNNER.continue_run(int(p.split("/")[3]), prompts=d.get("prompts") or [], use_bridge=bool(d.get("use_bridge")))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/runs/\d+/retry", p):
                d = self.read_json()
                item, err = RUNNER.retry_job(int(p.split("/")[3]), int(d.get("job_id") or 0))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/runs/\d+/skip", p):
                d = self.read_json()
                item, err = RUNNER.skip_job(int(p.split("/")[3]), int(d.get("job_id") or 0))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif p == "/api/settings/translate":
                d = self.read_json()
                try:
                    stx.save_config(d)
                except ValueError as e:
                    self.send_json({"ok": False, "error": str(e)}, 400); return
                self.send_json({"ok": True, "settings": stx.public_config()})
            elif p == "/api/shortcuts":
                d = self.read_json()
                ok, res = scuts.save(d)
                self.send_json({"ok": ok, "error": res if not ok else None, **scuts.public()})
            elif p == "/api/shortcuts/reset":
                ok, res = scuts.reset()
                self.send_json({"ok": ok, "error": res if not ok else None, **scuts.public()})
            elif p == "/api/artists":
                d = self.read_json()
                res = sart.add_artists(d.get("names", d.get("name", "")), note=d.get("note", ""))
                self.send_json(res)
            elif p == "/api/artists/import":
                res = sart.import_data(self.read_json())
                self.send_json(res)
            elif re.fullmatch(r"/api/artists/\d+/update", p):
                item, err = sart.update_artist(int(p.split("/")[3]), self.read_json())
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/artists/\d+/delete", p):
                self.send_json({"ok": sart.delete_artist(int(p.split("/")[3]))})
            elif re.fullmatch(r"/api/artists/\d+/image", p):
                aid = int(p.split("/")[3])
                d = self.read_json()
                raw = b""
                try:
                    b64 = str(d.get("data", "") or "")
                    if "," in b64[:100] and b64.strip().startswith("data:"):
                        b64 = b64.split(",", 1)[1]
                    raw = base64.b64decode(b64, validate=True)
                except Exception:
                    raw = b""
                ok, err = sart.save_image(aid, raw)
                self.send_json({"ok": ok, "error": err})
            elif re.fullmatch(r"/api/artists/\d+/image/remove", p):
                self.send_json({"ok": sart.remove_image(int(p.split("/")[3]))})
            elif p == "/api/tasks/estimate":
                self.send_json(stk.estimate(self.read_json()))
            elif re.fullmatch(r"/api/tasks/\d+/duplicate", p):
                item, err = stk.duplicate_task(int(p.split("/")[3]))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif p == "/api/tasks":
                d = self.read_json()
                item, err = stk.save_task(d)
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/tasks/\d+/delete", p):
                stk.delete_task(int(p.split("/")[3]))
                self.send_json({"ok": True})
            elif re.fullmatch(r"/api/tasks/\d+/generate", p):
                d = self.read_json()
                prov = str(d.get("provider") or "").strip().lower() or None
                if prov and prov not in stx.PROVIDERS:
                    self.send_json({"ok": False, "error": "未知服务商：%s" % prov, "item": None})
                    return
                item, err = stk.generate_prompts(int(p.split("/")[3]), use_llm=bool(d.get("use_llm", True)),
                                                 provider=prov)
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/tasks/\d+/start", p):
                item, err = RUNNER.start_task_run(int(p.split("/")[3]))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            # ---------- 重绘闭环 ----------
            elif p == "/api/redraw/config":
                d = self.read_json()
                item, err = srd.save_config(d)
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/redraw/\d+/to-zh", p):
                item, err = srd.to_zh(int(p.split("/")[3]))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/redraw/\d+/to-target", p):
                d = self.read_json()
                item, err = srd.to_target(int(p.split("/")[3]), zh_text=d.get("zh_prompt"),
                                          target=d.get("target"), provider=d.get("provider"))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/redraw/\d+/update", p):
                d = self.read_json()
                item, err = srd.queue_update(int(p.split("/")[3]), d)
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/redraw/\d+/remove", p):
                self.send_json(srd.queue_remove(int(p.split("/")[3])))
            elif re.fullmatch(r"/api/redraw/\d+/finish", p):
                item, err = srd.queue_finish(int(p.split("/")[3]))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif p == "/api/redraw/clear-done":
                self.send_json(srd.queue_clear_done())
            elif re.fullmatch(r"/api/redraw/history/\d+/remove", p):
                srd.history_remove(int(p.split("/")[4]))
                self.send_json({"ok": True})
            elif p == "/api/redraw/history/clear":
                self.send_json({"ok": True, "deleted": srd.history_clear()})
            elif p == "/api/redraw/start":
                d = self.read_json()
                cfg = srd.get_config()
                # 允许前端临时覆盖配置（如这次选的工作流/denoise）
                for k in srd.CONFIG_ALLOWED:
                    if k in d:
                        cfg[k] = d[k]
                ids = d.get("ids") or []
                items = [x for x in srd.queue_list(limit=1000)
                         if (not ids or x["id"] in ids) and x["status"] == "ready"
                         and x.get("new_prompt")]
                if not items:
                    self.send_json({"ok": False, "error": "没有已确认的重绘项；先把项转成目标模型提示词并确认"}); return
                run_items = []
                for x in items:
                    run_items.append({
                        "image_path": x["image_path"], "prompt": x["new_prompt"],
                        "prompt_zh": x["zh_prompt"], "negative": x["new_negative"],
                        "aspect": "", "redraw_queue_id": x["id"],
                    })
                run, err = RUNNER.start_redraw_run(run_items, cfg)
                if run:
                    for x in items:
                        srd.queue_mark_run(x["id"], run["run"]["id"], "running")
                self.send_json({"ok": bool(run), "error": err,
                                "item": run, "queued": len(items)})
            # ---------- 超分队列 ----------
            elif p == "/api/upscale/config":
                d = self.read_json()
                item, err = sup.save_config(d)
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/upscale/\d+/remove", p):
                self.send_json(sup.queue_remove(int(p.split("/")[3])))
            elif re.fullmatch(r"/api/upscale/\d+/finish", p):
                item, err = sup.queue_finish(int(p.split("/")[3]))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif p == "/api/upscale/clear-done":
                self.send_json(sup.queue_clear_done())
            elif re.fullmatch(r"/api/upscale/history/\d+/remove", p):
                sup.history_remove(int(p.split("/")[4]))
                self.send_json({"ok": True})
            elif p == "/api/upscale/history/clear":
                self.send_json({"ok": True, "deleted": sup.history_clear()})
            elif p == "/api/upscale/start":
                d = self.read_json()
                cfg = sup.get_config()
                for k in sup.CONFIG_ALLOWED:
                    if k in d:
                        cfg[k] = d[k]
                ids = d.get("ids") or []
                items = [x for x in sup.queue_list(limit=1000)
                         if (not ids or x["id"] in ids) and x["status"] == "pending"]
                if not items:
                    self.send_json({"ok": False, "error": "没有待超分的项"}); return
                run_items = [{"image_path": x["image_path"], "upscale_queue_id": x["id"]} for x in items]
                run, err = RUNNER.start_upscale_run(run_items, cfg)
                if run:
                    for x in items:
                        sup.queue_mark_run(x["id"], run["run"]["id"], "running")
                self.send_json({"ok": bool(run), "error": err,
                                "item": run, "queued": len(items)})
            elif re.fullmatch(r"/api/tasks/\d+/prompts/add", p):
                d = self.read_json()
                item, err = stk.add_prompt(int(p.split("/")[3]), d.get("prompt", ""), d.get("negative", ""),
                                           d.get("combo_label", "手动添加"))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/tasks/\d+/prompts/\d+/update", p):
                d = self.read_json()
                item, err = stk.update_prompt(int(p.split("/")[5]), d.get("prompt"), d.get("negative"))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/tasks/\d+/prompts/\d+/delete", p):
                ok, err = stk.delete_prompt(int(p.split("/")[5]))
                self.send_json({"ok": ok, "error": err})
            elif p == "/api/translate/test":
                self.send_json({"ok": True, **stx.test_translation()})
            elif p == "/api/translate/cache/clear":
                n = stx.clear_cache()
                self.send_json({"ok": True, "cleared": n})
            elif p == "/api/translate":
                d = self.read_json()
                text = d.get("text", "")
                direction = d.get("direction", "zh2en")
                gl = d.get("glossary", "")
                if direction == "zh2en" and not gl:
                    try:
                        con = st.connect()
                        try:
                            gl = stx.glossary_from_assets(con, text=text)
                        finally:
                            con.close()
                    except Exception:
                        gl = ""
                out = stx.translate(text, direction, gl)
                self.send_json({"ok": bool(out), "text": out, "error": "" if out else "翻译失败（Ollama 未就绪）"})
            elif p == "/api/assets":
                d = self.read_json()
                item, err = st.save_asset(d)
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/assets/\d+/delete", p):
                aid = int(p.split("/")[3]); d = self.read_json()
                ok, err, refs = st.delete_asset(aid, force=bool(d.get("force")))
                self.send_json({"ok": ok, "error": err, "topics": refs})
            elif p == "/api/topics":
                d = self.read_json()
                item, err = st.save_topic(d, regen=bool(d.get("regen")))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif p == "/api/topics/preview":
                d = self.read_json()
                self.send_json({"ok": True, **st.preview_topic(d)})
            elif p == "/api/topics/ai-complete":
                d = self.read_json()
                item, err = sai.complete_topic(d)
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/topics/\d+/regenerate", p):
                tid = int(p.split("/")[3])
                item, err = st.regenerate_variants(tid)
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/topics/\d+/duplicate", p):
                tid = int(p.split("/")[3])
                item, err = st.duplicate_topic(tid)
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/topics/\d+/delete", p):
                tid = int(p.split("/")[3])
                st.delete_topic(tid)
                self.send_json({"ok": True})
            elif re.fullmatch(r"/api/topics/\d+/flags", p):
                tid = int(p.split("/")[3]); d = self.read_json()
                item = st.set_topic_flags(tid, favorite=d.get("favorite"), status=d.get("status"))
                self.send_json({"ok": bool(item), "item": item})
            elif re.fullmatch(r"/api/topics/\d+/variants", p):
                tid = int(p.split("/")[3]); d = self.read_json()
                item, err = st.add_variants(tid, d.get("lines", ""), source=d.get("source", "导演"))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/variants/\d+/delete", p):
                vid = int(p.split("/")[3])
                st.delete_variant(vid)
                self.send_json({"ok": True})
            elif p == "/api/workflows/rescan":
                n = sw.scan_workflows()
                self.send_json({"ok": True, "count": n})
            elif re.fullmatch(r"/api/workflows/\d+/status", p):
                wid = int(p.split("/")[3]); d = self.read_json()
                ok, err = sw.set_status(wid, d.get("status", ""))
                self.send_json({"ok": ok, "error": err, "item": sw.get_workflow(wid) if ok else None})
            elif re.fullmatch(r"/api/workflows/\d+/meta", p):
                wid = int(p.split("/")[3]); d = self.read_json()
                sw.update_meta(wid, d.get("display_name"), d.get("tags"), d.get("notes"), d.get("seed_mode"), d.get("seed_value"))
                self.send_json({"ok": True, "item": sw.get_workflow(wid)})
            elif re.fullmatch(r"/api/workflows/\d+/template", p):
                wid = int(p.split("/")[3]); d = self.read_json()
                png_path = str(d.get("png_path") or "").strip()
                if png_path and not la.path_allowed(png_path, TEMPLATE_ROOTS):
                    self.send_json({"ok": False, "error": "该 PNG 不在允许的目录内（仅限 ComfyUI 输出目录、"
                                                              "工作流库目录和用户主目录；其他目录请设置环境变量 "
                                                              "HUISHI_TEMPLATE_ROOTS）", "item": None}, 400)
                    return
                item, err = sw.import_template(wid, png_path=png_path, latest=bool(d.get("latest")),
                                               output_nodes=d.get("output_nodes"))
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/workflows/\d+/outputs", p):
                wid = int(p.split("/")[3]); d = self.read_json()
                item, err = sw.set_outputs(wid, d.get("output_nodes") or [])
                self.send_json({"ok": bool(item), "error": err, "item": item})
            elif re.fullmatch(r"/api/workflows/\d+/dry-run", p):
                wid = int(p.split("/")[3]); d = self.read_json()
                summary, err = sw.dry_run(wid, prompt=d.get("prompt", ""), seed=d.get("seed", "random"),
                                          aspect=d.get("aspect", ""), megapixels=d.get("megapixels", 0) or 0,
                                          loras=d.get("loras") or None, prefix=d.get("prefix") or "DRYRUN",
                                          input_image=d.get("input_image") or None)
                self.send_json({"ok": bool(summary), "error": err, "summary": summary})
            elif re.fullmatch(r"/api/workflows/\d+/open-folder", p):
                wid = int(p.split("/")[3])
                wf = sw.get_workflow(wid)
                if not wf:
                    self.send_json({"ok": False, "error": "not found"}, 404); return
                # 限定只能打开工作流库目录 / ComfyUI 工作流目录内的文件夹，
                # 防止数据库行被污染后变成"打开任意目录"
                target = Path(wf["path"]).resolve()
                if not la.path_allowed(target, [sw.WF_DIR, sw.COMFY_WF]):
                    self.send_json({"ok": False, "error": "forbidden"}, 403); return
                folder = str(target.parent)
                try:
                    os.startfile(folder)
                    self.send_json({"ok": True, "folder": folder})
                except Exception as e:
                    self.send_json({"ok": False, "error": str(e)})
            else:
                self.send_error(404)
        except Exception as e:
            try:
                self.send_json({"ok": False, "error": repr(e)}, 500)
            except Exception:
                pass


class ReuseServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def make_server(port=PORT):
    return ReuseServer(("127.0.0.1", port), Handler)


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args()
    sw.scan_workflows()
    httpd = make_server(args.port)
    print("studio serving http://127.0.0.1:%d/" % args.port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
