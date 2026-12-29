@echo off
cd /d "%~dp0.." || exit /b 1
set "PATH=%PATH%;%USERPROFILE%\.local\bin;%LOCALAPPDATA%\Programs\OpenAI\Codex\bin;%APPDATA%\npm;%LOCALAPPDATA%\Microsoft\WinGet\Links"
where uv.exe >nul 2>&1
if errorlevel 1 (
  echo Installing uv with WinGet...
  winget install --exact --id astral-sh.uv --source winget || exit /b 1
)
where uv.exe >nul 2>&1 || (echo Restart your terminal and retry scripts\install.cmd & exit /b 1)
if not exist .venv\Scripts\python.exe (
  uv venv --python 3.12 .venv || exit /b 1
)
uv pip install --python .venv\Scripts\python.exe lark-oapi==1.10.0 websockets==15.0.1 Pillow==12.2.0 qrcode==8.2 cryptography==51.0.1 || exit /b 1
.venv\Scripts\python.exe -X utf8 -m feishu_codex.bot --check || exit /b 1
exit /b 0
