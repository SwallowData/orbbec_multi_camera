# 奥比中光相机使用说明

## 当前状态

当前 USB 已连接的奥比中光相机可以通过 Orbbec Python SDK 正常识别。

- 设备名：`SV1301S_U3`
- VID/PID：`0x2bc5/0x0614`
- 序列号：`<DEVICE_SERIAL>`
- 固件：`RD3013`
- 传感器：`ir, color, depth`
- Python 脚本：`E:\abz_camera\scripts\orbbec_connect.py`
- BAT 启动器：`E:\abz_camera\start_orbbec_camera.bat`
- 默认输出目录：`E:\abz_camera\outputs\orbbec_capture`

## 资料来源

本次使用的资料目录：

```text
C:\Users\<USER>\Desktop\奥比中光系列相机资料
```

核心文件：

```text
C:\Users\<USER>\Desktop\奥比中光系列相机资料\奥比中光系列相机资料_2024.01.02\3.上位机&驱动\Windows\SensorDriver_V4.3.0.20.exe
C:\Users\<USER>\Desktop\奥比中光系列相机资料\奥比中光系列相机资料_2024.01.02\3.上位机&驱动\Windows\readme.txt
C:\Users\<USER>\Desktop\奥比中光系列相机资料\奥比中光系列相机资料_2024.01.02\6.Orbbec SDK使用【Linux、Windows】\Windows_SDK\OrbbecSDK_Python_v1.1.4_win_x64_release.zip
```

Windows 资料说明中要求：

- 使用上位机或 SDK 前先安装 `SensorDriver_V4.3.0.20.exe`
- Python SDK 支持 `Python 3.7 / 3.8 / 3.9`
- 需要 `numpy>=1.21.0`
- 需要 `opencv-python>=4.2.0.32`
- SDK 示例运行时需要能找到对应 Python 版本的 `.pyd` 文件和 `OrbbecSDK.dll`

## 已完成的安装配置

已创建独立 conda 环境：

```powershell
C:\Users\<USER>\miniconda3\envs\orbbec_py39
```

环境版本：

```text
Python 3.9.25
OpenCV 4.12.0
NumPy 1.25.1
Orbbec SDK 1.5.7
```

注意：最初 conda 安装的是 `NumPy 2.0.2`，会导致 SDK 报错：

```text
ValueError: numpy.dtype size changed, may indicate binary incompatibility
```

因此已经将 NumPy 降级为资料中推荐的 `1.25.1`。

## 驱动处理过程

最初设备状态如下：

```text
USB\VID_2BC5&PID_0614
Status: Error
Problem: CM_PROB_FAILED_INSTALL
ProblemCode: 28
```

这表示深度接口驱动未安装，SDK 只能看到普通 RGB/UVC 相机，无法枚举深度设备。

运行资料包中的驱动安装程序后：

```text
SensorDriver_V4.3.0.20.exe
```

设备状态变为：

```text
Class: Orbbec
FriendlyName: ORBBEC Depth Sensor
Status: OK
Problem: CM_PROB_NONE
```

随后 Python SDK 能正常枚举到 1 个设备。

## 启动方式

双击运行：

```text
E:\abz_camera\start_orbbec_camera.bat
```

默认行为：

- 连接相机
- 打印相机信息
- 保存 1 张 RGB 图
- 保存 1 张 Depth 图

默认输出：

```text
E:\abz_camera\outputs\orbbec_capture\color_01.png
E:\abz_camera\outputs\orbbec_capture\depth_01.png
```

命令行运行：

```powershell
E:\abz_camera\start_orbbec_camera.bat
```

自定义保存帧数：

```powershell
E:\abz_camera\start_orbbec_camera.bat --capture --frames 5
```

只检测连接，不保存图片：

```powershell
E:\abz_camera\start_orbbec_camera.bat --output-dir E:\abz_camera\outputs\orbbec_capture
```

直接用 Python 运行：

```powershell
& C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe E:\abz_camera\scripts\orbbec_connect.py
```

直接用 Python 保存图片：

```powershell
& C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe E:\abz_camera\scripts\orbbec_connect.py --capture --frames 1
```

## 脚本说明

`scripts\orbbec_connect.py` 做了这些事：

- 自动加载本项目中的 Orbbec Python SDK
- 自动添加 `OrbbecSDK.dll` 所在目录到 DLL 搜索路径
- 查询 Orbbec SDK 设备列表
- 打印设备名、VID/PID、UID、序列号、固件版本、传感器类型
- 可选开启 color/depth 流并保存 PNG

SDK 解压位置：

```text
E:\abz_camera\third_party\orbbec_sdk_python\OrbbecSDK_Python_v1.1.4_win_x64_release
```

Python 3.9 使用的 SDK 目录：

```text
E:\abz_camera\third_party\orbbec_sdk_python\OrbbecSDK_Python_v1.1.4_win_x64_release\python3.9
```

## 排错

### 1. SDK 显示 Detected SDK devices: 0

优先检查驱动是否正常。

PowerShell 查询：

```powershell
Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -like 'USB\VID_2BC5*' }
```

正常应能看到：

```text
ORBBEC Depth Sensor
Status: OK
```

如果 `PID_0614` 是 Error 或 Code 28，重新安装：

```text
SensorDriver_V4.3.0.20.exe
```

安装后建议重新插拔相机。

### 2. NumPy ABI 报错

如果出现：

```text
ValueError: numpy.dtype size changed
```

执行：

```powershell
& C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe -m pip install numpy==1.25.1
```

### 3. 找不到 Python 环境

BAT 中固定使用：

```text
C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe
```

如果该文件不存在，重新创建环境：

```powershell
& C:\Users\<USER>\miniconda3\Scripts\conda.exe create -n orbbec_py39 python=3.9 numpy opencv pip -y
& C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe -m pip install numpy==1.25.1
```

### 4. 只能看到普通 USB Camera

`PID_0511` 是 RGB/UVC 接口，Windows 会识别为普通 `USB Camera`。

深度数据需要 `PID_0614` 被识别为：

```text
ORBBEC Depth Sensor
```

否则 Orbbec SDK 不能读取深度流。

## 验证结果

本机已验证：

```text
Detected SDK devices: 1
Enabled streams: color, depth
saved E:\abz_camera\outputs\orbbec_capture\color_01.png
saved E:\abz_camera\outputs\orbbec_capture\depth_01.png
```

保存图片检查结果：

```text
color_01.png: 480 x 640 x 3, uint8
depth_01.png: 200 x 320, uint16
```
