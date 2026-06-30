@echo off
title MemoryStar Installer
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0MemoryStar-Setup.ps1" %*
if errorlevel 1 (
  echo.
  echo Installation failed. A log was saved to your Desktop: MemoryStar-Setup.log
  echo Please copy the messages above or send that log file.
  pause
  exit /b 1
)
echo.
pause
