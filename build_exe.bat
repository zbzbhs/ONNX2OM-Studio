@echo off
cd /d "%~dp0"
title Build ONNX2OM Studio exe

echo [1/2] Checking paramiko / pyinstaller ...
python -c "import paramiko, PyInstaller" 2>nul
if errorlevel 1 (
  echo Installing missing dependencies from aliyun mirror ...
  python -m pip install -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com paramiko pyinstaller
  if errorlevel 1 (
    echo [x] pip install failed. Run manually: pip install paramiko pyinstaller
    pause
    exit /b 1
  )
)

echo [2/2] Building single-file exe ...
python -m PyInstaller --noconfirm --clean --onefile --name "ONNX2OM-Studio" --add-data "web;web" --add-data "scripts;scripts" --hidden-import paramiko --collect-submodules paramiko app.py
if errorlevel 1 (
  echo [x] Build failed.
  pause
  exit /b 1
)

echo.
echo Done: dist\ONNX2OM-Studio.exe
echo Data folder (onnx2om-data) is created next to the exe on first run.
pause
