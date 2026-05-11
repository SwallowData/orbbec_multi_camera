# Orbbec 多路 RGB 录制 C++ 版

这个目录是独立 C++ 实现，不影响原来的 Python/Web GUI。它面向两路或更多同品牌 Orbbec USB 设备，核心逻辑是：所有相机共用同一个毫秒级开始时间，每路相机单独保存视频、时间戳、帧率统计和相机内参。

## 保存结构

默认输出在 `cpp_multi_orbbec/outputs`：

```text
outputs/
  multi_orbbec_YYYYMMDD_HHMMSS_mmm/
    session.json
    camera_00_<serial>/
      multi_orbbec_..._camera_00_rgb.mp4
      multi_orbbec_..._camera_00_metadata.json
      frames/                       # 仅 --save-images true 时创建
    camera_01_<serial>/
      multi_orbbec_..._camera_01_rgb.mp4
      multi_orbbec_..._camera_01_metadata.json
```

`session.json` 记录整次任务的统一开始时间、每个设备序列号、输出路径和汇总帧数。每个 `metadata.json` 记录该相机的 RGB 内参、畸变参数、开始时间戳、每一帧的计划时间、实际写入时间、设备时间戳、源帧序号、是否重复帧。

## 构建

需要：

- Visual Studio C++ 编译工具链
- CMake
- OpenCV C++ 开发包
- 已解压的 Orbbec C/C++ SDK，当前工程默认使用 `../third_party/orbbec_sdk_cpp/.../SDK`

构建：

```bat
E:\abz_camera\cpp_multi_orbbec\scripts\build_msvc.bat
```

如果 CMake 找不到 OpenCV，先设置 `OpenCV_DIR`，例如：

```bat
set OpenCV_DIR=D:\opencv\build\x64\vc16\lib
E:\abz_camera\cpp_multi_orbbec\scripts\build_msvc.bat
```

## 枚举相机和参数

构建后运行：

```bat
E:\abz_camera\cpp_multi_orbbec\scripts\list_devices.bat
```

它会列出每个设备的 `serial/uid` 以及可用 RGB 分辨率、相机帧率和格式。正式录制前建议先看这里，确认两台相机都在列表中，并且都有 `15fps` 的 RGB profile。

## 启动录制

默认 BAT：

```bat
E:\abz_camera\cpp_multi_orbbec\start_multi_orbbec_cpp.bat
```

默认参数是：全部 Orbbec 设备、相机 FPS 15、保存视频 FPS 15、录制 10 秒、显示预览窗口。预览窗口上方显示秒表、源帧率、输出帧率和 drift，保存的视频不叠加这些文字。

可以在 BAT 后面追加参数：

```bat
E:\abz_camera\cpp_multi_orbbec\start_multi_orbbec_cpp.bat --prefix testA --duration-sec 30 --width 1280 --height 720
```

常用参数：

```text
--prefix NAME             输出文件夹名前缀，最终为 NAME_当前时间
--width N --height N      指定 RGB 分辨率，0 表示自动选择
--camera-fps 15           让相机按 15fps 出流
--record-fps 15           保存视频时间轴为 15fps
--duration-sec 10         录制秒数；0 表示按回车或预览窗口 q 结束
--start-at-ms EPOCH_MS    指定 Unix epoch 毫秒时间戳定时启动
--delay-ms 1500           设备准备好后延迟多少毫秒统一启动
--max-cameras 2           最多录制几路；0 表示全部
--preview true            显示预览
--save-images true        额外按输出时间轴逐帧保存 JPG
```

## 多路对齐逻辑

程序先打开所有相机和视频写入器，然后计算一个统一 `start_epoch_ms`。每路相机只在这个时刻之后开始写入，元数据里每帧都有：

- `planned_epoch_ms`：该帧理论对应的统一时间轴毫秒
- `emit_epoch_ms`：程序实际写入该帧的主机时间
- `source_host_epoch_ms`：收到源帧的主机时间
- `device_timestamp_us`：Orbbec SDK 返回的设备硬件时间戳
- `source_frame_index`：SDK 源帧序号
- `duplicated`：这一帧是否复用了上一张源图

为了保证“录制几秒，视频就是几秒”，保存视频按 `record_fps` 的固定时间轴写入。如果某路相机实际出帧慢于 15fps，程序会重复上一帧补齐视频时间轴，并在 metadata 中标记 `duplicated=true`。这样视频时长不会漂移，同时你可以根据 metadata 判断实际相机源帧是否不足。

## 注意

- C++ 录制程序独占相机。运行它之前，先关闭原 Python/Web GUI 或其他正在使用相机的软件。
- 如果剪辑软件里看起来“2 帧/3 帧才动一次”，优先看 metadata 里的 `duplicated` 和 `source_frame_index`。若大量重复，说明设备实际没有按目标帧率提供新 RGB 帧，通常需要降低分辨率、换 USB 口、减少同一 USB 控制器上的设备数量，或改用 MJPG profile。
- 两路 USB 相机建议分接到不同 USB 控制器或主板后置 USB 口，避免带宽导致某一路源帧率下降。
