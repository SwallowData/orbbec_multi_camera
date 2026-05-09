# Orbbec 多路 RGBD 录制说明

本文档记录当前 Python GUI/脚本的多路 RGBD 录制方式、输出结构、已知稳定参数，以及 2026-05-09 对卡顿和录制前空白段问题的修正结论。

## 启动 GUI

```bat
E:\abz_camera\start_orbbec_rgb_gui.bat
```

打开：

```text
http://127.0.0.1:8765/
```

录制 RGBD 时在 GUI 中勾选：

```text
多路录制
采集深度数据（RGBD MVP，uint16 PNG）
```

勾选深度采集后，GUI 会默认切换到：

```text
E:\abz_camera\outputs\rgbd_recordings
```

## 推荐参数

当前双路 USB Orbbec RGBD 录制的稳定组合：

| 场景 | RGB 分辨率 | 相机 FPS | 保存 FPS | 说明 |
| --- | --- | ---: | ---: | --- |
| 推荐默认 | 1280x720 | 30 | 30 | 双路 RGBD 基本稳定，重复帧很少 |
| 高分辨率 | 1920x1080 | 30 | 15 | 双路 RGBD 可用，适合需要 1080p 画面但不要求 30 FPS |
| 不推荐 | 1920x1080 | 30 | 30 | 当前双路 RGBD 带宽/吞吐不足，会产生大量重复帧，看起来卡顿 |

代码已经加了保护：RGBD 模式下如果选择 `1920x1080` 且保存 FPS 大于 `15`，会自动降到 `15 FPS`，避免生成看似 30 FPS 但实际大量重复的 MP4。

## 输出结构

一次 session 会保存为一个文件夹，例如：

```text
E:\abz_camera\outputs\rgbd_recordings\test_004_20260509_093850_334\
```

主要内容：

```text
session.json
camera_00_xxx_rgb_1280x720_30fps.mp4
camera_00_xxx_rgb_1280x720_30fps.json
camera_00_xxx_depth_frames.csv
camera_00_xxx_depth_preview_30fps.mp4
camera_00_xxx_depth_png\
  camera_00_depth_00000000.png
  camera_00_depth_00000001.png

camera_01_xxx_rgb_1280x720_30fps.mp4
camera_01_xxx_rgb_1280x720_30fps.json
camera_01_xxx_depth_frames.csv
camera_01_xxx_depth_preview_30fps.mp4
camera_01_xxx_depth_png\

*_vstack_aligned.mp4
*_depth_preview_vstack_aligned.mp4
*_vstack_aligned.alignment.csv
```

说明：

- `*_rgb_*.mp4` 是每路 RGB 原始录制视频。
- `*_rgb_*.json` 保存每路 RGB 元信息、SDK 返回的相机参数、实际源帧率、重复帧数量、录制开始时间戳等。
- `*_depth_png` 保存逐帧 `uint16 PNG` 深度图。
- `*_depth_frames.csv` 保存深度帧时间戳、深度源帧序号、深度图路径、写入耗时等。
- `*_depth_preview_*.mp4` 是伪彩色深度预览视频，只用于人眼查看。
- `*_vstack_aligned.mp4` 是双路 RGB 上下合并后的对齐视频。
- `*_depth_preview_vstack_aligned.mp4` 是双路深度预览上下合并后的对齐视频。

## 本次问题结论

测试数据：

```text
E:\abz_camera\outputs\rgbd_recordings\test_004_20260509_093850_334
```

发现的问题：

- `camera_00` 的 RGB 视频全部是占位黑帧，`source_frames=0`。
- `camera_01` 的 RGB 视频只有很少真实源帧，其他多数是重复帧或占位帧。
- 旧逻辑会在真实相机帧到达前按计划时间写入空白帧，所以录制前面会出现一段空白。
- 旧逻辑在 RGBD 30 FPS 时选到了 `320x200 @ 5 FPS` 的深度 profile，深度帧率会拖慢整体表现。
- 双路 `1920x1080 RGBD @ 30 FPS` 在当前 USB/设备吞吐下不能稳定提供真实 30 FPS，视频会出现 2-3 帧才动一次的观感。

已修正：

- 不再在首个真实 RGBD 帧到达前写黑色占位帧。
- 首帧到达之前的等待时间不会回填到视频里，因此新录制视频不会再有开头空白段。
- 深度 profile 会按保存 FPS 优先选择，例如 30 FPS 录制时选择 30 FPS 深度流。
- RGBD 模式下关闭帧同步等待，避免深度流阻塞 RGB。
- 深度 PNG 写入走独立队列线程，降低主录制线程阻塞概率。
- GUI 预览降低到较小分辨率和较低帧率，减少录制时预览造成的压力。
- 自动合并 RGB 视频和深度伪彩色视频。

## 验证结果

修正后已做三组命令行测试：

```text
1280x720 RGBD @ 30 FPS
```

结果：双路接近真实 30 FPS，重复帧很少，适合作为默认录制参数。

```text
1920x1080 RGBD @ 15 FPS
```

结果：双路稳定，适合需要 1080p 画面的场景。

```text
1920x1080 RGBD @ 30 FPS
```

结果：代码会自动降到 `15 FPS` 保存，避免生成大量重复帧的视频。

## 注意事项

旧 session 中已经丢失或没有采集到的真实帧无法通过后处理恢复。可以裁掉空白段或重编码视频，但不能补回没有采集到的 RGB 帧。

后续检查一段录制是否健康，优先看每个 `camera_*.json` 里的：

```text
source_frame_fps
duplicate_frame_ratio
source_frames
duplicated_frames
placeholder_frames
depth_source_frames
depth_saved_frames
```

健康录制应满足：

- `placeholder_frames` 接近或等于 `0`。
- `source_frame_fps` 接近设置的保存 FPS。
- `duplicate_frame_ratio` 越低越好。
- `depth_saved_frames` 与 RGB 写入帧数大体一致。

## 相机内参状态

代码会把 SDK 的 `pipeline.getCameraParam()` 结果写入每路 `camera_*.json` 的 `camera_param` 字段。

但当前实测设备/SDK 返回的 `rgbIntrinsic`、`depthIntrinsic`、畸变参数和外参仍然是 `0`。这说明现阶段自动保存的 `camera_param` 只能作为“SDK 返回内容记录”，不能直接用于严格标定、三维重建或跨相机几何对齐。

如果后续需要有效内参，应单独做棋盘格/Charuco 标定，或者确认是否有厂家标定文件/其他 SDK 接口可读出非零标定参数。
