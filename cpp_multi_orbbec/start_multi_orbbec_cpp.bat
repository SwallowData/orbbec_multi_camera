@echo off
setlocal

set "APP_DIR=%~dp0"
set "EXE=%APP_DIR%build\Release\orbbec_multi_recorder.exe"
if not exist "%EXE%" set "EXE=%APP_DIR%build\orbbec_multi_recorder.exe"

if not exist "%EXE%" (
    echo C++ recorder is not built yet.
    echo Run: "%APP_DIR%scripts\build_msvc.bat"
    pause
    exit /b 1
)

set "ORBBEC_SDK_ROOT=%APP_DIR%..\third_party\orbbec_sdk_cpp\OrbbecSDK_C_C++_v1.5.7_win_x64_release\SDK"
set "ORBBEC_EXAMPLE_BIN=%APP_DIR%..\third_party\orbbec_sdk_cpp\OrbbecSDK_C_C++_v1.5.7_win_x64_release\Example\bin"
set "PATH=%ORBBEC_SDK_ROOT%\lib;%ORBBEC_EXAMPLE_BIN%;%PATH%"

"%EXE%" --output "%APP_DIR%outputs" --prefix multi_orbbec --camera-fps 15 --record-fps 15 --duration-sec 10 --preview true %*
set "RET=%ERRORLEVEL%"
pause
exit /b %RET%
