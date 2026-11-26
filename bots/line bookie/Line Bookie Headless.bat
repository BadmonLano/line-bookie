@echo off
title Line Bookie (headless)
cd /d "%~dp0"
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
  "%LocalAppData%\Programs\Python\Python312\python.exe" line_bookie.py --headless
) else (
  python line_bookie.py --headless
)
pause
