@echo off
rem Double-click to install WildWard Listen. Needs internet once; nothing is installed system-wide.
if not exist "%~dp0install.ps1" (echo Please unzip the whole folder first, then double-click this file again. & echo. & pause & exit /b 1)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
if not %errorlevel%==0 (echo. & echo Setup did not finish. See the message above.)
pause
