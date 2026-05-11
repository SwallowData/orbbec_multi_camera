# 奥比中光相机项目连接总结

整理日期：2026-05-07

## 1. 项目概览

这个项目用于在 Windows 上连接奥比中光 Orbbec 相机，完成设备枚举、RGB/Depth 采图、单路 RGB 录制、定时录制、多路相机同步录制和元数据保存。

当前项目主要分为三部分：

- 基础连接与采图：`scripts/orbbec_connect.py`
- 单路 RGB 浏览器录制 GUI：`scripts/orbbec_rgb_web_gui.py`
- 多路 RGB C++ 录制：`cpp_multi_orbbec/src/main.cpp`

项目中已经内置了 Orbbec Python SDK 和 C/C++ SDK：

```text
E:\abz_camera\third_party\orbbec_sdk_python\OrbbecSDK_Python_v1.1.4_win_x64_release
E:\abz_camera\third_party\orbbec_sdk_cpp\OrbbecSDK_C_C++_v1.5.7_win_x64_release
```

当前已验证的相机信息：

```text
设备名：SV1301S_U3
VID/PID：0x2bc5/0x0614
序列号：<DEVICE_SERIAL>
固件：RD3013
传感器：ir, color, depth
```

基础采图已验证可以输出：

```text
E:\abz_camera\outputs\orbbec_capture\color_01.png
E:\abz_camera\outputs\orbbec_capture\depth_01.png
```

## 2. 连接相机的推荐流程

### 2.1 先确认硬件连接

把相机接到电脑 USB 口后，先看 Windows 是否能识别两个接口：

- `PID_0511`：普通 RGB/UVC 接口，Windows 可能显示为 `USB Camera`
- `PID_0614`：Orbbec 深度接口，必须显示为 `ORBBEC Depth Sensor`

PowerShell 查询命令：

```powershell
Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -like 'USB\VID_2BC5*' }
```

正常目标状态应该包含：

```text
ORBBEC Depth Sensor
Status: OK
```

如果只看到普通 `USB Camera`，或者 `PID_0614` 是 `Error / Code 28`，说明 Orbbec 深度驱动没有装好。

### 2.2 安装 Orbbec 驱动

使用资料包或项目 SDK 中的驱动安装程序：

```text
SensorDriver_V4.3.0.20.exe
```

项目内也有一份：

```text
E:\abz_camera\third_party\orbbec_sdk_cpp\OrbbecSDK_C_C++_v1.5.7_win_x64_release\Dirver\SensorDriver_V4.3.0.20.exe
```

安装完成后建议重新插拔相机，再重新执行 `Get-PnpDevice` 检查。

### 2.3 使用固定 Python 3.9 环境

当前 BAT 脚本固定使用这个环境：

```text
C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe
```

环境要求：

```text
Python 3.9
OpenCV
NumPy 1.25.1
```

如果环境不存在，重新创建：

```powershell
& C:\Users\<USER>\miniconda3\Scripts\conda.exe create -n orbbec_py39 python=3.9 numpy opencv pip -y
& C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe -m pip install numpy==1.25.1
```

注意：不要使用 NumPy 2.x。Orbbec Python SDK 的 `.pyd` 二进制模块和 NumPy 2.x 存在 ABI 不兼容风险。

### 2.4 先跑基础连接脚本

推荐先用基础脚本验证 SDK 能否枚举相机，再进入 GUI 或多路录制。

双击或命令行运行：

```powershell
E:\abz_camera\start_orbbec_camera.bat
```

默认会执行：

- 连接 Orbbec SDK
- 枚举设备
- 打印设备信息
- 保存 1 张 RGB 图
- 保存 1 张 Depth 图

如果只想检查连接，不保存图像，可以直接运行 Python：

```powershell
& C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe E:\abz_camera\scripts\orbbec_connect.py
```

如果想保存多帧：

```powershell
E:\abz_camera\start_orbbec_camera.bat --capture --frames 5
```

### 2.5 再进入 RGB 录制 GUI

启动浏览器 GUI：

```powershell
E:\abz_camera\start_orbbec_rgb_gui.bat
```

默认地址：

```text
http://127.0.0.1:8765/
```

可以先枚举支持的 RGB 参数：

```powershell
E:\abz_camera\start_orbbec_rgb_gui.bat --list-profiles
```

