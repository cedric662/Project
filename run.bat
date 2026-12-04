@echo off
REM ============================================================
REM  CLA Task Hub - double-click to start the website.
REM  First run: makes a Python virtual environment (venv) and installs
REM  the packages. Later runs skip that unless requirements.txt changed.
REM  Close this window (or press Ctrl+C) to stop the site.
REM ============================================================
title CLA Task Hub
cd /d "%~dp0"

REM ---- find Python (the "py" launcher first, then "python")
set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
    echo Python was not found. Install it from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" during the install.
    pause
    exit /b 1
)

REM ---- make the virtual environment once
if not exist "venv\Scripts\python.exe" (
    echo Creating the virtual environment...
    %PY% -m venv venv || goto :error
)

REM ---- install packages when requirements.txt is new or changed
fc /b requirements.txt venv\installed_requirements.txt >nul 2>nul
if errorlevel 1 (
    echo Installing packages...
    "venv\Scripts\python.exe" -m pip install --upgrade pip >nul
    "venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :error
    copy /y requirements.txt venv\installed_requirements.txt >nul
)

REM ---- open the browser a few seconds after the server starts
start "" cmd /c "timeout /t 4 /nobreak >nul & start http://localhost:5000"

echo.
echo  CLA Task Hub is starting at http://localhost:5000
echo  Log in as mei.lim@cla.test / password123
echo  Close this window to stop it.
echo.
"venv\Scripts\python.exe" run.py
goto :eof

:error
echo.
echo Something went wrong. Read the message above, then try again.
pause
exit /b 1
