# Orbbec 多路视频上下合并说明

## 已生成的合并结果

已对下面这个 session 做上下路合并：

```text
E:\abz_camera\outputs\rgb_recordings\multi_orbbec_20260508_141806_374
```

输出文件：

```text
E:\abz_camera\outputs\rgb_recordings\multi_orbbec_20260508_141806_374\multi_orbbec_20260508_141806_374_vstack_aligned.mp4
E:\abz_camera\outputs\rgb_recordings\multi_orbbec_20260508_141806_374\multi_orbbec_20260508_141806_374_vstack_aligned.alignment.csv
```

合并方式：

```text
camera_00 在上方
camera_01 在下方
按 frame_timestamps[].planned_host_epoch 对齐
```

本次对齐结果：

```text
camera_00 frames: 1206
camera_01 frames: 1206
matched frames: 1206
max_delta_ms: 0.000000
output: 1920x2160, 30 FPS, 1206 frames
```

## 自动合并逻辑

现在多路录制结束后会自动合并，不需要再手动运行合并脚本：

- 使用 `E:\abz_camera\start_orbbec_gui.bat` 打开 GUI 后，勾选多路录制并点击停止录制，后台会自动在本次 session 文件夹内生成合并视频。
- 使用 `E:\abz_camera\scripts\orbbec_multi_rgb_recorder.py` 命令行录制时，录制完成后默认也会自动合并。
- 合并输出固定保存在同一个 session 文件夹内，命名为 `{session_name}_vstack_aligned.mp4`。
- 对齐明细保存为 `{session_name}_vstack_aligned.alignment.csv`。
- 默认布局是 `camera_00` 在上、`camera_01` 在下，按 `planned_host_epoch` 毫秒时间戳对齐。

如果命令行只想录制、不想自动合并，可以加：

```bat
C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe E:\abz_camera\scripts\orbbec_multi_rgb_recorder.py --no-auto-merge
```

## 以后如何合并

脚本位置：

```text
E:\abz_camera\scripts\merge_multi_orbbec_session.py
```

BAT 启动器：

```text
E:\abz_camera\merge_multi_orbbec_session.bat
```

合并指定 session：

```bat
E:\abz_camera\merge_multi_orbbec_session.bat "E:\abz_camera\outputs\rgb_recordings\multi_orbbec_20260508_141806_374"
```

不传参数时，会自动合并 `outputs\rgb_recordings` 中最新的多路 session：

```bat
E:\abz_camera\merge_multi_orbbec_session.bat
```

高级用法：

```bat
C:\Users\<USER>\miniconda3\envs\orbbec_py39\python.exe E:\abz_camera\scripts\merge_multi_orbbec_session.py ^
  --session-dir "E:\abz_camera\outputs\rgb_recordings\multi_orbbec_20260508_141806_374" ^
  --mode vstack ^
  --timestamp-key planned_host_epoch ^
  --tolerance-ms 1
```

参数说明：

- `--mode vstack`：上下拼接，默认方式。
- `--mode hstack`：左右拼接。
- `--timestamp-key planned_host_epoch`：使用录制计划时间戳对齐，适合同一次多路采集。
- `--timestamp-key emit_host_epoch`：使用实际写出时间戳对齐，用于排查写帧延迟。
- `--draw-timestamp`：把时间戳和源帧号烧录到输出视频画面上。
- `--dry-run`：只检查匹配关系并写 alignment CSV，不渲染 MP4。

`alignment.csv` 是合并审计文件，每一行记录输出帧对应的两路源帧：

```text
output_frame,timestamp_ms,a_frame,a_time_ms,b_frame,b_time_ms,delta_ms
```
