@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Talon
if exist "%~dp0Talon便携版\Talon.exe" (
  start "" "%~dp0Talon便携版\Talon.exe"
) else (
  python app.py
  if errorlevel 1 (
    echo.
    echo 启动失败，请先运行 打包.bat 生成 Talon便携版，或安装 Python 3.10+。
    pause
  )
)
