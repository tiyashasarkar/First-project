@echo off
title Reblog Bot - keep this window open
cd /d "%~dp0"
py -3 --version >nul 2>&1
if %errorlevel%==0 (
  py -3 app.py
  goto done
)
python --version >nul 2>&1
if %errorlevel%==0 (
  python app.py
  goto done
)
echo.
echo Reblog Bot needs Python, which is not on this computer yet.
echo Opening the download page: install it (tick "Add python.exe to PATH"), then double-click this file again.
start "" "https://www.python.org/downloads/"
:done
pause
