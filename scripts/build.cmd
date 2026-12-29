@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist .venv\Scripts\python.exe (
  uv venv --python 3.12 .venv || exit /b 1
)
uv pip install --python .venv\Scripts\python.exe lark-oapi==1.10.0 websockets==15.0.1 Pillow==12.2.0 qrcode==8.2 pyinstaller==6.22.3 cryptography==51.0.1 || exit /b 1
.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -t . || exit /b 1
.venv\Scripts\python.exe -X utf8 -m feishu_codex.desktop --self-test || exit /b 1
if not defined FEISHU_DIST set "FEISHU_DIST=dist\v5.0-alpha4"
.venv\Scripts\python.exe -m PyInstaller --noconfirm --onefile --windowed --noupx --name FeishuCodex --distpath "%FEISHU_DIST%" --icon "assets\feishu-codex.ico" --add-data "assets\feishu-codex.ico:assets" --add-data "assets\feishu-codex.png:assets" --add-data "web:web" --hidden-import websockets.asyncio.client --hidden-import websockets.legacy.client --log-level WARN feishu_codex\desktop.py
if errorlevel 1 exit /b 1
echo Built %FEISHU_DIST%\FeishuCodex.exe
