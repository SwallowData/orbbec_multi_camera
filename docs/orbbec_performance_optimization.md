# Orbbec 多相机录制系统性能优化技术详解

本文档详细说明针对 `orbbec_multi_rgb_recorder.py` 多相机 RGBD 录制系统的 7 项性能优化方案。每项优化从「为什么需要」出发，解释技术原理、实现思路和预期效果。

---

## 目录

1. [回调式帧捕获 + 队列解耦](#1-回调式帧捕获--队列解耦)
2. [FFmpeg 硬件加速编码](#2-ffmpeg-硬件加速编码)
3. [拆分 RGB/Depth 锁](#3-拆分-rgbdepth-锁)
4. [减少热路径内存拷贝](#4-减少热路径内存拷贝)
5. [元数据写入异步化](#5-元数据写入异步化)
6. [深度 PNG 批量写入](#6-深度-png-批量写入)
7. [Merge 脚本并行帧读取](#7-merge-脚本并行帧读取)

---

## 1. 回调式帧捕获 + 队列解耦

### 问题背景

当前录制器的主循环在单个线程中执行所有操作：

```
waitForFrames(100)  →  解码RGB  →  解码Depth  →  写视频  →  入队深度  →  更新计数  →  回到循环
```

30 FPS 意味着每帧预算 33ms。如果「写视频」这一步因为 CPU 负载高而耗时 8ms，那留给「取帧」的窗口就缩短了，SDK 内部缓冲区中的帧可能被丢弃——表现为录制视频中出现大量重复帧（duplicated frames）。

**核心矛盾：** 取帧（必须快）和写帧（天然慢）被绑在同一个线程里。

### 技术原理：生产者-消费者模式

生产者-消费者（Producer-Consumer）是经典的并发设计模式。核心思想：

- **生产者**只负责获取资源，以最快速度放入一个共享缓冲区（队列）
- **消费者**从缓冲区取出资源，按自己的节奏处理
- 两者的速度差异由缓冲区吸收，互不阻塞

```
生产者线程 (快)        共享队列          消费者线程 (慢)
┌──────────┐      ┌───────────┐      ┌──────────┐
│ 取帧+解码 │ ───▶ │ Queue(30) │ ───▶ │ 写视频    │
│ ~3-5ms   │      │ 缓冲区     │      │ 写深度PNG │
└──────────┘      └───────────┘      │ 写元数据   │
                                      └──────────┘
```

### Orbbec SDK 的回调机制

Orbbec SDK 的 `Pipeline.start(config, callback)` 方法接受一个回调函数。当相机产生新帧时，SDK 在其内部线程上调用这个回调，传入 `FrameSet` 对象。

```python
def on_frameset(frameset):
    # SDK 内部线程调用此函数
    # 必须快速返回，否则阻塞 SDK 的帧投递
    frame = frameset.colorFrame()
    bgr = color_frame_to_bgr(frame, ...)
    packet_queue.put(FramePacket(bgr=bgr, ...))  # 入队后立即返回

pipe.start(config, on_frameset)  # 注册回调，不再需要 waitForFrames
```

**关键约束：** 回调函数运行在 SDK 管理的线程上，必须：
1. 尽快返回（<5ms）
2. 不抛异常
3. 不执行阻塞 I/O（文件写入、网络请求等）

因此回调内只做两件事：解码（必须在此刻做，因为 SDK 可能回收帧缓冲区）和入队。

### 数据封装：FramePacket

用 dataclass 将一帧的所有相关信息打包为一个对象：

```python
@dataclass
class FramePacket:
    bgr: np.ndarray          # 解码后的 RGB 帧 (H, W, 3)
    depth_mm: np.ndarray     # 解码后的深度帧 (H, W), uint16
    source_host_epoch: float  # 主机时间戳
    source_monotonic: float   # 单调时钟
    device_ts_us: int        # 设备硬件时间戳
    source_seq: int          # 帧序号
    # ... depth 相关字段
```

写入线程从队列取出 `FramePacket` 后独占所有权，不需要担心数据被其他线程修改。

### 预期效果

| 指标 | 当前 | 优化后 |
|------|------|--------|
| 捕获线程每次迭代耗时 | 11-18ms (含写入) | 3-5ms (纯解码+入队) |
| 帧丢失风险 | 高 (写入慢时丢帧) | 低 (队列缓冲) |
| 队列满时行为 | N/A | 丢弃最旧的帧，保持延迟 |

---

## 2. FFmpeg 硬件加速编码

### 问题背景

`cv2.VideoWriter` 是 OpenCV 封装的视频编码器。在 Windows 上，`avc1` 或 `H264` fourcc 通常使用 openh264（Cisco 的开源 H.264 编码器）或 FFmpeg 的 libx264 软件编码。这些编码器运行在 CPU 上：

| 分辨率 | 软件编码耗时 |
|--------|------------|
| 1280x720 | 3-5ms/帧 |
| 1920x1080 | 5-15ms/帧 |

在双相机 + RGBD 模式下，仅视频编码就消耗 6-30ms CPU 时间。

### 技术原理：子进程 + 管道 + GPU 编码

FFmpeg 是一个命令行视频处理工具，支持通过管道（stdin）接收原始像素数据，在独立进程中完成编码和封装：

```
Python 进程                    FFmpeg 子进程
┌──────────────┐              ┌──────────────────┐
│ bgr.tobytes()│──stdin pipe──▶│ 解析 rawvideo    │
│              │              │ h264_nvenc 编码   │
│              │              │ 封装为 MP4        │
└──────────────┘              │ 写入磁盘          │
                              └──────────────────┘
```

**为什么用子进程而不是 GPU 库？**
1. FFmpeg 进程完全独立于 Python GIL（全局解释器锁），不占用 Python 线程时间
2. stdin 管道写入是内核级操作，对 Python 来说只是 `os.write()` 系统调用，耗时 <0.5ms
3. FFmpeg 内部用 C/C++ 实现，自带多线程编码，效率远超 Python 直接调用

### 硬件编码器选择

FFmpeg 支持多种硬件编码器，按优先级尝试：

| 编码器 | 硬件要求 | 编码速度 | CPU 占用 |
|--------|---------|---------|---------|
| `h264_nvenc` | NVIDIA GPU | 极快（1-3ms/帧） | 近乎为零 |
| `h264_qsv` | Intel 集显 (QuickSync) | 快（2-5ms/帧） | 低 |
| `libx264 -preset ultrafast` | 无（纯 CPU） | 中等（3-8ms/帧） | 高 |

自动检测逻辑：

```python
def detect_encoder():
    for encoder in ["h264_nvenc", "h264_qsv"]:
        if ffmpeg_encoder_available(encoder):
            return encoder
    return "libx264"  # 兜底
```

### FFmpegWriter 实现

```python
class FFmpegWriter:
    def __init__(self, path, fps, size, encoder="auto"):
        if encoder == "auto":
            encoder = detect_encoder()

        cmd = [
            "ffmpeg", "-y",
            "-f", "rawvideo",           # 输入格式：原始视频
            "-pix_fmt", "bgr24",        # 像素格式：OpenCV 的 BGR
            "-s", f"{size[0]}x{size[1]}",  # 分辨率
            "-r", str(fps),             # 帧率
            "-i", "-",                  # 从 stdin 读取
            "-c:v", encoder,            # 视频编码器
            "-pix_fmt", "yuv420p",      # 输出像素格式（H.264 标准）
            "-crf", "18",               # 质量参数（18=高质量）
            path                        # 输出文件
        ]
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,      # 写入端
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def write(self, bgr_frame):
        # 将 numpy 数组转为连续字节，写入 stdin 管道
        self.proc.stdin.write(bgr_frame.tobytes())

    def release(self):
        self.proc.stdin.close()         # 关闭输入，FFmpeg 完成封装
        self.proc.wait(timeout=10)      # 等待 FFmpeg 进程退出
```

**关于 `bgr.tobytes()`：** 这不是文件 I/O，而是将 numpy 数组的内存布局转为连续字节序列（C-contiguous），然后通过管道传给 FFmpeg。对 1280x720x3 的帧，这是 2.76MB 的内存拷贝，耗时 <0.3ms。

### 兜底策略

如果 FFmpeg 不在 PATH 中，或硬件编码器不可用，自动退回到 `cv2.VideoWriter`：

```python
try:
    writer = FFmpegWriter(path, fps, size)
except (FileNotFoundError, RuntimeError):
    writer = create_cv2_writer(path, fps, size)  # 原有方式
```

### 预期效果

| 指标 | cv2.VideoWriter | FFmpegWriter (NVENC) |
|------|----------------|---------------------|
| 每帧写入耗时 | 3-15ms | <0.5ms (stdin write) |
| CPU 占用 | 高 | 低 |
| GPU 参与否 | 否 | 是 |
| 输出格式 | MP4 (avc1/mp4v) | MP4 (h264) |

---

## 3. 拆分 RGB/Depth 锁

### 问题背景

当前代码使用单个 `self.lock`（`threading.Lock`）保护所有共享状态：

```python
with self.lock:
    self.latest_bgr = bgr.copy()          # RGB 状态
    self.latest_depth = depth_mm.copy()    # Depth 状态
```

问题在于：当写入线程读取 `latest_bgr` 写视频时，捕获线程无法更新 `latest_depth`，反之亦然。两个完全独立的数据集被同一把锁保护，造成不必要的竞争。

### 技术原理：锁粒度细化

锁的粒度越细，线程之间的阻塞越少。将一个大锁拆为多个小锁，每个只保护逻辑上独立的数据：

```
修改前（一把大锁）：
  线程A: ──lock─────────────────────────────unlock──
  线程B:                        ──等待──────────────lock──unlock──

修改后（两把小锁）：
  线程A: ──rgb_lock──unlock──────depth_lock──unlock──
  线程B:       ──rgb_lock──unlock──  ──depth_lock──unlock──
```

**死锁预防：** 拆分后的关键是确保没有线程同时持有两把锁，或所有线程以相同顺序获取锁。在本场景中，RGB 和 Depth 状态完全独立，不需要同时持有两把锁，因此不存在死锁风险。

### 实现

```python
# 修改前
self.lock = threading.Lock()

# 修改后
self.rgb_lock = threading.Lock()     # 保护: latest_bgr, latest_source_*, source_frames, frame_records, ...
self.depth_lock = threading.Lock()   # 保护: latest_depth, latest_depth_*, depth_records, ...
```

在捕获循环中：

```python
# RGB 更新和 Depth 更新使用不同的锁，互不阻塞
with self.rgb_lock:
    self.latest_bgr = bgr
    self.latest_source_host_epoch = time.time()

with self.depth_lock:
    self.latest_depth = depth_mm
    self.latest_depth_host_epoch = time.time()
```

### 预期效果

- 减少锁等待时间（尤其在高帧率场景下）
- RGB 写入和 Depth 写入可并行进行
- 实现简单，风险极低

---

## 4. 减少热路径内存拷贝

### 问题背景

当前代码在多个位置创建 numpy 数组的完整拷贝：

```python
# 捕获线程（run 方法）
self.latest_bgr = bgr.copy()         # ~2.7MB (1280x720x3)
self.latest_depth = depth_mm.copy()  # ~0.6MB (640x480x2)

# 写入线程（write_due_frames 方法）
bgr = self.latest_bgr.copy()         # 又拷贝一次
depth_mm = self.latest_depth.copy()  # 又拷贝一次
```

每帧至少 4 次完整数组拷贝，总计约 6.6MB 内存分配和拷贝。虽然单次拷贝只需 0.3-0.5ms，但累积起来占用 1-2ms/帧。

### 为什么需要拷贝？

拷贝的根本原因是**共享可变状态**：捕获线程和写入线程通过 `self.latest_bgr` 共享数据。如果不拷贝，写入线程正在写视频时，捕获线程可能覆盖 `latest_bgr` 的内存，导致写入线程写出损坏的帧。

这是经典的多线程共享状态问题——如果不拷贝，就需要用锁保护整个写入过程，这又会导致锁持有时间过长。

### 技术原理：所有权转移

如果数据在某个时刻只有一个线程访问（独占所有权），就不需要拷贝。队列的生产者-消费者模式天然实现了所有权转移：

```
生产者创建数据 → 入队（所有权交给队列）→ 消费者出队（获得独占所有权）
```

消费者从队列取出数据后，没有任何其他线程会修改它，所以不需要拷贝：

```python
# 生产者（回调线程）
def on_frameset(frameset):
    bgr = color_frame_to_bgr(frame, ...)  # 新分配的数组，回调独占
    packet = FramePacket(bgr=bgr, ...)
    queue.put(packet)  # 所有权转移给队列
    # 回调不再持有 bgr 的引用

# 消费者（写入线程）
def writer_loop():
    packet = queue.get()  # 从队列获得独占所有权
    writer.write(packet.bgr)  # 直接使用，不需要 copy()
```

### 预览线程的特殊处理

预览线程需要将帧编码为 JPEG 发送给 Web GUI。它不能和写入线程共享同一个数组引用（编码耗时 5-15ms）。解决方案：

```python
# 回调中将同一帧引用分别放入两个队列
rgb_queue.put(packet)          # 写入队列
preview_bgr = packet.bgr      # 预览用引用（不拷贝）
```

预览线程编码时如果需要长时间持有帧数据，由预览线程自行决定是否拷贝。因为 JPEG 编码（`cv2.imencode`）是只读操作，不会修改输入数组，所以引用共享是安全的。

### 预期效果

- 每帧省 2-4 次数组拷贝（约 1-2ms）
- 减少 GC 压力（少分配临时大数组）
- 配合队列架构（优化 1）效果最佳

---

## 5. 元数据写入异步化

### 问题背景

录制过程中每 5 秒写一次元数据 JSON 文件：

```python
def write_metadata(self, final):
    data = self.metadata(final=final)  # 构建 JSON 对象
    json_str = json.dumps(data, indent=2)  # 序列化
    tmp_path.write_text(json_str)  # 写入临时文件
    tmp_path.replace(self.metadata_path)  # 原子替换
```

60 秒录制后 `frame_records` 列表有 1800 条记录（每条 15+ 字段）。`json.dumps()` 序列化耗时 2-5ms，文件 I/O 耗时 1-3ms。总计 3-8ms 的阻塞。

### 技术原理：线程池异步提交

`concurrent.futures.ThreadPoolExecutor` 提供了一种简单的异步执行机制：

```python
from concurrent.futures import ThreadPoolExecutor

executor = ThreadPoolExecutor(max_workers=1)

# 同步调用（阻塞当前线程 3-8ms）
write_metadata(final=False)

# 异步提交（立即返回，由线程池中的线程执行）
executor.submit(write_metadata, final=False)
```

`executor.submit()` 返回一个 `Future` 对象，但这里我们不需要等待结果——元数据写入是「尽力而为」的操作，即使延迟几百毫秒也完全可接受。

### 线程安全考量

`write_metadata()` 读取 `self.frame_records` 列表。如果写入线程正在向列表追加记录，同时元数据线程正在序列化列表，可能导致不一致。

解决方案：在 `write_metadata()` 中先创建快照：

```python
def write_metadata(self, final):
    with self.rgb_lock:
        records_snapshot = list(self.frame_records)  # 浅拷贝，<0.1ms
    # 用快照构建 JSON，不持锁
    data = {"frame_timestamps": records_snapshot, ...}
    ...
```

### 预期效果

- 每次元数据写入省 3-8ms 阻塞（每 5 秒一次）
- 对帧率无直接影响，但减少写入线程的间歇性卡顿

---

## 6. 深度 PNG 批量写入

### 问题背景

深度帧以 uint16 PNG 格式保存。PNG 使用 DEFLATE 压缩，对 640x480x2 的深度图：

```python
cv2.imwrite(str(depth_path), depth_mm)  # 默认压缩级别 3
```

单次写入耗时 5-10ms。在 30 FPS RGBD 模式下，每秒需要写入 30 张 PNG，总耗时 150-300ms。深度写入线程虽然有独立队列，但如果写入速度跟不上帧率，队列会满并丢弃帧。

### 优化 A：降低 PNG 压缩级别

PNG 压缩级别 0-9（0=不压缩，9=最大压缩）：

```python
cv2.imwrite(str(depth_path), depth_mm, [cv2.IMWRITE_PNG_COMPRESSION, 1])
```

| 压缩级别 | 写入耗时 | 文件大小 (640x480 uint16) |
|---------|---------|--------------------------|
| 0 | ~1ms | ~600KB |
| 1 | ~2ms | ~350KB |
| 3 (默认) | ~5ms | ~300KB |
| 6 | ~10ms | ~250KB |
| 9 | ~20ms | ~220KB |

级别 1 是速度和体积的良好平衡——文件只大 15-20%，但写入速度快 2-3 倍。

### 优化 B：批量并行写入

OpenCV 的 C++ 底层在执行 `imwrite` 时会释放 Python GIL（全局解释器锁）。这意味着多个线程可以真正并行执行 PNG 编码：

```python
from concurrent.futures import ThreadPoolExecutor, as_completed

batch = []
while len(batch) < batch_size:
    item = depth_queue.get(timeout=0.5)
    batch.append(item)

with ThreadPoolExecutor(max_workers=3) as pool:
    futures = {pool.submit(write_single_depth, item): item for item in batch}
    for future in as_completed(futures):
        record = future.result()
        csv_writer.writerow(record)
```

为什么 GIL 在这里不是问题？
- `cv2.imwrite()` 底层调用 libpng 的 C 函数
- OpenCV 的 Python binding 在调用 C 函数前通过 `Py_BEGIN_ALLOW_THREADS` 释放 GIL
- 因此多个 Python 线程可以同时执行 `cv2.imwrite()`，由操作系统调度到不同 CPU 核心

### 预期效果

- 单帧写入：5-10ms → 2-3ms（降低压缩级别）
- 批量写入：3 帧并行 ≈ 单帧时间（3 帧同时编码）
- 深度帧丢弃率显著降低

---

## 7. Merge 脚本并行帧读取

### 问题背景

`merge_multi_orbbec_session.py` 的 `render_video()` 函数从两路相机视频中逐帧对齐合并：

```python
for pair in pairs:
    ok_a, a_frame, current_a = seek_or_read(cap_a, current_a, pair.a_index)  # 1-3ms
    ok_b, b_frame, current_b = seek_or_read(cap_b, current_b, pair.b_index)  # 1-3ms
    fused = fuse_frames(a_frame, b_frame, mode)
    writer.write(fused)
```

两路视频串行读取，总读取时间 = A路时间 + B路时间。

### 技术原理：并行 I/O

视频解码（`cv2.VideoCapture.read()`）是 I/O 密集型操作（从磁盘读取 + H.264 解码）。OpenCV 的 `cap.read()` 在 C++ 层释放 GIL，因此两个线程可以真正并行解码：

```python
from concurrent.futures import ThreadPoolExecutor

with ThreadPoolExecutor(max_workers=2) as pool:
    for pair in pairs:
        # 并行读取两路视频的对应帧
        future_a = pool.submit(seek_or_read, cap_a, current_a, pair.a_index)
        future_b = pool.submit(seek_or_read, cap_b, current_b, pair.b_index)

        ok_a, a_frame, current_a = future_a.result()
        ok_b, b_frame, current_b = future_b.result()

        writer.write(fuse_frames(a_frame, b_frame, mode))
```

### 为什么不用多进程？

多进程（`multiprocessing`）在视频解码场景中不合适：
1. `cv2.VideoCapture` 对象不能跨进程传递（不可 pickle）
2. 进程间通信（传递 numpy 帧）的序列化开销 > 解码本身
3. 线程 + GIL 释放已足够实现并行解码

### 预期效果

- 合并速度提升约 40-50%（两路解码并行）
- 1000 帧视频合并：~6-8s → ~3-4s

---

## 附录：Python GIL 与本项目的关 系

Python 的全局解释器锁（GIL）在同一时刻只允许一个线程执行 Python 字节码。但本项目中的关键操作（视频编码、PNG 写入、FFmpeg 子进程）都是 C/C++ 实现，执行时会释放 GIL：

| 操作 | 是否释放 GIL | 真正并行？ |
|------|-------------|----------|
| `cv2.VideoWriter.write()` | 是 (OpenCV C++) | 是 |
| `cv2.imwrite()` | 是 (OpenCV C++) | 是 |
| `cv2.VideoCapture.read()` | 是 (OpenCV C++) | 是 |
| `numpy` 大数组运算 | 是 (C/FORTRAN) | 是 |
| `json.dumps()` | 否 (纯 Python) | 否 |
| `subprocess.Popen` stdin write | 部分 (OS 层面) | 是 |
| Python 列表/dict 操作 | 否 | 否 |

因此：
- 视频/图像的读写操作可以真正多线程并行
- JSON 序列化、列表操作等纯 Python 操作受 GIL 限制，但耗时很短
- FFmpeg 子进程完全独立于 Python 进程，不受 GIL 影响
