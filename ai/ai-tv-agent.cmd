@echo off
chcp 65001 >nul
set "PYTHONPATH=%~dp0src"
"%~dp0.venv\Scripts\python.exe" -m ai_tv_agent %*
