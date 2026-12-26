@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  uv venv --python 3.12 || exit /b 1
)
uv pip install --python .venv\Scripts\python.exe lark-oapi==1.10.0 || exit /b 1
.venv\Scripts\python.exe bot.py
pause
