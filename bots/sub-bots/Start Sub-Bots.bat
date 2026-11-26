@echo off
title Line Bookie sub-bots
rem Runs security_warden (with heartbeat_writer), log_janitor and code_tuner on their own.
rem Not needed when Line Bookie is open: the menu and --headless start them for you (LB_SUB_BOTS=off turns that off).
rem They observe and report only. None of them can place or confirm an order.
cd /d "%~dp0"
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
  "%LocalAppData%\Programs\Python\Python312\python.exe" sub_bots_supervisor.py %*
) else (
  python sub_bots_supervisor.py %*
)
pause
