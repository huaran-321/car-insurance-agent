@echo off
rem E2E test browser: Edge with remote debugging on 9222 (dedicated profile, safe to close)
set EDGE="C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
if not exist %EDGE% set EDGE="C:\Program Files\Microsoft\Edge\Application\msedge.exe"
start "" %EDGE% --remote-debugging-port=9222 --disable-extensions --user-data-dir=D:\AAA1\3\.e2e-profile --no-first-run --window-size=1440,900 http://127.0.0.1:4173/
echo.
echo Edge opened with CDP 9222. Keep this browser window open during the E2E test.
