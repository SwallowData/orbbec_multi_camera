# Orbbec RGB 录制 GUI 使用说明

## 启动

双击运行：

```text
E:\abz_camera\start_orbbec_rgb_gui.bat
```

启动后会打开浏览器界面：

```text
http://127.0.0.1:8765/
```

命令行启动：

```powershell
E:\abz_camera\start_orbbec_rgb_gui.bat
```

不自动打开浏览器：

```powershell
E:\abz_camera\start_orbbec_rgb_gui.bat --no-browser
```

查看相机支持的 RGB 参数：

```powershell
E:\abz_camera\start_orbbec_rgb_gui.bat --list-profiles
```

## 界面功能

GUI 是一个本地浏览器控制台，使用 Python 标准库 HTTP 服务实现，不依赖 PyQt/Tk。

界面支持：

- RGB 实时预览
- 选择视频分辨率
- 选择相机帧率
- 选择 RGB 流格式
- 选择录制采样率 / 视频 FPS
- 设置输出目录
- 设置保存名称前缀
- 设置毫秒级定时开始录制
- 开始预览
- 开始录制
- 停止录制
- 停止相机

## 参数说明

### 视频分辨率

来自 Orbbec SDK 实际枚举到的 RGB stream profile。

当前相机已测到的典型分辨率包括：

```text
1920x1080
1280x720
640x480
```

### 相机帧率

相机流本身的 FPS，例如：

```text
30
60
```

可选值会根据当前分辨率自动变化。

### 流格式

来自 SDK 的 RGB 数据格式，例如：

```text
MJPG
RGB888
```

脚本会自动转换为 OpenCV 的 BGR 图像用于预览和录制。

高分辨率录制优先建议选择 `MJPG`。`RGB888` 在 `1920x1080` 下数据量很大，Python 处理、预览编码和视频写入可能导致真实源帧率低于目标录制 FPS，从而出现补帧。

### 录制采样率 / 视频 FPS

写入视频文件的 FPS。该值不能高于当前相机帧率。

例如相机流是 `640x480 @ 60 FPS` 时，可以选择：

```text
5 / 10 / 15 / 20 / 25 / 30 / 60
```

如果选择 `30`，脚本会从相机流中按时间间隔采样写入 30 FPS 视频。

### 定时开始录制

界面中的“定时开始时间”支持精确到毫秒：

```text
YYYY-MM-DDTHH:mm:ss.SSS
```

点击“定时开始录制”后，程序会先启动相机并创建 MP4/JSON 文件，然后等到目标 Unix 毫秒时间戳再开始写入视频帧。建议把目标时间设置为当前时间至少 1 秒以后；如果相机还没有启动，建议预留 5-10 秒给相机初始化。

界面默认会填入下一整分钟，秒和毫秒为 `00.000`。如果距离下一整分钟不足 10 秒，会自动顺延到再下一分钟。

JSON 中会记录：

```json
{
  "scheduled_start_epoch_ms": 1778125198382,
  "scheduled_start_utc_ms": "2026-05-07T03:39:58.382+00:00",
  "schedule_created_host_epoch_ms": 1778125188000,
  "recording_started_host_epoch_ms": 1778125198382
}
```

说明：

- `scheduled_start_epoch_ms` 是你设定的目标开始时间戳，单位毫秒
- `recording_started_host_epoch_ms` 是视频时间轴第 0 帧对应的开始时间戳
- 实际第一帧图像可能受相机 FPS、USB、系统调度影响，晚于目标时间；可用 `frame_timestamps[0].source_host_time_epoch` 检查真实第一帧采集时间

## 输出文件

默认输出目录：

```text
E:\abz_camera\outputs\rgb_recordings
```

文件名格式：

```text
orbbec_rgb_分辨率_采样率fps_时间戳.mp4
```

示例：

```text
orbbec_rgb_640x480_30fps_20260507_112233.mp4
```

如果在界面里填写“保存名称前缀”，程序会把它拼到自动文件名前面：

```text
保存名称前缀_orbbec_rgb_分辨率_采样率fps_时间戳.mp4
保存名称前缀_orbbec_rgb_分辨率_采样率fps_时间戳.json
```

例如填写 `camera1`：

```text
camera1_orbbec_rgb_640x480_30fps_20260507_112233.mp4
camera1_orbbec_rgb_640x480_30fps_20260507_112233.json
```

