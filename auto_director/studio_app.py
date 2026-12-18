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
        for attr in (20, 19):
            v = ctypes.c_int(1)
            dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
        for attr, val in ((35, 0x000000), (34, 0x000000), (36, 0xFFFFFF)):
            v = ctypes.c_int(val)
            dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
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


def main():
    start_server()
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
