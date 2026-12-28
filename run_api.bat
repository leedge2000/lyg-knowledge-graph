@echo off
REM 前台运行 API（由 start_api.cmd 调用）
REM 保留此文件独立，避免 start 命令中的嵌套引号问题

cd /d "%~dp0"
if not exist "logs" mkdir "logs"

".venv\Scripts\python.exe" -m uvicorn lyg_api.api:app --host 127.0.0.1 --port 8080 > "logs\api.out.log" 2>&1