名称中的 Windows 非法文件名字符会自动替换为 `_`。

## 依赖内容

已使用的 conda 环境：

```text
C:\Users\<USER>\miniconda3\envs\orbbec_py39
```

关键版本：

```text
Python 3.9
OpenCV
NumPy 1.25.1
Orbbec SDK 1.5.7
```

SDK 路径：

```text
E:\abz_camera\third_party\orbbec_sdk_python\OrbbecSDK_Python_v1.1.4_win_x64_release\python3.9
```

驱动要求：

```text
ORBBEC Depth Sensor
Status: OK
```

如果 SDK 枚举不到设备，请先确认已安装资料包中的：

```text
SensorDriver_V4.3.0.20.exe
```

## 文件位置

GUI 脚本：

```text
E:\abz_camera\scripts\orbbec_rgb_web_gui.py
```

BAT 启动器：

```text
E:\abz_camera\start_orbbec_rgb_gui.bat
```

使用说明：

```text
E:\abz_camera\docs\orbbec_rgb_gui_usage.md
```

## 排错

### 浏览器打不开

手动访问：

```text
http://127.0.0.1:8765/
```

如果端口被占用，可以换端口：

```powershell
E:\abz_camera\start_orbbec_rgb_gui.bat --port 8766
```

### 没有预览画面

确认相机设备能被 SDK 识别：

```powershell
E:\abz_camera\start_orbbec_rgb_gui.bat --list-profiles
```

如果没有任何 profile，检查 USB 连接和 Orbbec 驱动。

### 视频文件打不开

默认使用 OpenCV `mp4v` 编码写入 `.mp4` 文件。若播放器不支持，可用 VLC 或 PotPlayer 打开。

### 采样率不能选择更高值

录制采样率不能高于相机当前流 FPS。如果需要 60 FPS，先选择支持 60 FPS 的相机参数。

## 时间同步与内参元数据

录制时会同时生成两个文件：

```text
orbbec_rgb_分辨率_采样率fps_时间戳.mp4
orbbec_rgb_分辨率_采样率fps_时间戳.json
```

JSON 与 MP4 同名，用于后续多相机时间对齐和相机标定信息读取。

JSON 中包含：

- `camera_param.rgbIntrinsic`：RGB 相机内参，包含 `fx / fy / cx / cy / width / height`
- `camera_param.rgbDistortion`：RGB 畸变参数，包含 `k1-k6 / p1 / p2`
- `camera_param.depthIntrinsic`：深度相机内参
- `camera_param.depthDistortion`：深度畸变参数
- `camera_param.transform`：RGB 与 Depth 之间的外参
- `recording`：录制统计信息
- `frame_timestamps`：实际写入视频的每一帧时间戳

`recording` 中会保存录制开始时间戳和帧率：

```json
{
  "recording_started_host_epoch_ms": 1778125198382,
  "recording_started_host_utc_ms": "2026-05-07T03:39:58.382+00:00",
  "camera_fps": 30,
  "target_recording_fps": 15,
  "video_fps": 15,
  "actual_recording_fps": 15.0
}
```

- `recording_started_host_epoch_ms`：电脑系统时间的 Unix 毫秒时间戳，用于多相机对齐
- `recording_started_host_utc_ms`：同一开始时间的 UTC 字符串，精确到毫秒
- `camera_fps`：相机流本身的帧率
- `target_recording_fps` / `video_fps`：写入 MP4 的目标帧率
- `actual_recording_fps`：根据实际写入时间戳计算的有效帧率

### 录制时长修正

MP4 文件是固定 FPS 视频。如果电脑处理速度或相机送帧速度短时间低于目标录制 FPS，程序会复制最近一帧补齐帧数，让 `视频帧数 / 视频 FPS` 尽量等于真实录制秒数。

例如选择 `15 FPS` 录制 5 秒，最终视频应约为 `75` 帧，播放器看到的时长约为 5 秒。受视频必须是整数帧限制，最终偏差通常在 1 帧以内：

```text
最大约等于 1 / 目标 FPS 秒
```

补齐出来的帧会在 JSON 中标记为 `duplicated: true`，统计数量在 `recording.duplicated_frame_count`。

每个写入帧的时间戳结构：

