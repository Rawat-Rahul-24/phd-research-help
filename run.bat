@echo off
REM One-stop launcher for phd-search-help on Windows.
REM This script tries to run run.sh using Git Bash (shipped with Git for Windows).
REM If Git Bash is not available, it attempts to install Python and Git automatically.

setlocal EnableDelayedExpansion

REM ---------------------------------------------------------------------------
REM Header
REM ---------------------------------------------------------------------------
echo.
echo ========================================
echo   phd-search-help launcher
echo   Funded UK PhD studentships search
echo ========================================
echo.

REM ---------------------------------------------------------------------------
REM Check / install Python on Windows
REM ---------------------------------------------------------------------------
python --version >nul 2>nul
if %errorlevel% == 0 (
    echo [OK] Python is available.
    goto check_git
)

python3 --version >nul 2>nul
if %errorlevel% == 0 (
    echo [OK] Python is available as python3.
    goto check_git
)

echo [WARN] Python was not found. Trying to install Python automatically...

REM Prefer winget if available
where winget >nul 2>nul
if %errorlevel% == 0 (
    echo [INFO] Installing Python via winget...
    winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
    if %errorlevel% == 0 (
        echo [OK] Python installed via winget.
        echo [INFO] Please close this window, open a new terminal, and run run.bat again.
        exit /b 0
    )
)

REM Fall back to chocolatey
where choco >nul 2>nul
if %errorlevel% == 0 (
    echo [INFO] Installing Python via Chocolatey...
    choco install python -y
    if %errorlevel% == 0 (
        echo [OK] Python installed via Chocolatey.
        echo [INFO] Please close this window, open a new terminal, and run run.bat again.
        exit /b 0
    )
)

echo [ERROR] Could not install Python automatically.
echo [ERROR] Please install Python 3.11 or newer from https://www.python.org/downloads/
echo [ERROR] Make sure to check "Add Python to PATH" during installation.
echo.
exit /b 1

:check_git
where bash >nul 2>nul
if %errorlevel% == 0 (
    echo [OK] Git Bash found.
    bash "%~dp0run.sh" %*
    exit /b %errorlevel%
)

where git >nul 2>nul
if %errorlevel% == 0 (
    echo [INFO] Git found; using bundled bash...
    "C:\Program Files\Git\bin\bash.exe" "%~dp0run.sh" %*
    if %errorlevel% neq 0 (
        echo.
        echo Could not run the launcher. If Git is installed in a non-standard location,
        echo add its bin folder to PATH or run the script from Git Bash directly:
        echo   bash run.sh
    )
    exit /b %errorlevel%
)

echo [WARN] Git Bash was not found. It is needed to run the launcher.
echo [INFO] Trying to install Git via winget...
where winget >nul 2>nul
if %errorlevel% == 0 (
    winget install -e --id Git.Git --accept-source-agreements --accept-package-agreements
    if %errorlevel% == 0 (
        echo [OK] Git installed.
        echo [INFO] Please close this window, open a new terminal, and run run.bat again.
        exit /b 0
    )
)

echo.
echo [ERROR] Could not install Git automatically.
echo Please install Git for Windows, which includes Git Bash:
echo   https://git-scm.com/download/win
echo.
echo After installing Git, open Git Bash in this folder and run:
echo   ./run.sh
echo.
exit /b 1
