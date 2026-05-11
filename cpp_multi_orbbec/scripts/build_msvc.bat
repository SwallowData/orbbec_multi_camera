@echo off
setlocal

set "APP_DIR=%~dp0.."
set "ORBBEC_SDK_ROOT=%APP_DIR%\..\third_party\orbbec_sdk_cpp\OrbbecSDK_C_C++_v1.5.7_win_x64_release\SDK"

cmake -S "%APP_DIR%" -B "%APP_DIR%\build" -A x64 -DORBBEC_SDK_ROOT="%ORBBEC_SDK_ROOT%"
if errorlevel 1 goto :failed

cmake --build "%APP_DIR%\build" --config Release
if errorlevel 1 goto :failed

echo.
echo Build completed: %APP_DIR%\build\Release\orbbec_multi_recorder.exe
exit /b 0

:failed
echo.
echo Build failed. If OpenCV is not found, install OpenCV for Windows and set OpenCV_DIR before running this script.
exit /b 1
