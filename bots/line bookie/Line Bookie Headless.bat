@echo off
title Line Bookie (headless)
cd /d "%~dp0"
rem Python: the repo .venv when it exists, else Python 3.12 from python.org, else python on PATH
set "PY=python"
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" set "PY=%LocalAppData%\Programs\Python\Python312\python.exe"
if exist "%~dp0..\..\.venv\Scripts\python.exe" set "PY=%~dp0..\..\.venv\Scripts\python.exe"
"%PY%" line_bookie.py --headless
pause
