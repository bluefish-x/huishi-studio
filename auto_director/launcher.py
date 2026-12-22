# -*- coding: utf-8 -*-
"""绘世工作台启动器：确保原生窗口可见，并能自愈僵死进程。

由 start_studio.vbs 调用。判断逻辑：
  1. 端口通 + 窗口可见  -> 激活窗口后退出
  2. 端口通 + 窗口不可见 -> 判定为僵死进程，清理后重新启动
  3. 端口不通           -> 直接启动
"""
import ctypes
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "绘世出图工作台"
URL = "http://127.0.0.1:8766/"
APP = HERE / "studio_app.py"

# pythonw 启动时 sys.executable 即 pythonw.exe，无控制台
PYW = sys.executable
# 独立进程组，启动器退出后应用继续运行
DETACHED = 0x00000008 | 0x00000200


def server_up():
    try:
        with urllib.request.urlopen(URL, timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def visible_windows():
    """枚举当前可见、标题精确匹配的工作台窗口句柄"""
    u = ctypes.windll.user32
    result = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(hwnd, _):
        if not u.IsWindowVisible(hwnd):
            return True
        n = u.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, buf, n + 1)
        if buf.value == TITLE:
            result.append(hwnd)
        return True

    u.EnumWindows(EnumProc(cb), 0)
    return result


def window_visible():
    """存在至少一个可见的工作台窗口"""
    return len(visible_windows()) > 0


def activate_window():
    """激活可见窗口；若只有隐藏窗口则恢复它。返回是否成功"""
    u = ctypes.windll.user32
    wins = visible_windows()
    if not wins:
        # 没有可见窗口：尝试找隐藏的同名窗口并恢复
        EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        hidden = []

        def cb(hwnd, _):
            n = u.GetWindowTextLengthW(hwnd)
            if n == 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value == TITLE:
                hidden.append(hwnd)
            return True

        u.EnumWindows(EnumProc(cb), 0)
        if not hidden:
            return False
        wins = hidden
    h = wins[0]
    u.ShowWindow(h, 9)  # SW_RESTORE：从最小化/隐藏恢复
    # 绕过 Windows 前台锁定：先模拟一次 Alt 按下
    u.keybd_event(0x12, 0, 0, 0)
    u.SetForegroundWindow(h)
    u.keybd_event(0x12, 0, 2, 0)
    return True


def pid_on_port(port):
    """找出监听指定端口的进程 PID"""
    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True, timeout=8,
        ).stdout.decode("utf-8", errors="replace")
        for line in out.splitlines():
            p = line.split()
            if len(p) >= 5 and p[1].endswith(":" + str(port)) and p[3].upper() == "LISTENING":
                try:
                    return int(p[4])
                except ValueError:
                    pass
    except Exception:
        pass
    return None


def kill_stale():
    """清理僵死进程：只杀监听 8766 的那个，避免误伤其他 python 进程"""
    pid = pid_on_port(8766)
    if pid:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=8)
    for _ in range(20):
        if not server_up():
            return True
        time.sleep(0.2)
    return not server_up()


def launch():
    subprocess.Popen(
        [PYW, "-E", "-s", str(APP)],
        creationflags=DETACHED,
        cwd=str(HERE),
    )


def main():
    if server_up():
        if window_visible():
            activate_window()
            return
        # 端口活着但窗口不可见 = 僵死状态，清理后重启
        kill_stale()
    launch()


if __name__ == "__main__":
    main()
