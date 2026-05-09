@echo off
chcp 65001 >nul
setlocal

set "PROJECT_ROOT=%~dp0"
set "PYTHON_EXE=C:\Users\Win10\miniconda3\envs\orbbec_py39\python.exe"
set "SCRIPT=%PROJECT_ROOT%scripts\orbbec_multi_rgb_recorder.py"

if not exist "%PYTHON_EXE%" (
    echo [ERROR] Python environment not found:
    echo   %PYTHON_EXE%
    pause
    exit /b 1
)

if not exist "%SCRIPT%" (
    echo [ERROR] Recorder script not found:
    echo   %SCRIPT%
    pause
    exit /b 1
)

echo Starting Orbbec multi-camera RGBD MVP recorder...
echo.
echo Default: all cameras, RGB 640x480 @ 5 FPS, depth uint16 PNG, pseudo-color depth MP4, 5 seconds.
echo Output: E:\abz_camera\outputs\rgbd_recordings
echo.
echo Add args after this BAT to override, for example:
echo   start_orbbec_multi_rgbd_mvp.bat --record-fps 15 --duration-sec 10 --prefix test_rgbd
echo.

if "%~1"=="" (
    "%PYTHON_EXE%" "%SCRIPT%" --enable-depth --output-dir "%PROJECT_ROOT%outputs\rgbd_recordings" --prefix rgbd_mvp --width 640 --height 480 --camera-fps 30 --record-fps 5 --duration-sec 5 --no-preview
) else (
    "%PYTHON_EXE%" "%SCRIPT%" --enable-depth %*
)

set "EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%EXIT_CODE%"=="0" echo [ERROR] Program exited with code %EXIT_CODE%.
pause
exit /b %EXIT_CODE%
