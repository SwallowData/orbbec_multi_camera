@echo off
chcp 65001 >nul
setlocal

set "PROJECT_ROOT=%~dp0"
set "PYTHON_EXE=C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe"
set "SCRIPT=%PROJECT_ROOT%scripts\orbbec_multi_rgb_recorder.py"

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
    echo [ERROR] Multi-camera recorder script not found:
    echo   %SCRIPT%
    pause
    exit /b 1
)

echo Starting Orbbec multi-camera RGB recorder...
echo.
echo Default: all cameras, 30 FPS camera stream, 30 FPS saved video, 10 seconds.
echo After recording, the script will auto-create a timestamp-aligned merged video in the same session folder.
echo Add args after this BAT to override, for example:
echo   start_orbbec_multi_rgb.bat --prefix testA --duration-sec 30 --width 1280 --height 720
echo Use --no-auto-merge if you only want separate camera videos.
echo.

if "%~1"=="" (
    "%PYTHON_EXE%" "%SCRIPT%" --camera-fps 30 --record-fps 30 --duration-sec 10
) else (
    "%PYTHON_EXE%" "%SCRIPT%" %*
)

set "EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%EXIT_CODE%"=="0" echo [ERROR] Program exited with code %EXIT_CODE%.
pause
exit /b %EXIT_CODE%
