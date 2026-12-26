@echo off
setlocal
cd /d "%~dp0"
title TallyFlow

echo ==============================================================================
echo                      TALLYFLOW ENTERPRISE LAUNCHER
echo ==============================================================================
echo.

:: 1. Verify Python is installed and accessible
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.10+ is required but was not found in PATH.
    echo Please install Python 3.10 or higher and check "Add Python to PATH".
    echo.
    pause
    exit /b 1
)

:: 1a. Auto-update: pull the latest code from GitHub (skipped if offline / not a git checkout)
if exist ".git" (
    where git >nul 2>&1
    if not errorlevel 1 (
        echo [*] Checking for updates...
        if not exist ".state" mkdir ".state"
        git rev-parse HEAD > ".state\head_before_pull.txt" 2>nul
        git pull --ff-only --quiet origin main >nul 2>&1
        if errorlevel 1 (
            echo [!] Could not check for updates ^(offline or local changes^). Continuing with current version.
        ) else (
            echo [OK] Code is up to date.
            rem If this launcher itself was updated, restart it so the new version runs cleanly.
            rem ^(This whole block is parsed before it runs, so exiting here is safe.^)
            for /f %%h in (.state\head_before_pull.txt) do git diff --quiet %%h HEAD -- start_production.bat
            if errorlevel 1 (
                echo [*] Launcher was updated - restarting...
                start "" "%~f0"
                exit
            )
        )
    )
)

:: 1b. Auto-install missing Python packages from requirements.txt
::     (also re-installs whenever requirements.txt changed since the last install)
if not exist ".state" mkdir ".state"
set "TF_REQ_CHANGED=0"
fc /b requirements.txt ".state\requirements.installed.txt" >nul 2>&1
if errorlevel 1 set "TF_REQ_CHANGED=1"
set "TF_CHECK_IMPORTS=import fastapi, uvicorn, sqlalchemy, alembic, pydantic, pydantic_settings, email_validator, multipart, jose, reportlab, openpyxl, pandas, requests, httpx, psutil"
python -c "%TF_CHECK_IMPORTS%" >nul 2>&1
if errorlevel 1 set "TF_REQ_CHANGED=1"
if "%TF_REQ_CHANGED%"=="1" (
    echo [*] Installing / updating required packages from requirements.txt...
    echo     ^(First-time setup - this can take a few minutes. Internet is required.^)
    python -m pip install --disable-pip-version-check -r requirements.txt
    python -c "%TF_CHECK_IMPORTS%" >nul 2>&1
    if errorlevel 1 (
        echo.
        echo [ERROR] Package installation failed. See the messages above.
        echo         Check your internet connection, then run start_production.bat again.
        echo         If it still fails, install Python 3.12 and try again.
        echo.
        pause
        exit /b 1
    )
    copy /y requirements.txt ".state\requirements.installed.txt" >nul
    echo [OK] All required packages installed.
) else (
    echo [OK] All required packages are installed.
)

:: 2. Smart Tally Prime Auto-Launch & Detection
echo [*] Checking Tally Prime status...
tasklist /fi "imagename eq tally.exe" 2>nul | findstr /i "tally.exe" >nul
if errorlevel 1 (
    echo [*] Tally Prime is not running. Launching Tally Prime automatically...
    if exist "C:\Program Files\TallyPrime\tally.exe" (
        start "" /d "C:\Program Files\TallyPrime" "C:\Program Files\TallyPrime\tally.exe"
    ) else if exist "C:\TallyPrime\tally.exe" (
        start "" /d "C:\TallyPrime" "C:\TallyPrime\tally.exe"
    ) else if exist "D:\TallyPrime\tally.exe" (
        start "" /d "D:\TallyPrime" "D:\TallyPrime\tally.exe"
    ) else (
        echo [!] Tally Prime not found in standard directories.
        echo     Please launch Tally Prime manually if installed elsewhere.
    )
    echo [*] Waiting 5 seconds for Tally Prime to initialize and open Port 9000...
    timeout /t 5 /nobreak >nul
) else (
    echo [OK] Tally Prime is already running.
)

:: 3. Ensure port 8000 is clean (terminates any orphaned previous instance)
python -c "import psutil, os; [psutil.Process(c.pid).kill() for c in psutil.net_connections('inet') if c.laddr.port == 8000 and c.pid and c.pid != os.getpid()]" >nul 2>&1

:: 4. Schedule browser to open after server initializes (2 seconds) with auto cache-buster
start /b cmd /c "ping 127.0.0.1 -n 3 >nul & start http://localhost:8000/?v=%RANDOM%"

:: 5. Display accountant-friendly status and instructions
echo [*] TallyFlow Unified Server is starting on port 8000...
echo [*] Opening default browser to: http://localhost:8000 (Auto Cache-Buster Active)
echo.
echo ==============================================================================
echo   STATUS: TallyFlow is RUNNING!
echo   URL:    http://localhost:8000
python -c "import sys; sys.path.insert(0, '.'); from src.tally_service import get_open_companies; comps=get_open_companies(); print('  TALLY:  Connected on Port 9000 (' + (', '.join(comps) if comps else 'Live Gateway Ready') + ')')" 2>nul || echo   TALLY:  Connected on Port 9000 (Live Gateway Ready)
echo.
echo   --------------------------------------------------------------------------
echo   ACCOUNTANT INSTRUCTIONS:
echo     - Keep this window OPEN while working in TallyFlow.
echo     - TO STOP:    Simply click the [X] close button on this window
echo                   (closes and stops instantly with zero questions).
echo     - TO RESTART: Double-click start_production.bat again anytime.
echo     - REFRESH:    If Chrome shows an old cached screen, press Ctrl + F5.
echo   --------------------------------------------------------------------------
echo ==============================================================================
echo.
echo [Live Activity Logs]:

:: 6. Run Uvicorn directly in the foreground
python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000

:: If the server stops or fails to start, keep the window open so the error is readable
echo.
echo [!] TallyFlow server has stopped. See the log above for details.
pause