GUI 支持：

- RGB 实时预览
- 分辨率、相机 FPS、流格式选择
- 录制采样率 / 视频 FPS 选择
- 输出目录和文件名前缀
- 毫秒级定时开始录制
- 同名 JSON 元数据保存

默认录制输出：

```text
E:\abz_camera\outputs\rgb_recordings
```

每次录制会生成：

```text
xxx.mp4
xxx.json
```

JSON 中记录录制时间轴、每帧时间戳、补帧标记、实际 FPS、相机参数等信息，后续做多相机对齐时不要只看 MP4，需要同时读取 JSON。

### 2.6 多相机时使用 C++ 版本

Python/Web GUI 主要适合单路录制。两路或更多 Orbbec USB 相机建议使用 C++ 程序：

```powershell
E:\abz_camera\cpp_multi_orbbec\scripts\build_msvc.bat
E:\abz_camera\cpp_multi_orbbec\scripts\list_devices.bat
E:\abz_camera\cpp_multi_orbbec\start_multi_orbbec_cpp.bat
```

C++ 版本会：

- 枚举所有 Orbbec 设备
- 给所有相机设置统一 `start_epoch_ms`
- 每路相机单独保存 MP4 和 metadata
- 在 `session.json` 中保存整次任务汇总信息
- 用固定 `record_fps` 时间轴保存视频，必要时补帧并在 metadata 中标记 `duplicated=true`

运行 C++ 多路程序前，先关闭 Python GUI、Windows 相机软件和其他占用相机的程序。

## 3. 项目实现要点

### 3.1 SDK 路径自动配置

Python 脚本没有要求全局安装 Orbbec SDK，而是在运行时自动把项目内 SDK 加入搜索路径：

- `.pyd`：加入 `sys.path`
- `OrbbecSDK.dll`：加入 `PATH` 和 DLL 搜索目录

这样做的好处是项目可迁移，不依赖系统全局 SDK 配置；但前提是 Python 版本必须和 SDK 子目录匹配。当前脚本默认使用 Python 3.9 版本 SDK：

```text
third_party\orbbec_sdk_python\OrbbecSDK_Python_v1.1.4_win_x64_release\python3.9
```

### 3.2 RGB 数据格式转换

相机 RGB 流可能返回多种格式：

```text
MJPG / RGB888 / BGR / BGRA / YUYV / UYVY / I420
```

脚本会统一转换为 OpenCV BGR，再用于预览、PNG 保存和 MP4 写入。高分辨率录制时优先选择 `MJPG`，因为 `RGB888` 在 `1920x1080` 下数据量很大，Python 端解码、预览编码和视频写入压力会明显增大。

### 3.3 录制时间轴与补帧

MP4 是固定 FPS 视频。为了保证“录了几秒，视频播放也是几秒”，GUI 和 C++ 版本都按目标 `record_fps` 写入固定时间轴。

如果真实相机源帧率低于目标录制 FPS，程序会复制最近一帧补齐视频帧数，并在 JSON 中标记：

```json
{
  "duplicated": true
}
```

因此判断录制质量时，要同时看：

- `recorded_frames`
- `actual_recording_fps`
- `source_frame_fps`
- `duplicated_frame_count`
- `duplicate_frame_ratio`
- `max_repeated_source_run`

## 4. 期间遇到的坑和处理办法

### 4.1 驱动没装好，SDK 枚举不到设备

最初 `PID_0614` 的状态是：

```text
Status: Error
Problem: CM_PROB_FAILED_INSTALL
ProblemCode: 28
```

现象：

- Windows 可能只显示普通 `USB Camera`
- Orbbec SDK 显示 `Detected SDK devices: 0`
- 深度流无法读取

处理：

- 安装 `SensorDriver_V4.3.0.20.exe`
- 重新插拔相机
- 确认 `ORBBEC Depth Sensor / Status: OK`

### 4.2 NumPy 版本不兼容

最初环境中装到 NumPy 2.x，Orbbec SDK 报过：

```text
ValueError: numpy.dtype size changed, may indicate binary incompatibility
```

处理：

```powershell
& C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe -m pip install numpy==1.25.1
```

经验：

