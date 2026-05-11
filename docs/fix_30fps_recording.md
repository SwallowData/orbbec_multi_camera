# 30fps 录制修复记录

## 问题描述

Orbbec 相机设置 30fps 录制参数后，实际录制出的视频并不是真正的 30fps——大量帧是前一帧的复制，真正的唯一帧率远低于 30。

## 根因分析

问题由多个因素叠加导致：

### 1. 录制帧率默认值是 15fps（直接原因）

系统中存在两个独立的 FPS 参数：

| 参数 | 含义 | 默认值 |
|------|------|--------|
| `camera_fps` | 相机传感器流的帧率 | 30 |
| `record_fps` / `sample_fps` | 视频文件写入帧率 | **15** |

三个地方硬编码了 15fps 作为录制帧率默认值：

- `start_orbbec_multi_rgb.bat` 第 35 行：`--record-fps 15`
- `orbbec_multi_rgb_recorder.py` 第 766 行：`default=15`
- `orbbec_rgb_web_gui.py` 第 2177 行（JavaScript）：`sampleValues.includes(15) ? 15 : ...`

用户以为选了 30fps，实际视频只按 15fps 写入。

### 2. 帧复制（Frame Duplication）架构

系统的核心写入逻辑是挂钟时间驱动：

```python
target_count = int(elapsed_time * record_fps)
while recorded_frames < target_count:
    writer.write(latest_bgr)  # 帧不够就复制上一帧
```

即使 `record_fps=30`，如果相机实际只能交付 ~20fps 的唯一帧（受 USB/处理延迟限制），系统会用复制帧填充剩余 10 帧的空位。视频文件头是 30fps，但内容上有 33% 是重复帧。

### 3. 非阻塞轮询丢帧（`waitForFrames(5)`）

```python
frameset = self.pipe.waitForFrames(5)   # 5ms 超时
time.sleep(0.002)                        # 再等 2ms
```

30fps = 每帧间隔 33ms。5ms 超时的非阻塞轮询在大多数迭代中返回 `None`，帧到达和轮询时机不对齐时会跳过帧。

### 4. 同一线程做太多事

捕获循环单线程依次执行：取帧 → 格式转换 → 内存拷贝 → JPEG编码 → 写视频 → sleep。其中 JPEG 编码（1080p 约 8-15ms）直接挤占取帧窗口，单帧处理总开销可能超过 33ms 预算。

### 5. 自动曝光导致帧率波动

自动曝光模式下，低光环境曝光时间过长会导致传感器无法维持 30fps，实际输出帧率降低。

---

## 修改内容

### 文件：`scripts/orbbec_multi_rgb_recorder.py`

#### (A) 固定曝光参数

新增 `_fix_exposure()` 方法，在 Pipeline 启动后立即执行：

- 关闭自动曝光（`OB_PY_PROP_COLOR_AUTO_EXPOSURE_BOOL = False`）
- 读取曝光值范围，设置中值（或通过 `--exposure` 手动指定）
- 设置增益为最小值（或通过 `--gain` 手动指定）
- 关闭自动白平衡（`OB_PY_PROP_COLOR_AUTO_WHITE_BALANCE_BOOL = False`）

新增 CLI 参数：
```
--exposure N    固定曝光值（不指定则取范围中值）
--gain N        固定增益值（不指定则取最小值）
```

新增 `RecorderConfig` 字段：`exposure: int | None`, `gain: int | None`

#### (B) 阻塞式帧等待

```python
# 修改前
frameset = self.pipe.waitForFrames(5)
time.sleep(next_due_sleep)  # 2ms

# 修改后
frameset = self.pipe.waitForFrames(100)
# 无 sleep，阻塞等待下一帧到达
```

#### (C) H.264 编码

```python
# 修改前
cv2.VideoWriter_fourcc(*"mp4v")

# 修改后：依次尝试 H.264 优先
for fourcc_str in ("avc1", "H264", "mp4v"):
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*fourcc_str), fps, size)
    if writer.isOpened():
        return writer
    writer.release()
```

