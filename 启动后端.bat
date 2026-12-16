@echo off
rem Double-click me: starts the backend in THIS visible console window (logs live here, Ctrl+C stops).
rem If port 8000 is held by a headless instance, it is released first.
title chexian-backend :8000
cd /d D:\AAA1\3\backend
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8000" ^| findstr "LISTENING"') do taskkill /PID %%p /F >nul 2>&1
D:\python\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
pause
