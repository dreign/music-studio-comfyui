@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0backend"

rem ============================================================
rem  重启韵律工坊后端（端口 8765）
rem  1. 结束占用 8765 的旧进程
rem  2. 用 pythonw 无窗口启动新进程，日志写入 data\server.log
rem ============================================================

set "KILLED="
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8765" ^| findstr "LISTENING"') do (
    taskkill /PID %%a /F >nul 2>&1
    set "KILLED=%%a"
)
if defined KILLED (
    echo 已停止旧进程 PID=%KILLED%
    ping -n 2 127.0.0.1 >nul
) else (
    echo 未发现占用 8765 的旧进程
)

rem ---- 选择带 pythonw 的解释器 ----
set "PYW="
for %%D in (
    "C:\Users\Administrator\.workbuddy\binaries\python\versions\3.13.12\pythonw.exe"
    "C:\Users\Administrator\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\pythonw.exe"
) do (
    if not defined PYW if exist %%~D set "PYW=%%~D"
)
if not defined PYW (
    for /f "delims=" %%a in ('where pythonw 2^>nul') do (
        if not defined PYW set "PYW=%%a"
    )
)
if not defined PYW (
    echo 未找到 pythonw.exe，请确认已安装 Python。
    pause
    exit /b 1
)

set "MUSIC_STUDIO_LOGFILE=%~dp0data\server.log"
start "" /b "%PYW%" -u "%~dp0backend\server.py"
ping -n 3 127.0.0.1 >nul
echo 已在后台启动服务，请访问 http://127.0.0.1:8765/
if /i not "%~1"=="--quiet" ping -n 2 127.0.0.1 >nul
