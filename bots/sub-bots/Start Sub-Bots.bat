@echo off
title Line Bookie sub-bots
rem Runs security_warden (with heartbeat_writer), log_janitor and code_tuner on their own.
rem Not needed when Line Bookie is open: the menu and --headless start them for you (LB_SUB_BOTS=off turns that off).
rem They observe and report only. None of them can place or confirm an order.
cd /d "%~dp0"
rem Python: the repo .venv when it exists, else Python 3.12 from python.org, else python on PATH
set "PY=python"
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" set "PY=%LocalAppData%\Programs\Python\Python312\python.exe"
if exist "%~dp0..\..\.venv\Scripts\python.exe" set "PY=%~dp0..\..\.venv\Scripts\python.exe"
"%PY%" sub_bots_supervisor.py %*
pause
