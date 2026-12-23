@echo off
cd /d "%~dp0"
title ONNX2OM Studio

where python >nul 2>nul
if errorlevel 1 (
  echo [x] Python 3.9+ not found. Please install Python and enable "Add python.exe to PATH".
  pause
  exit /b 1
)

python app.py %*
if errorlevel 1 pause
