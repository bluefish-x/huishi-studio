' ============================================================
' Huishi Studio launcher (thin wrapper)
' Double-click to start / focus the studio.
' All logic lives in launcher.py (window-aware, self-healing).
' ASCII-only source.
' ============================================================
Option Explicit
Dim sh, py, launcher

Set sh = CreateObject("WScript.Shell")

py       = "C:\Users\LHY\AppData\Local\Programs\Python\Python313\pythonw.exe"
launcher = "C:\Users\LHY\WorkBuddy\2026-12-19-20-57-54\huishi-extracted\huishi-code\auto_director\launcher.py"

' Hidden console: launcher.py decides whether to focus or (re)start the app
sh.Run """" & py & """ """ & launcher & """", 0, False
