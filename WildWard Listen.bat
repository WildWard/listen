@echo off
rem Starts WildWard Listen in its own window. Close that window to stop it. (Log: %USERPROFILE%\.wildward-listen.log)
rem Not only "is it there": when the folder was moved, its Python is still there but no longer runs.
"%~dp0.venv\Scripts\python.exe" -c "" >nul 2>nul || (
  echo WildWard Listen is not installed yet, or its folder was moved. Double-click "Install WildWard Listen.bat" first.
  pause
  exit /b 1
)
cd /d "%~dp0"
start "" ".venv\Scripts\pythonw.exe" run.py --app %*
