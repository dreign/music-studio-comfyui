@echo off
chcp 65001 >nul
cd /d "%~dp0backend"
echo ============================================
echo   韵律工坊 · AI 音乐创作与仿写工作台
echo ============================================
echo.
echo 正在启动服务，请保持 ComfyUI 已运行（端口 8188）...
echo 启动后浏览器会自动打开工具页面。
echo 关闭本窗口即停止服务。
echo.
start "" http://127.0.0.1:8765/
python server.py
pause
