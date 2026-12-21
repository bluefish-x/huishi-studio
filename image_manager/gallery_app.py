# -*- coding: utf-8 -*-
"""绘世图片库 · 桌面应用（pywebview 原生窗口）。

双击「绘世图片库」快捷方式即可：不需要打开浏览器，界面在独立窗口里。
内部仍使用本地 127.0.0.1:8765 的数据与接口；窗口关闭后退出。
"""

import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent

# 无控制台启动（pythonw / 快捷方式）时必须在 import webview 之前把 stdout/stderr
# 重定向到文件；否则 pywebview 只起本地服务、窗口不出现。这里统一重定向到 app.log。
try:
    _log = open(HERE / "app.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = _log
    sys.stderr = _log
except Exception:
    pass

import webview  # noqa: E402
sys.path.insert(0, str(HERE))
import gallery_server as gs  # noqa: E402

PORT = 8765
URL = f"http://127.0.0.1:{PORT}/"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def server_ready():
    """健康检查。优先打轻量的 /api/ping（不触发任何数据库查询）；
    如果对面是还没升级的旧服务（没有 ping），回退到 /api/facets。"""
    for ep in ("api/ping", "api/facets"):
        try:
            with OPENER.open(URL + ep, timeout=1.0) as r:
                return r.status == 200
        except Exception:
            continue
    return False


def ensure_index():
    if not gs.DB.exists():
        import subprocess
        subprocess.run([sys.executable, str(gs.INDEX_SCRIPT), "--output", str(gs.OUTPUT)], check=False)


def start_server():
    """如果 8765 没在运行，就在本进程里启动；已经有人启动就直接用。"""
    if server_ready():
        return None
    ensure_index()
    from http.server import ThreadingHTTPServer

    class ReuseServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    try:
        httpd = ReuseServer(("127.0.0.1", PORT), gs.Handler)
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


def _find_window(title="绘世图片库"):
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
        hwnd = _find_window()
        if not hwnd:
            return False
        light = (theme == 'light')
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE
            v = ctypes.c_int(0 if light else 1)
            dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
        # COLORREF = 0x00BBGGRR；浅色对齐页面 --surface-1 / --border / --text-1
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
    """设置 Windows 标题栏颜色（随主题）并设置相册图标。"""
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
            hwnd = user32.FindWindowW(None, "绘世图片库")
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd:
            return

        # 初始按深色；页面就绪后会用真实主题回调 apply_caption_theme 覆盖
        apply_caption_theme('dark')

        # 窗口 / 任务栏图标：经典“相册”（山 + 太阳）
        ico = str(HERE / "gallery.ico")
        if os.path.exists(ico):
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x10
            WM_SETICON = 0x0080
            for size, which in ((32, 1), (16, 0)):
                hicon = user32.LoadImageW(None, ico, IMAGE_ICON, size, size, LR_LOADFROMFILE)
                if hicon:
                    user32.SendMessageW(hwnd, WM_SETICON, which, hicon)

        # 触发重绘边框，并确保默认“不置顶”
        SWP = 0x0001 | 0x0002 | 0x0010 | 0x0020
        user32.SetWindowPos(hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, SWP)
    except Exception:
        pass


class AppApi:
    """暴露给页面 JS 的接口：切换窗口置顶、选择要切图的本地图片。"""

    def __init__(self):
        self._on_top = False
        # 注意：这里必须是 _win，不能叫 _window —— 同名的 _window() 方法会被它覆盖，
        # 之前就是因为这个导致 set_on_top() 里 self._window() 抛 TypeError 被静默吞掉。
        self._win = None

    def pick_image(self):
        """打开原生文件选择器，返回所选图片的绝对路径；取消返回 None。"""
        try:
            win = self._win or (webview.windows[0] if getattr(webview, "windows", None) else None)
            if win is None:
                return None
            try:
                dialog_type = webview.FileDialog.OPEN
            except Exception:
                dialog_type = webview.OPEN_DIALOG
            res = win.create_file_dialog(
                dialog_type,
                allow_multiple=False,
                file_types=("图片 (*.png;*.jpg;*.jpeg;*.webp;*.bmp)", "所有文件 (*.*)"),
            )
            if not res:
                return None
            if isinstance(res, (list, tuple)):
                return str(res[0]) if res else None
            return str(res)
        except Exception as e:
            print("[AppApi] pick_image 失败：%r" % (e,), file=sys.stderr)
            return None

    def _find_hwnd(self):
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.FindWindowW.restype = ctypes.c_void_p
            user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
            return user32.FindWindowW(None, "绘世图片库")
        except Exception as e:
            print("[AppApi] _find_hwnd 失败：%r" % (e,), file=sys.stderr)
            return None

    def set_on_top(self, on=True):
        try:
            import ctypes
            hwnd = self._find_hwnd()
            if not hwnd:
                print("[AppApi] set_on_top：找不到窗口句柄", file=sys.stderr)
                return False
            on = bool(on)
            user32 = ctypes.windll.user32
            user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            after = ctypes.c_void_p(-1 if on else -2)  # HWND_TOPMOST / HWND_NOTOPMOST
            user32.SetWindowPos(hwnd, after, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            self._on_top = on
            return on
        except Exception as e:
            print("[AppApi] set_on_top 失败：%r" % (e,), file=sys.stderr)
            return False

    def is_on_top(self):
        return self._on_top

    def set_theme(self, theme):
        """网页切换主题时回调：同步 Windows 原生窗口标题栏颜色。"""
        return apply_caption_theme('light' if theme == 'light' else 'dark')


def main():
    start_server()
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HuishiGallery.App")
    except Exception:
        pass
    api = AppApi()
    window = webview.create_window(
        "绘世图片库",
        URL,
        width=1500,
        height=950,
        min_size=(1000, 640),
        background_color="#0f1116",
        text_select=True,
        confirm_close=False,
        js_api=api,
    )
    api._win = window
    storage = HERE / "webview_data"
    storage.mkdir(exist_ok=True)
    icon = HERE / "gallery.ico"
    webview.start(
        apply_window_style,
        private_mode=False,
        storage_path=str(storage),
        icon=str(icon) if icon.exists() else None,
    )


if __name__ == "__main__":
    main()
