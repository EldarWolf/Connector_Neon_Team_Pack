@echo off
rem Double-click to start Connector Neon (port 18735). Close the window or press Ctrl+C to stop.
chcp 65001 >nul
title Connector Neon (18735)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-Neon.ps1" %*
echo.
pause
