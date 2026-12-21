' ============================================================
' HuiShi-ComfyUI-Studio launcher
' Double-click to start. If already running, just focus the
' existing window (no duplicate process / port conflict).
' ASCII-only source: Chinese window title built via ChrW.
' ============================================================
Option Explicit

Dim sh, py, app, running, http, title

Set sh = CreateObject("WScript.Shell")

py  = "C:\Users\LHY\AppData\Local\Programs\Python\Python313\pythonw.exe"
app = "C:\Users\LHY\WorkBuddy\2026-12-19-20-57-54\huishi-extracted\huishi-code\auto_director\studio_app.py"

' window title: "绘世出图工作台"
title = ChrW(&H7ED8) & ChrW(&H4E16) & ChrW(&H51FA) & ChrW(&H56FE) & ChrW(&H5DE5) & ChrW(&H4F5C) & ChrW(&H53F0)

' Probe port 8766 to see whether the studio is already running
running = False
On Error Resume Next
Set http = CreateObject("MSXML2.XMLHTTP")
http.open "GET", "http://127.0.0.1:8766/", False
http.send
If Err.Number = 0 Then
    If http.Status = 200 Then running = True
End If
Err.Clear
On Error Resume Next

If running Then
    ' Already up: focus the window (harmless if it fails)
    sh.AppActivate title
    WScript.Quit
End If

' Not running: launch with no console window
sh.Run """" & py & """ -E -s """ & app & """", 1, False

