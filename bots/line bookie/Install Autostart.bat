@echo off
rem Writes a Startup-folder launcher for Line Bookie headless.
rem Does not start the loop. Does not enable itself unless you run this file.
rem   Install Autostart.bat
rem   Install Autostart.bat --dry-run "D:\some dir\out"
setlocal EnableExtensions
set "SU=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
if /I "%~1"=="--dry-run" (
  if "%~2"=="" (
    echo usage: Install Autostart.bat --dry-run OUTPUT_DIR
    exit /b 2
  )
  set "SU=%~2"
)
if not exist "%SU%\" mkdir "%SU%"
set "BOTDIR=%~dp0"
if "%BOTDIR:~-1%"=="\" set "BOTDIR=%BOTDIR:~0,-1%"
set "OUT=%SU%\Line Bookie Loop.bat"

> "%OUT%" (
  echo @echo off
  echo cd /d "%BOTDIR%"
  echo if exist "%BOTDIR%\..\..\.venv\Scripts\python.exe" ^(
  echo   start "Line Bookie (headless)" /min "%BOTDIR%\..\..\.venv\Scripts\python.exe" "line_bookie.py" --headless
  echo ^) else if exist "%%LocalAppData%%\Programs\Python\Python312\python.exe" ^(
  echo   start "Line Bookie (headless)" /min "%%LocalAppData%%\Programs\Python\Python312\python.exe" "line_bookie.py" --headless
  echo ^) else if exist "%%LocalAppData%%\Programs\Python\Python313\python.exe" ^(
  echo   start "Line Bookie (headless)" /min "%%LocalAppData%%\Programs\Python\Python313\python.exe" "line_bookie.py" --headless
  echo ^) else ^(
  echo   start "Line Bookie (headless)" /min python "line_bookie.py" --headless
  echo ^)
)
echo Wrote: %OUT%
if /I not "%~1"=="--dry-run" pause
endlocal
exit /b 0
