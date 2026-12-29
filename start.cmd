@echo off
setlocal
cd /d "%~dp0"
call install.cmd
if errorlevel 1 goto failed
.venv\Scripts\python.exe -X utf8 -m feishu_codex.bot
if not errorlevel 1 exit /b 0
:failed
pause
exit /b 1
