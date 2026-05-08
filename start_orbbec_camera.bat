@echo off
chcp 65001 >nul
setlocal

set "PROJECT_ROOT=%~dp0"
set "PYTHON_EXE=C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe"
set "SCRIPT=%PROJECT_ROOT%scripts\orbbec_connect.py"
set "OUTPUT_DIR=%PROJECT_ROOT%outputs\orbbec_capture"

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
    echo [ERROR] Camera script not found:
    echo   %SCRIPT%
    pause
    exit /b 1
)

if not exist "%OUTPUT_DIR%" mkdir "%OUTPUT_DIR%"

echo Orbbec camera launcher
echo Project: %PROJECT_ROOT%
echo Output : %OUTPUT_DIR%
echo.

if "%~1"=="" (
    echo Running default capture: --capture --frames 1
    echo.
    "%PYTHON_EXE%" "%SCRIPT%" --capture --frames 1 --output-dir "%OUTPUT_DIR%"
) else (
    echo Running with custom arguments: %*
    echo.
    "%PYTHON_EXE%" "%SCRIPT%" %*
)

set "EXIT_CODE=%ERRORLEVEL%"
echo.
if "%EXIT_CODE%"=="0" (
    echo Done.
) else (
    echo [ERROR] Program exited with code %EXIT_CODE%.
)
pause
exit /b %EXIT_CODE%