```json
{
  "frame_index": 0,
  "video_pts_sec": 0.0,
  "host_time_epoch": 1778125198.3820348,
  "host_time_utc": "2026-05-07T03:39:58.382035+00:00",
  "host_monotonic_sec": 5494.39,
  "source_host_time_epoch": 1778125198.3820348,
  "source_host_time_utc": "2026-05-07T03:39:58.382035+00:00",
  "source_host_monotonic_sec": 5494.39,
  "device_timestamp_us": 0,
  "duplicated": false
}
```

其中：

- `video_pts_sec` 是该帧在输出视频中的理论播放时间
- `host_time_epoch` 是按视频时间轴计算出的该帧目标时间，适合和另一台相机的本机时间戳对齐
- `host_time_utc` 是同一个时间的人类可读 UTC 格式
- `host_monotonic_sec` 是本进程单调时钟，适合分析本次录制内部间隔
- `source_host_time_epoch` 是产生该画面的真实采集时间；补帧时它会等于被复制的源帧时间
- `duplicated` 表示这一帧是否由最近一帧复制补齐
- `device_timestamp_us` 来自 Orbbec SDK 的 RGB 帧时间戳；当前这台相机 RGB 流实测返回 `0`，因此多相机对齐建议优先使用 `host_time_epoch`

前端状态区会显示：

- `目标录制 FPS`：用户选择的视频 FPS
- `视频文件 FPS`：写入 MP4 的 FPS
- `相机 FPS`：当前相机流 FPS
- `开始时间戳(ms)`：录制开始时的 Unix 毫秒时间戳
- `开始时间(UTC)`：录制开始时的 UTC 毫秒时间
- `实际写入 FPS`：按实际写入帧首尾时间计算出来的有效 FPS
- `真实源帧 FPS`：去掉补帧后，真实相机画面的有效 FPS
- `真实源帧数`：去掉补帧后的真实采集帧数量
- `补帧数/比例`：为了保证视频时长而复制最近一帧的数量和比例
- `最大连续重复源帧`：同一真实源帧在 MP4 中连续出现的最大次数
- `端到端平均 FPS`：从点击开始录制到当前时刻的平均写入 FPS
- `墙钟录制时间`：真实经过时间
- `视频时间`：`已写帧数 / 目标录制 FPS`
- `时间偏差(墙钟-视频)`：真实经过时间与视频播放时间的差值

如果要和另一台相机对齐，推荐流程：

1. 两台相机各自保存 MP4 和 JSON。
2. 读取各自 JSON 的 `frame_timestamps[*].host_time_epoch`。
3. 按 host 时间戳匹配最近帧，或插值到统一时间轴。
4. 使用 `video_pts_sec` 定位该帧在 MP4 中的位置。

注意：如果两台相机接在不同电脑上，需要先同步系统时钟；如果都接在同一台电脑上，`host_time_epoch` 可以直接比较。
## 录制界面计时器

录制开始后，预览画面右上角会显示秒级计时器：

```text
HH:MM:SS
```

这个计时器只在浏览器预览界面显示，不会写入保存的 MP4 视频，也不会作为画面内容进入录制文件。
## 多路录制

GUI 现在复用原来的单路界面，并增加了“多路录制：保存全部已连接相机”复选框。勾选后，点击“开始录制”会使用当前选择的分辨率、相机 FPS、流格式和保存 FPS，同时启动所有已连接的 Orbbec 相机。

多路录制保存时会在输出目录下新建一个 session 文件夹，所有路的视频和源信息都保存在同一个文件夹中：

```text
输出目录/
  前缀_YYYYMMDD_HHMMSS_mmm/
    session.json
    camera_00_<uid>_rgb_<width>x<height>_<fps>fps.mp4
    camera_00_<uid>_rgb_<width>x<height>_<fps>fps.json
    camera_01_<uid>_rgb_<width>x<height>_<fps>fps.mp4
    camera_01_<uid>_rgb_<width>x<height>_<fps>fps.json
```

`session.json` 是本次多路录制总表；每个相机自己的 `.json` 是该路视频的源信息，包括设备信息、RGB profile、相机内参、保存 FPS、真实源帧数、补帧数、每帧时间戳、设备时间戳和视频路径。

如果取消勾选“多路录制”，GUI 会保持原来的单路录制逻辑。

勾选“多路录制”后，点击“开始预览”会以网格显示所有已连接相机；点击“开始录制”会继续用同一个网格显示预览，并把所有路视频保存到同一个 session 文件夹。