- Orbbec Python SDK 是预编译 `.pyd`
- Python 版本、NumPy ABI、SDK 子目录必须匹配
- 当前最稳的是 Python 3.9 + NumPy 1.25.1

### 4.3 只看到 RGB，不代表 SDK 能用深度

`PID_0511` 是 RGB/UVC 接口，Windows 能把它当普通摄像头使用；但这不等于 Orbbec SDK 已经可以正常使用相机。

必须确认 `PID_0614` 也正常，并且显示为：

```text
ORBBEC Depth Sensor
```

否则 depth、IR、SDK 设备枚举都可能失败。

### 4.4 相机被其他程序占用

同一台 Orbbec 相机不能同时被多个程序稳定占用。

排查时先关闭：

- Python/Web GUI
- C++ 多相机程序
- Windows 相机应用
- 其他 OpenCV 或上位机软件

尤其是运行 C++ 多相机录制前，一定要先停掉 Python GUI。

### 4.5 高分辨率 RGB888 录制压力大

实测 `1920x1080 @ 30fps RGB888` 在 Python GUI 中容易出现真实源帧率不足。项目中已有录制元数据可以看到：

```text
1920x1080 30fps RGB888
目标录制 FPS：15
录制帧数：12350
补帧数：5866
```

这说明视频时间轴可以通过补帧保持正确，但真实画面更新并没有完全达到目标录制帧率。

处理建议：

- 优先选择 `MJPG` profile
- 降低分辨率，例如 `1280x720` 或 `640x480`
- 降低录制 FPS，例如 `15fps`
- 减少预览压力
- 多相机时分散到不同 USB 控制器或主板后置 USB 口

### 4.6 设备时间戳不能完全依赖

当前 RGB 帧的 Orbbec 设备时间戳实测可能返回 `0`。因此多相机对齐时，优先使用 JSON 中的主机时间：

```text
frame_timestamps[*].host_time_epoch
frame_timestamps[*].source_host_time_epoch
```

如果两台相机在同一台电脑上，主机时间可以直接比较。如果两台相机在不同电脑上，需要先同步系统时钟。

### 4.7 相机内参可能读到 0

部分录制 JSON 中 `camera_param.rgbIntrinsic` 和 `depthIntrinsic` 可能是 0。这说明 SDK 当前返回的相机参数不一定可靠，后续如果要做严格三维重建、标定或测量，不要只依赖这份自动读取的内参。

处理建议：

- 先保留 JSON 中的 SDK 参数作为记录
- 需要高精度时，单独做棋盘格或标定板标定
- 后续处理流程中检查 `fx/fy/cx/cy/width/height` 是否为 0

### 4.8 C++ 多相机编译依赖 OpenCV

C++ 版本需要 Visual Studio C++ 工具链、CMake 和 OpenCV C++ 开发包。如果构建失败，常见原因是 CMake 找不到 OpenCV。

处理：

```powershell
set OpenCV_DIR=<OPENCV_DIR>
E:\abz_camera\cpp_multi_orbbec\scripts\build_msvc.bat
```

## 5. 后续使用建议

每次换电脑、换 USB 口、换相机或重装环境后，按这个顺序验证：

1. `Get-PnpDevice` 确认 `ORBBEC Depth Sensor` 正常。
2. 运行 `start_orbbec_camera.bat` 保存 1 张 RGB 和 1 张 Depth。
3. 运行 `start_orbbec_rgb_gui.bat --list-profiles` 确认 RGB profiles 正常。
4. 用 GUI 先录 10 秒短视频，检查 MP4 和 JSON 是否同时生成。
5. 查看 JSON 中 `duplicated_frame_count` 和 `source_frame_fps`，确认真实源帧率是否满足需求。
6. 多相机任务再切到 C++ 版本，并先用 `list_devices.bat` 确认所有相机都被枚举。

推荐录制参数：

- 单路普通采集：`1280x720` 或 `1920x1080`，优先 `MJPG`，录制 `15fps`
- 稳定优先：`640x480 @ 15fps`
- 多路同步：C++ 版本，`record_fps=15`，相机分接不同 USB 控制器

最终判断连接是否成功，不要只看浏览器有没有画面，而要看这三点：

- SDK 能枚举到 Orbbec 设备
- RGB/Depth 能实际保存文件
- 录制 JSON 中的真实源帧率和补帧比例符合任务要求
