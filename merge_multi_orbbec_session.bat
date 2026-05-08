@echo off
chcp 65001 >nul
setlocal

set "PROJECT_ROOT=%~dp0"
set "PYTHON_EXE=C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe"
set "SCRIPT=%PROJECT_ROOT%scripts\merge_multi_orbbec_session.py"

if not exist "%PYTHON_EXE%" (
    echo [ERROR] Python environment not found:
    echo   %PYTHON_EXE%
    pause
    exit /b 1
)

if not exist "%SCRIPT%" (
    echo [ERROR] Merge script not found:
    echo   %SCRIPT%
    pause
    exit /b 1
)

if "%~1"=="" (
    "%PYTHON_EXE%" "%SCRIPT%"
) else (
    "%PYTHON_EXE%" "%SCRIPT%" --session-dir "%~1"
)

set "EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%EXIT_CODE%"=="0" echo [ERROR] Program exited with code %EXIT_CODE%.
pause
exit /b %EXIT_CODE%
