@echo off
cd /d "%~dp0"
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
  "%LocalAppData%\Programs\Python\Python312\python.exe" line_bookie.py coach %*
) else (
  python line_bookie.py coach %*
)
pause
