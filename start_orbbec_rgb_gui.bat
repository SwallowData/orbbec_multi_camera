@echo off
chcp 65001 >nul
setlocal

set "PROJECT_ROOT=%~dp0"
set "PYTHON_EXE=C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe"
set "SCRIPT=%PROJECT_ROOT%scripts\orbbec_rgb_web_gui.py"

if not exist "%PYTHON_EXE%" (
    echo [ERROR] Python environment not found:
    echo   %PYTHON_EXE%
    echo.
    echo Please create the conda environment first:
    echo   C:\Users\<USER>\miniconda3\Scripts\conda.exe create -n orbbec_py39 python=3.9 numpy opencv pip -y
    echo   C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe -m pip install numpy==1.25.1
    pause
    exit /b 1
)

if not exist "%SCRIPT%" (
    echo [ERROR] GUI script not found:
    echo   %SCRIPT%
    pause
    exit /b 1
)

echo Starting Orbbec RGB Recorder GUI...
echo.
echo The browser will open automatically.
echo Close this window or press Ctrl+C to stop the GUI server.
echo.

if "%~1"=="" (
    "%PYTHON_EXE%" "%SCRIPT%"
) else (
    "%PYTHON_EXE%" "%SCRIPT%" %*
)

set "EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%EXIT_CODE%"=="0" echo [ERROR] Program exited with code %EXIT_CODE%.
pause
exit /b %EXIT_CODE%
