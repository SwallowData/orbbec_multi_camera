# Orbbec 多路 RGB 录制 Python 版

启动脚本：

```bat
E:\abz_camera\start_orbbec_multi_rgb.bat
```

默认会录制所有已连接的 Orbbec USB 相机，使用相机 30 FPS 出流、保存视频 15 FPS、录制 10 秒。当前两台设备枚举到的 RGB profile 是 30/60 FPS，没有原生 15 FPS RGB profile，所以默认用 30 FPS 源流按 15 FPS 时间轴保存。

## 保存位置

每次录制都会创建一个 session 文件夹，所有路的视频和元数据都放在这个文件夹里：

```text
E:\abz_camera\outputs\multi_rgb_recordings\
  multi_orbbec_YYYYMMDD_HHMMSS_mmm\
    session.json
    camera_00_<serial>_rgb_1920x1080_15fps.mp4
    camera_00_<serial>_rgb_1920x1080_15fps.json
    camera_01_<serial>_rgb_1920x1080_15fps.mp4
    camera_01_<serial>_rgb_1920x1080_15fps.json
```

`session.json` 是本次多路任务总表；每个相机单独的 `.json` 保存该路相机内参、帧率统计、每帧时间戳、是否重复帧。

## 常用命令

先列出两路相机和可用 RGB 参数：

```bat
E:\abz_camera\start_orbbec_multi_rgb.bat --list
```

指定保存名前缀和录制 30 秒：

```bat
E:\abz_camera\start_orbbec_multi_rgb.bat --prefix testA --duration-sec 30
```

指定分辨率和帧率：

```bat
E:\abz_camera\start_orbbec_multi_rgb.bat --width 1280 --height 720 --camera-fps 30 --record-fps 15
```

指定毫秒级定时开始：

```bat
E:\abz_camera\start_orbbec_multi_rgb.bat --start-at-ms 1778155200123 --duration-sec 10
```

不打开预览窗口：

```bat
E:\abz_camera\start_orbbec_multi_rgb.bat --no-preview --duration-sec 10
```

额外保存逐帧 JPG：

```bat
E:\abz_camera\start_orbbec_multi_rgb.bat --save-images --duration-sec 10
```

## 对齐逻辑

程序先为每台相机创建独立 `Pipeline` 和 `VideoWriter`，然后为所有相机设置同一个 `start_epoch_ms`。每路视频都从这个统一时间点开始写入。

为保证“录制几秒，视频就是几秒”，每路视频按固定 `record_fps` 时间轴写入。如果某一路相机实际出帧不足，程序会重复上一帧补齐时间轴，并在该路 JSON 的 `frame_timestamps[].duplicated` 中标记。

如果剪辑软件里看到 2 帧或 3 帧才动一次，直接看对应 JSON 里的：

- `recording.source_frame_fps`
- `recording.duplicated_frames`
- `frame_timestamps[].source_seq`

如果重复帧很多，说明 USB 带宽、分辨率或相机 profile 导致实际源帧率没达到目标 15 FPS。优先尝试降低分辨率，或把两台相机插到不同 USB 控制器。
