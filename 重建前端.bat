@echo off
chcp 65001 >nul
cd /d D:\AAA1\3\frontend\frontend
echo ============================================
echo   重建前端 dist (vite build)
echo ============================================
call npm run build
if errorlevel 1 (
  echo.
  echo [失败] 构建出错，请把上面的红字发给 C。
) else (
  echo.
  echo [成功] 新版本已写入 dist，4173 页面刷新即生效。
)
echo.
pause
