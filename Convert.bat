@echo off
REM Drag one or more Bambu .3mf project files onto this file.
REM Each converted project is written next to the original as
REM   <name>_FF_Creator5Pro.3mf
setlocal
if "%~1"=="" (
  echo Drag a Bambu Studio .3mf project onto this file.
  echo.
  python "%~dp0bambu2ff.py" --list
  pause
  exit /b 0
)
python "%~dp0bambu2ff.py" %*
echo.
pause