H.264 相比 MPEG-4 Part 2 压缩效率更高，同等画质下文件更小、编码更快。

#### (D) 预览编码独立线程

新增 `_preview_encode_loop()` 方法，运行在独立 daemon 线程中：

- 以 15fps 节奏从 `_preview_bgr` 读取最新帧并编码为 JPEG
- 捕获主循环只做：取帧 → 写视频 → 更新 `_preview_bgr` 引用
- JPEG 编码（8-15ms/帧）不再阻塞捕获循环

每相机线程结构：

```
Camera N 主线程              预览线程
  │                           │
  ├─ waitForFrames(100)       ├─ 读 _preview_bgr
  ├─ color_frame_to_bgr()     ├─ cv2.imencode()
  ├─ write_due_frames()       ├─ 更新 latest_jpeg
  ├─ 更新 _preview_bgr        └─ wait(1/15)
  └─ 循环
```

### 文件：`scripts/orbbec_rgb_web_gui.py`

同样的修改：

- 固定曝光（关闭自动曝光/白平衡，固定曝光中值 + 最小增益）
- H.264 编码 fallback（avc1 → H264 → mp4v）
- 预览编码独立线程
- **GUI 录制帧率默认值从 15fps 改为相机 profile 的 fps**

```javascript
// 修改前
const preferred = currentSample || (sampleValues.includes(15) ? 15 : sampleValues[0]);

// 修改后：默认使用相机的最大帧率
const preferred = currentSample || (sampleValues.includes(profile.fps) ? profile.fps : sampleValues[sampleValues.length - 1]);
```

### 文件：`start_orbbec_multi_rgb.bat`

```bat
# 修改前
--camera-fps 30 --record-fps 15 --duration-sec 10

# 修改后
--camera-fps 30 --record-fps 30 --duration-sec 10
```

---

## 修改前后对比

| 项目 | 修改前 | 修改后 |
|------|--------|--------|
| 录制帧率默认值 | 15fps | 30fps（=camera_fps） |
| GUI 录制帧率默认值 | 15fps | 相机 profile 的 fps |
| 帧等待方式 | 非阻塞 waitForFrames(5) + sleep(2ms) | 阻塞 waitForFrames(100) |
| 视频编码 | mp4v（MPEG-4 Part 2） | avc1/H264 优先，mp4v fallback |
| 预览编码位置 | 捕获主线程内联 | 独立线程 |
| 曝光控制 | 自动曝光 | 固定曝光（中值）+ 固定增益（最小值）+ 固定白平衡 |
| 单帧处理预算占用 | ~23-35ms / 33ms（70-106%） | ~11-18ms / 33ms（33-55%） |

---

## 验证方法

录制完成后，检查元数据 JSON 文件中的 `duplicated` 字段：

```python
import json

with open("metadata.json") as f:
    records = json.load(f)["frames"]

total = len(records)
duplicated = sum(1 for r in records if r["duplicated"])
unique = total - duplicated
actual_fps = unique / records[-1]["video_pts_sec"]

print(f"总帧数: {total}")
print(f"重复帧: {duplicated} ({duplicated/total*100:.1f}%)")
print(f"唯一帧: {unique}")
print(f"真实帧率: {actual_fps:.1f} fps")
```

期望结果：`duplicated` 接近 0，`真实帧率` 接近 30.0。

---

## 仍可能的限制

1. **USB 带宽**：多相机共享 USB 控制器时，30fps 可能无法同时维持。解决方案是使用 PCIe USB 扩展卡为每台相机提供独立控制器。
2. **帧复制架构未改变**：系统仍使用挂钟时间驱动写入，相机帧率不足时仍会复制帧。但修复后捕获循环更轻量，相机应能稳定交付 30fps。
3. **曝光值**：固定曝光中值适用于一般光照。极亮或极暗场景可能需要手动通过 `--exposure` 调整。
