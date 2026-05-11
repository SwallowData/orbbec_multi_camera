from __future__ import annotations

import argparse
import csv
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import merge_multi_orbbec_session as merge_rec


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SDK_ROOT = (
    PROJECT_ROOT
    / "third_party"
    / "orbbec_sdk_python"
    / "OrbbecSDK_Python_v1.1.4_win_x64_release"
    / "python3.9"
)
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "outputs" / "multi_rgb_recordings"
DEFAULT_RGBD_OUTPUT_DIR = PROJECT_ROOT / "outputs" / "rgbd_recordings"
INVALID_FILENAME_CHARS = '<>:"/\\|?*'


def configure_sdk_paths(sdk_root: Path = DEFAULT_SDK_ROOT) -> None:
    sdk_root = sdk_root.resolve()
    python_lib = sdk_root / "lib" / "python_lib"
    c_lib = sdk_root / "lib" / "c_lib"
    if not python_lib.exists() or not c_lib.exists():
        raise FileNotFoundError(f"Orbbec SDK Python 3.9 library not found under {sdk_root}")

    os.environ.setdefault("GLOG_minloglevel", "3")
    sys.path.insert(0, str(python_lib))
    os.environ["PATH"] = f"{c_lib}{os.pathsep}{os.environ.get('PATH', '')}"
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(str(c_lib))


def sanitize_path_part(value: Any, fallback: str = "session") -> str:
    raw = str(value or "").strip()
    cleaned = "".join("_" if char in INVALID_FILENAME_CHARS or ord(char) < 32 else char for char in raw)
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip(" ._")
    return (cleaned or fallback)[:96]


def safe_decode(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def sdk_exception_message(exc: Exception) -> str:
    text = str(exc) or exc.__class__.__name__
    detail = repr(exc)
    match = re.search(r"'message': b(['\"])(.*?)\1", detail)
    if match:
        message = match.group(2).encode("utf-8", errors="replace").decode("unicode_escape", errors="replace")
        if message and message not in text:
            return f"{text}: {message}"
    return text


def utc_iso_from_epoch(epoch_sec: float, timespec: str = "milliseconds") -> str:
    return datetime.fromtimestamp(epoch_sec, tz=timezone.utc).isoformat(timespec=timespec)


def local_stamp_from_epoch(epoch_sec: float) -> str:
    return datetime.fromtimestamp(epoch_sec).strftime("%Y%m%d_%H%M%S_%f")[:19]


def parse_resolution(value: str | None) -> tuple[int, int]:
    text = str(value or "").strip().lower()
    if text in ("", "auto", "0", "0x0"):
        return 0, 0
    match = re.fullmatch(r"(\d+)\s*[x*]\s*(\d+)", text)
    if not match:
        raise ValueError(f"Invalid resolution: {value!r}. Expected auto or WIDTHxHEIGHT.")
    return int(match.group(1)), int(match.group(2))


def jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def enum_value(value: Any) -> int:
    return int(getattr(value, "value", value))


def format_name(value: Any, ob: Any) -> str:
    fmt = enum_value(value)
    known = {
        enum_value(ob.OB_PY_FORMAT_MJPG): "MJPG",
        enum_value(ob.OB_PY_FORMAT_RGB888): "RGB888",
        enum_value(ob.OB_PY_FORMAT_BGR): "BGR",
        enum_value(ob.OB_PY_FORMAT_BGRA): "BGRA",
        enum_value(ob.OB_PY_FORMAT_YUYV): "YUYV",
        enum_value(ob.OB_PY_FORMAT_UYVY): "UYVY",
        enum_value(ob.OB_PY_FORMAT_I420): "I420",
    }
    return known.get(fmt, f"FORMAT_{fmt}")


def frame_timestamp_us(frame: Any) -> int | None:
    for name in ("timeStampUs", "timeStamp"):
        method = getattr(frame, name, None)
        if callable(method):
            try:
                return int(method())
            except Exception:
                continue
    return None


def color_frame_to_bgr(frame: Any, ob: Any, width: int, height: int) -> Any:
    import cv2
    import numpy as np

    if frame.dataSize() == 0:
        return None

    data = np.asarray(frame.data(), dtype=np.uint8)
    fmt = frame.format()
    if fmt == ob.OB_PY_FORMAT_MJPG:
        bgr = cv2.imdecode(data, cv2.IMREAD_COLOR)
    elif fmt == ob.OB_PY_FORMAT_RGB888:
        rgb = np.resize(data, (height, width, 3))
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    elif fmt == ob.OB_PY_FORMAT_BGR:
        bgr = np.resize(data, (height, width, 3))
    elif fmt == ob.OB_PY_FORMAT_BGRA:
        bgra = np.resize(data, (height, width, 4))
        bgr = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
    elif fmt == ob.OB_PY_FORMAT_YUYV:
        yuyv = np.resize(data, (height, width, 2))
        bgr = cv2.cvtColor(yuyv, cv2.COLOR_YUV2BGR_YUYV)
    elif fmt == ob.OB_PY_FORMAT_UYVY:
        uyvy = np.resize(data, (height, width, 2))
        bgr = cv2.cvtColor(uyvy, cv2.COLOR_YUV2BGR_UYVY)
    elif fmt == ob.OB_PY_FORMAT_I420:
        yuv = data.reshape((height * 3 // 2, width))
        bgr = cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420)
    else:
        raise ValueError(f"Unsupported color format: {format_name(fmt, ob)}")

    if bgr is not None and (bgr.shape[1] != width or bgr.shape[0] != height):
        bgr = cv2.resize(bgr, (width, height))
    return bgr


def depth_frame_to_uint16(frame: Any) -> Any:
    import numpy as np

    width = frame.width()
    height = frame.height()
    data = np.asarray(frame.data(), dtype=np.uint8)
    data = np.resize(data, (height, width, 2))
    low = data[:, :, 0].astype(np.uint16)
    high = data[:, :, 1].astype(np.uint16)
    depth = low | (high << 8)
    value_scale = float(frame.getValueScale())
    if value_scale != 1.0:
        depth = (depth.astype(np.float32) * value_scale).clip(0, 65535).astype(np.uint16)
    return depth


def depth_to_preview_bgr(depth_mm: Any, max_depth_mm: int = 5000) -> Any:
    import cv2
    import numpy as np

    depth = np.asarray(depth_mm, dtype=np.uint16)
    valid = depth > 0
    scaled = np.zeros(depth.shape, dtype=np.uint8)
    if valid.any():
        limit = max(1, int(max_depth_mm))
        values = np.clip(depth[valid].astype(np.float32), 0, limit)
        scaled[valid] = (255 - (values / limit * 255)).astype(np.uint8)
    cmap = getattr(cv2, "COLORMAP_TURBO", cv2.COLORMAP_JET)
    preview = cv2.applyColorMap(scaled, cmap)
    preview[~valid] = (0, 0, 0)
    return preview


def _ffmpeg_available() -> bool:
    try:
        result = subprocess.run(
            ["ffmpeg", "-version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
        return result.returncode == 0
    except Exception:
        return False


def _detect_ffmpeg_encoder() -> str | None:
    if not _ffmpeg_available():
        return None
    for encoder in ("h264_nvenc", "h264_qsv", "libx264"):
        try:
            result = subprocess.run(
                ["ffmpeg", "-hide_banner", "-encoders"],
                capture_output=True, text=True, timeout=5,
            )
            if encoder.replace("_", "") in result.stdout.replace("_", "").replace("-", ""):
                return encoder
        except Exception:
            continue
    return "libx264" if _ffmpeg_available() else None


class FFmpegWriter:
    def __init__(self, path: str, fps: int, size: tuple[int, int], encoder: str | None = None) -> None:
        if encoder is None:
            encoder = _detect_ffmpeg_encoder() or "libx264"

        extra = []
        if encoder == "libx264":
            extra = ["-preset", "ultrafast", "-crf", "18"]
        elif encoder in ("h264_nvenc", "h264_qsv"):
            extra = ["-qp", "20"]

        cmd = [
            "ffmpeg", "-y",
            "-f", "rawvideo", "-pix_fmt", "bgr24",
            "-s", f"{size[0]}x{size[1]}", "-r", str(fps),
            "-i", "-",
            "-c:v", encoder, "-pix_fmt", "yuv420p",
            *extra,
            path,
        ]
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._width, self._height = size

    def write(self, frame: Any) -> None:
        self.proc.stdin.write(frame.tobytes())

    def release(self) -> None:
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=15)
        except Exception:
            self.proc.kill()

    def isOpened(self) -> bool:
        return self.proc.poll() is None


@dataclass(frozen=True)
class ColorProfile:
    profile_index: int
    width: int
    height: int
    fps: int
    format_value: int
    format_name: str

    @property
    def label(self) -> str:
        return f"{self.width}x{self.height} @ {self.fps} FPS ({self.format_name})"


@dataclass(frozen=True)
class DeviceInfo:
    index: int
    name: str
    serial: str
    uid: str
    vid: int | None
    pid: int | None


@dataclass
class RecorderConfig:
    output_dir: Path
    prefix: str
    width: int
    height: int
    camera_fps: int
    record_fps: int
    duration_sec: float
    max_cameras: int
    format_name: str
    delay_ms: int
    start_at_ms: int | None
    preview: bool
    save_images: bool
    exposure: int | None
    gain: int | None
    enable_depth: bool = False
    depth_width: int = 0
    depth_height: int = 0
    depth_queue_size: int = 120
    save_depth_preview_video: bool = True
    depth_preview_max_mm: int = 5000
    use_ffmpeg: bool = True
    ffmpeg_encoder: str | None = None


@dataclass
class FramePacket:
    bgr: Any
    depth_mm: Any | None
    source_host_epoch: float
    source_monotonic: float
    device_ts_us: int | None
    source_seq: int
    depth_host_epoch: float = 0.0
    depth_monotonic: float = 0.0
    depth_device_ts_us: int | None = None
    depth_source_seq: int = 0
    depth_value_scale: float = 1.0
    depth_min_mm: int = 0
    depth_max_mm: int = 0
    depth_valid_ratio: float = 0.0


def device_info_from_list(device_list: Any, index: int) -> DeviceInfo:
    def call(name: str) -> Any:
        method = getattr(device_list, name, None)
        if not callable(method):
            return None
        try:
            return method(index)
        except Exception:
            return None

    return DeviceInfo(
        index=index,
        name=safe_decode(call("name")),
        serial=safe_decode(call("serialNumber")),
        uid=safe_decode(call("uid")),
        vid=jsonable(call("vid")),
        pid=jsonable(call("pid")),
    )


def get_color_profiles(pipe: Any, ob: Any) -> list[ColorProfile]:
    profile_list = pipe.getStreamProfileList(ob.OB_PY_SENSOR_COLOR)
    profiles: dict[tuple[int, int, int, int], ColorProfile] = {}
    for index in range(profile_list.count()):
        try:
            stream = profile_list.getProfile(index).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)
            key = (stream.width(), stream.height(), stream.fps(), enum_value(stream.format()))
            profiles.setdefault(
                key,
                ColorProfile(
                    profile_index=index,
                    width=stream.width(),
                    height=stream.height(),
                    fps=stream.fps(),
                    format_value=enum_value(stream.format()),
                    format_name=format_name(stream.format(), ob),
                ),
            )
        except Exception:
            continue
    return sorted(profiles.values(), key=lambda p: (p.width * p.height, p.fps, p.format_name), reverse=True)


def format_priority(name: str) -> int:
    priorities = {
        "MJPG": 0,
        "RGB888": 1,
        "BGR": 2,
        "YUYV": 3,
        "UYVY": 4,
        "I420": 5,
        "BGRA": 6,
    }
    return priorities.get(name.upper(), 99)


def select_profile(profiles: list[ColorProfile], cfg: RecorderConfig) -> ColorProfile:
    requested_format = cfg.format_name.upper()
    candidates: list[ColorProfile] = []
    for profile in profiles:
        if cfg.width and profile.width != cfg.width:
            continue
        if cfg.height and profile.height != cfg.height:
            continue
        if cfg.camera_fps and profile.fps != cfg.camera_fps:
            continue
        if requested_format != "AUTO" and profile.format_name.upper() != requested_format:
            continue
        candidates.append(profile)

    if not candidates:
        available = "\n".join(f"  - {profile.label}" for profile in profiles)
        raise RuntimeError(
            "No matching RGB profile for device. "
            f"Requested width={cfg.width}, height={cfg.height}, camera_fps={cfg.camera_fps}, "
            f"format={cfg.format_name}.\nAvailable:\n{available}"
        )

    return sorted(candidates, key=lambda p: (format_priority(p.format_name), -(p.width * p.height)))[0]


def select_depth_stream_profile(
    profile_list: Any,
    ob: Any,
    target_fps: int,
    target_width: int = 0,
    target_height: int = 0,
) -> Any:
    candidates: list[Any] = []
    for index in range(profile_list.count()):
        try:
            stream = profile_list.getProfile(index).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)
            candidates.append(stream)
        except Exception:
            continue
    if not candidates:
        raise RuntimeError("No depth stream profiles available.")

    target = int(target_fps) if target_fps > 0 else 30
    requested_resolution = target_width > 0 and target_height > 0
    if requested_resolution:
        matches = [stream for stream in candidates if int(stream.width()) == target_width and int(stream.height()) == target_height]
        if not matches:
            available = "\n".join(
                f"  - {int(stream.width())}x{int(stream.height())} @ {int(stream.fps())} FPS "
                f"{format_name(stream.format(), ob)}"
                for stream in sorted(candidates, key=lambda item: (int(item.width()) * int(item.height()), int(item.fps())))
            )
            raise RuntimeError(
                f"No depth profile for requested resolution {target_width}x{target_height}.\n"
                f"Available depth profiles:\n{available}"
            )
        candidates = matches

    def score(stream: Any) -> tuple[int, int, int, int]:
        fps = int(stream.fps())
        area = int(stream.width()) * int(stream.height())
        exact_fps = 0 if fps == target else 1
        fps_distance = abs(fps - target)
        area_score = 0 if requested_resolution else area
        return (exact_fps, fps_distance, area_score, enum_value(stream.format()))

    return sorted(candidates, key=score)[0]


def depth_support_error(pipe: Any, ob: Any, cfg: RecorderConfig) -> str:
    if not cfg.enable_depth:
        return ""
    try:
        depth_profiles = pipe.getStreamProfileList(ob.OB_PY_SENSOR_DEPTH)
        select_depth_stream_profile(
            depth_profiles,
            ob,
            cfg.record_fps,
            cfg.depth_width,
            cfg.depth_height,
        )
        return ""
    except Exception as exc:
        return sdk_exception_message(exc)


class MultiCameraRecorder(threading.Thread):
    def __init__(
        self,
        device: Any,
        info: DeviceInfo,
        profile: ColorProfile,
        cfg: RecorderConfig,
        session_dir: Path,
        session_name: str,
        start_wall_epoch: float,
        start_monotonic: float,
        depth_unavailable_reason: str = "",
    ) -> None:
        super().__init__(daemon=True)
        self.device = device
        self.info = info
        self.profile = profile
        self.cfg = cfg
        self.session_dir = session_dir
        self.session_name = session_name
        self.start_wall_epoch = start_wall_epoch
        self.start_monotonic = start_monotonic
        self.depth_unavailable_reason = depth_unavailable_reason
        self.stop_event = threading.Event()
        self.ready_event = threading.Event()
        self.error: str | None = None

        self.rgb_lock = threading.Lock()
        self.depth_lock = threading.Lock()

        serial_part = sanitize_path_part(info.serial or info.uid or f"device_{info.index}", f"device_{info.index}")
        camera_part = f"camera_{info.index:02d}_{serial_part}"
        base = f"{camera_part}_rgb_{profile.width}x{profile.height}_{cfg.record_fps}fps"
        self.video_path = session_dir / f"{base}.mp4"
        self.metadata_path = session_dir / f"{base}.json"
        self.image_dir = session_dir / f"{camera_part}_frames"
        self.depth_dir = session_dir / f"{camera_part}_depth_png"
        self.depth_csv_path = session_dir / f"{camera_part}_depth_frames.csv"
        self.depth_preview_video_path = session_dir / f"{camera_part}_depth_preview_{cfg.record_fps}fps.mp4"

        self.pipe = None
        self.writer = None
        self.camera_param: dict[str, Any] | None = None
        self.depth_profile: dict[str, Any] | None = None

        self.frame_queue: queue.Queue[FramePacket | None] = queue.Queue(maxsize=30)
        self._writer_thread: threading.Thread | None = None
        self._ob_module: Any = None
        self.latest_bgr: Any = None
        self.latest_source_host_epoch: float = 0.0
        self.latest_source_monotonic: float = 0.0
        self.latest_device_ts_us: int | None = None
        self.latest_source_seq: int = 0

        self.latest_jpeg: bytes | None = None
        self.latest_cond = threading.Condition()
        self.last_preview_encode_ts = 0.0
        self.last_metadata_write_ts = 0.0
        self.depth_queue: queue.Queue | None = None
        self.depth_writer_thread: threading.Thread | None = None

        self._preview_thread: threading.Thread | None = None
        self._preview_bgr: Any = None
        self._preview_lock = threading.Lock()

        self.recorded_frames = 0
        self.source_frames = 0
        self.duplicated_frames = 0
        self.placeholder_frames = 0
        self.frame_records: list[dict[str, Any]] = []
        self.source_frame_times: list[float] = []
        self.depth_source_frames = 0
        self.depth_saved_frames = 0
        self.depth_placeholder_frames = 0
        self.depth_queue_drops = 0
        self.depth_write_errors = 0
        self.depth_preview_frames = 0
        self.depth_preview_errors = 0
        self.depth_records: list[dict[str, Any]] = []
        self.timeline_frame_offset: int | None = None

        self._metadata_executor = ThreadPoolExecutor(max_workers=1)
        self._source_seq = 0
        self._depth_seq = 0
        self._depth_preview_writer: Any = None

    @staticmethod
    def _create_video_writer(path: str, fps: int, size: tuple[int, int], cfg: RecorderConfig | None = None) -> Any:
        if cfg and cfg.use_ffmpeg:
            try:
                w = FFmpegWriter(path, fps, size, encoder=cfg.ffmpeg_encoder)
                if w.isOpened():
                    return w
                w.release()
            except Exception:
                pass

        import cv2

        for fourcc_str in ("avc1", "H264", "mp4v"):
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*fourcc_str), fps, size)
            if writer.isOpened():
                return writer
            writer.release()
        raise RuntimeError(f"Failed to open video writer with any codec: {path}")

    def open_writer(self) -> None:
        if self.cfg.save_images:
            self.image_dir.mkdir(parents=True, exist_ok=True)
        if self.cfg.enable_depth:
            self.depth_dir.mkdir(parents=True, exist_ok=True)
            self.depth_queue = queue.Queue(maxsize=max(1, int(self.cfg.depth_queue_size)))
            self.depth_writer_thread = threading.Thread(target=self._depth_writer_loop, daemon=True)
            self.depth_writer_thread.start()
        self.writer = self._create_video_writer(
            str(self.video_path),
            self.cfg.record_fps,
            (self.profile.width, self.profile.height),
            self.cfg,
        )

    def _depth_writer_loop(self) -> None:
        import cv2

        fieldnames = [
            "frame_index", "timeline_frame_index", "timeline_offset_frames",
            "depth_file", "video_pts_sec",
            "planned_host_epoch", "planned_host_utc",
            "emit_host_epoch", "emit_host_utc",
            "source_host_epoch", "source_host_utc", "source_monotonic_sec",
            "device_timestamp_us", "depth_source_seq",
            "duplicated", "placeholder",
            "depth_width", "depth_height", "depth_value_scale",
            "min_depth_mm", "max_depth_mm", "valid_pixel_ratio",
            "queue_size_after_get",
            "write_start_epoch", "write_end_epoch",
            "write_latency_ms", "write_ok", "error",
        ]
        batch: list[dict[str, Any]] = []
        batch_size = 5

        def flush_batch() -> None:
            if not batch:
                return
            with ThreadPoolExecutor(max_workers=3) as pool:
                futures = {}
                for item in batch:
                    futures[pool.submit(self._write_single_depth, item, cv2)] = item
                for future in futures:
                    item = futures[future]
                    record = item["record"]
                    try:
                        write_start, write_end, ok, preview_ok, error = future.result()
                    except Exception as exc:
                        write_start, write_end, ok, preview_ok = 0, 0, False, False
                        error = str(exc)
                    record.update({
                        "queue_size_after_get": 0,
                        "write_start_epoch": write_start,
                        "write_end_epoch": write_end,
                        "write_latency_ms": round((write_end - write_start) * 1000, 3) if write_end else 0,
                        "write_ok": ok,
                        "error": error,
                    })
                    csv_writer.writerow({key: record.get(key, "") for key in fieldnames})
                    csv_file.flush()
                    self.depth_records.append(record)
                    if ok:
                        self.depth_saved_frames += 1
                    else:
                        self.depth_write_errors += 1
                    if self.cfg.save_depth_preview_video:
                        if preview_ok:
                            self.depth_preview_frames += 1
                        else:
                            self.depth_preview_errors += 1
            batch.clear()

        try:
            with self.depth_csv_path.open("w", newline="", encoding="utf-8") as csv_file:
                csv_writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
                csv_writer.writeheader()
                while True:
                    try:
                        item = self.depth_queue.get(timeout=0.5) if self.depth_queue is not None else None
                    except queue.Empty:
                        flush_batch()
                        continue
                    if item is None:
                        flush_batch()
                        break
                    batch.append(item)
                    if len(batch) >= batch_size:
                        flush_batch()
        finally:
            if self._depth_preview_writer is not None:
                self._depth_preview_writer.release()

    def _write_single_depth(self, item: dict[str, Any], cv2: Any) -> tuple:
        record = dict(item["record"])
        depth = item["depth"]
        write_start = time.time()
        error = ""
        ok = False
        preview_ok = False
        try:
            ok = bool(cv2.imwrite(str(item["path"]), depth, [cv2.IMWRITE_PNG_COMPRESSION, 1]))
            if not ok:
                error = "cv2.imwrite returned false"
        except Exception as exc:
            error = str(exc)
            ok = False
        if self.cfg.save_depth_preview_video and self._depth_preview_writer is not None:
            try:
                preview = depth_to_preview_bgr(depth, self.cfg.depth_preview_max_mm)
                self._depth_preview_writer.write(preview)
                preview_ok = True
            except Exception as exc:
                error = f"{error}; depth preview: {exc}" if error else f"depth preview: {exc}"
        write_end = time.time()
        return write_start, write_end, ok, preview_ok, error

    def stop_depth_writer(self) -> None:
        if self.depth_queue is not None:
            try:
                self.depth_queue.put(None, timeout=5)
            except Exception:
                pass
        if self.depth_writer_thread is not None:
            self.depth_writer_thread.join(timeout=10)
            self.depth_writer_thread = None

    def _fix_exposure(self) -> None:
        try:
            import Property
            device = self.pipe.getDevice() if self.pipe else self.device

            try:
                device.setBoolProperty(Property.OB_PY_PROP_COLOR_AUTO_EXPOSURE_BOOL, False)
            except Exception:
                pass

            try:
                device.setBoolProperty(Property.OB_PY_PROP_COLOR_AUTO_WHITE_BALANCE_BOOL, False)
            except Exception:
                pass
        except Exception:
            pass

    def _on_frameset(self, frameset: Any) -> None:
        try:
            ob = self._ob_module
            if ob is None:
                return

            bgr = None
            depth_mm = None
            source_host_epoch = time.time()
            source_monotonic = time.monotonic()
            device_ts_us_rgb = None
            device_ts_us_depth = None
            depth_host_epoch = 0.0
            depth_monotonic = 0.0
            depth_value_scale = 1.0
            depth_min_mm = 0
            depth_max_mm = 0
            depth_valid_ratio = 0.0

            frame = frameset.colorFrame()
            if frame is not None:
                bgr = color_frame_to_bgr(frame, ob, self.profile.width, self.profile.height)
                device_ts_us_rgb = frame_timestamp_us(frame)
                with self.rgb_lock:
                    self._source_seq += 1
                    self.source_frames += 1
                    self.source_frame_times.append(source_host_epoch)
                    self.latest_bgr = bgr.copy()
                    self.latest_source_host_epoch = source_host_epoch
                    self.latest_source_monotonic = source_monotonic
                    self.latest_device_ts_us = device_ts_us_rgb
                    self.latest_source_seq = self._source_seq
                    source_seq = self._source_seq
                with self._preview_lock:
                    self._preview_bgr = bgr
            else:
                source_seq = self._source_seq

            if self.cfg.enable_depth:
                depth_frame = frameset.depthFrame()
                if depth_frame is not None:
                    depth_mm = depth_frame_to_uint16(depth_frame)
                    valid = depth_mm > 0
                    valid_count = int(valid.sum())
                    valid_ratio = valid_count / depth_mm.size if depth_mm.size else 0.0
                    depth_min_mm = int(depth_mm[valid].min()) if valid_count else 0
                    depth_max_mm = int(depth_mm.max()) if depth_mm.size else 0
                    depth_value_scale = float(depth_frame.getValueScale())
                    device_ts_us_depth = frame_timestamp_us(depth_frame)
                    depth_host_epoch = time.time()
                    depth_monotonic = time.monotonic()
                    with self.depth_lock:
                        self._depth_seq += 1
                        self.depth_source_frames += 1
                        depth_source_seq = self._depth_seq
                else:
                    depth_source_seq = self._depth_seq
            else:
                depth_source_seq = self._depth_seq

            if bgr is not None:
                packet = FramePacket(
                    bgr=bgr,
                    depth_mm=depth_mm,
                    source_host_epoch=source_host_epoch,
                    source_monotonic=source_monotonic,
                    device_ts_us=device_ts_us_rgb,
                    source_seq=source_seq,
                    depth_host_epoch=depth_host_epoch,
                    depth_monotonic=depth_monotonic,
                    depth_device_ts_us=device_ts_us_depth,
                    depth_source_seq=depth_source_seq,
                    depth_value_scale=depth_value_scale,
                    depth_min_mm=depth_min_mm,
                    depth_max_mm=depth_max_mm,
                    depth_valid_ratio=depth_valid_ratio,
                )
                try:
                    self.frame_queue.put_nowait(packet)
                except queue.Full:
                    try:
                        self.frame_queue.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        self.frame_queue.put_nowait(packet)
                    except queue.Full:
                        pass
        except Exception:
            pass

    def prepare_pipe(self) -> None:
        import ObTypes as ob

        self._ob_module = ob
        import Pipeline

        self.pipe = Pipeline.Pipeline(self.device, None)
        config = Pipeline.Config()
        profiles = self.pipe.getStreamProfileList(ob.OB_PY_SENSOR_COLOR)
        selected = profiles.getProfile(self.profile.profile_index).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)
        config.enableStream(selected)
        if self.cfg.enable_depth:
            try:
                depth_profiles = self.pipe.getStreamProfileList(ob.OB_PY_SENSOR_DEPTH)
                depth_stream = select_depth_stream_profile(
                    depth_profiles,
                    ob,
                    self.cfg.record_fps,
                    self.cfg.depth_width,
                    self.cfg.depth_height,
                )
                config.enableStream(depth_stream)
                self.depth_profile = {
                    "width": depth_stream.width(),
                    "height": depth_stream.height(),
                    "fps": depth_stream.fps(),
                    "format_value": enum_value(depth_stream.format()),
                    "format_name": format_name(depth_stream.format(), ob),
                    "requested_width": self.cfg.depth_width,
                    "requested_height": self.cfg.depth_height,
                    "save_format": "uint16_png",
                    "preview_video_path": str(self.depth_preview_video_path) if self.cfg.save_depth_preview_video else None,
                    "preview_video_colormap": "TURBO" if hasattr(__import__("cv2"), "COLORMAP_TURBO") else "JET",
                    "preview_video_max_depth_mm": self.cfg.depth_preview_max_mm,
                    "depth_dir": str(self.depth_dir),
                    "depth_frames_csv": str(self.depth_csv_path),
                }
                try:
                    config.setAlignMode(ob.OB_PY_ALIGN_DISABLE)
                except Exception:
                    pass
            except Exception as exc:
                self.depth_unavailable_reason = sdk_exception_message(exc)
                self.cfg = replace(self.cfg, enable_depth=False, save_depth_preview_video=False)
        self.pipe.start(config, None)
        self._fix_exposure()
        try:
            self.camera_param = jsonable(self.pipe.getCameraParam())
        except Exception as exc:
            self.camera_param = {"error": str(exc)}

    def _preview_encode_loop(self) -> None:
        import cv2

        while not self.stop_event.is_set():
            with self._preview_lock:
                bgr = self._preview_bgr
            if bgr is not None:
                ok, encoded = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
                if ok:
                    with self.latest_cond:
                        self.latest_jpeg = encoded.tobytes()
                        self.latest_cond.notify_all()
            self.stop_event.wait(1 / 15)

    def _writer_loop(self) -> None:
        import cv2
        import numpy as np

        end_monotonic = self.start_monotonic + self.cfg.duration_sec if self.cfg.duration_sec > 0 else None

        while not self.stop_event.is_set():
            if end_monotonic is not None and time.monotonic() >= end_monotonic:
                break

            if self.writer is None:
                self.stop_event.wait(0.05)
                continue

            try:
                packet = self.frame_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if packet is None:
                break

            now = time.monotonic()
            if now < self.start_monotonic:
                continue

            timeline_target = self.target_count(now, final=False)
            with self.rgb_lock:
                has_rgb = True
            with self.depth_lock:
                has_depth = (not self.cfg.enable_depth) or True
            if not has_rgb or not has_depth:
                continue

            target = self.output_target_count(timeline_target)
            while self.recorded_frames < target:
                # Dequeue a fresh packet for each frame write
                try:
                    packet = self.frame_queue.get(timeout=0.1)
                except queue.Empty:
                    break
                if packet is None:
                    break

                if self.writer is None:
                    continue

                source_host_epoch = packet.source_host_epoch
                source_monotonic = packet.source_monotonic
                device_ts_us = packet.device_ts_us
                source_seq = packet.source_seq
                duplicated = bool(self.frame_records and self.frame_records[-1].get("source_seq") == source_seq)
                placeholder = False

                if self.cfg.enable_depth and packet.depth_mm is not None:
                    depth_mm = packet.depth_mm
                    depth_height, depth_width = depth_mm.shape[:2]
                    depth_host_epoch = packet.depth_host_epoch
                    depth_monotonic = packet.depth_monotonic
                    depth_device_ts_us = packet.depth_device_ts_us
                    depth_source_seq = packet.depth_source_seq
                    depth_value_scale = packet.depth_value_scale
                    depth_min_mm = packet.depth_min_mm
                    depth_max_mm = packet.depth_max_mm
                    depth_valid_ratio = packet.depth_valid_ratio
                    depth_duplicated = bool(self.depth_records and self.depth_records[-1].get("depth_source_seq") == depth_source_seq)
                    depth_placeholder = False
                else:
                    depth_mm = None
                    depth_width = 0
                    depth_height = 0
                    depth_host_epoch = 0.0
                    depth_monotonic = 0.0
                    depth_device_ts_us = None
                    depth_source_seq = 0
                    depth_value_scale = 1.0
                    depth_min_mm = 0
                    depth_max_mm = 0
                    depth_valid_ratio = 0.0
                    depth_duplicated = False
                    depth_placeholder = False

                self.writer.write(packet.bgr)
                if self.cfg.save_images:
                    image_name = f"camera_{self.info.index:02d}_frame_{self.recorded_frames:08d}.jpg"
                    cv2.imwrite(str(self.image_dir / image_name), packet.bgr)

                video_pts_sec = self.recorded_frames / self.cfg.record_fps
                timeline_frame_index = (self.timeline_frame_offset or 0) + self.recorded_frames
                planned_epoch = self.start_wall_epoch + timeline_frame_index / self.cfg.record_fps
                emit_epoch = time.time()
                record = {
                    "frame_index": self.recorded_frames,
                    "timeline_frame_index": timeline_frame_index,
                    "timeline_offset_frames": self.timeline_frame_offset or 0,
                    "video_pts_sec": round(video_pts_sec, 6),
                    "planned_host_epoch": planned_epoch,
                    "planned_host_utc": utc_iso_from_epoch(planned_epoch, "microseconds"),
                    "emit_host_epoch": emit_epoch,
                    "emit_host_utc": utc_iso_from_epoch(emit_epoch, "microseconds"),
                    "emit_lag_ms": round((emit_epoch - planned_epoch) * 1000, 3),
                    "source_host_epoch": source_host_epoch,
                    "source_host_utc": utc_iso_from_epoch(source_host_epoch, "microseconds") if source_host_epoch else "",
                    "source_monotonic_sec": source_monotonic,
                    "device_timestamp_us": device_ts_us,
                    "source_seq": source_seq,
                    "duplicated": duplicated,
                    "placeholder": placeholder,
                }
                with self.rgb_lock:
                    self.frame_records.append(record)
                if self.cfg.enable_depth and self.depth_queue is not None and depth_mm is not None:
                    depth_name = f"camera_{self.info.index:02d}_depth_{self.recorded_frames:08d}.png"
                    depth_path = self.depth_dir / depth_name
                    depth_record = {
                        "frame_index": self.recorded_frames,
                        "timeline_frame_index": timeline_frame_index,
                        "timeline_offset_frames": self.timeline_frame_offset or 0,
                        "depth_file": str(depth_path),
                        "video_pts_sec": round(video_pts_sec, 6),
                        "planned_host_epoch": planned_epoch,
                        "planned_host_utc": utc_iso_from_epoch(planned_epoch, "microseconds"),
                        "emit_host_epoch": emit_epoch,
                        "emit_host_utc": utc_iso_from_epoch(emit_epoch, "microseconds"),
                        "source_host_epoch": depth_host_epoch,
                        "source_host_utc": utc_iso_from_epoch(depth_host_epoch, "microseconds") if depth_host_epoch else "",
                        "source_monotonic_sec": depth_monotonic,
                        "device_timestamp_us": depth_device_ts_us,
                        "depth_source_seq": depth_source_seq,
                        "duplicated": depth_duplicated,
                        "placeholder": depth_placeholder,
                        "depth_width": depth_width,
                        "depth_height": depth_height,
                        "depth_value_scale": depth_value_scale,
                        "min_depth_mm": depth_min_mm,
                        "max_depth_mm": depth_max_mm,
                        "valid_pixel_ratio": round(depth_valid_ratio, 6),
                        "queue_size_after_get": "",
                        "write_start_epoch": "",
                        "write_end_epoch": "",
                        "write_latency_ms": "",
                        "write_ok": "",
                        "error": "",
                    }
                    try:
                        if self._depth_preview_writer is None and self.cfg.save_depth_preview_video:
                            preview = depth_to_preview_bgr(depth_mm, self.cfg.depth_preview_max_mm)
                            self._depth_preview_writer = self._create_video_writer(
                                str(self.depth_preview_video_path),
                                self.cfg.record_fps,
                                (preview.shape[1], preview.shape[0]),
                                self.cfg,
                            )
                        self.depth_queue.put({
                            "path": depth_path,
                            "depth": depth_mm,
                            "record": depth_record,
                        }, timeout=5)
                    except queue.Full:
                        with self.depth_lock:
                            self.depth_queue_drops += 1
                    if depth_placeholder:
                        with self.depth_lock:
                            self.depth_placeholder_frames += 1
                self.recorded_frames += 1
                if duplicated:
                    self.duplicated_frames += 1
                if placeholder:
                    self.placeholder_frames += 1
                now_for_metadata = time.monotonic()
                if self.recorded_frames == 1 or now_for_metadata - self.last_metadata_write_ts >= 5.0:
                    self.last_metadata_write_ts = now_for_metadata
                    try:
                        self._metadata_executor.submit(self.write_metadata, final=False)
                    except Exception:
                        pass

    def run(self) -> None:
        try:
            self.prepare_pipe()
            self.open_writer()
            self.ready_event.set()

            if self.cfg.preview:
                self._preview_thread = threading.Thread(target=self._preview_encode_loop, daemon=True)
                self._preview_thread.start()

            self._writer_thread = threading.Thread(target=self._writer_loop, daemon=True)
            self._writer_thread.start()

            end_monotonic = self.start_monotonic + self.cfg.duration_sec if self.cfg.duration_sec > 0 else None
            while not self.stop_event.is_set():
                now = time.monotonic()
                if end_monotonic is not None and now >= end_monotonic:
                    break

                frameset = self.pipe.waitForFrames(100)
                if frameset is None:
                    continue
                self._on_frameset(frameset)

        except Exception as exc:
            self.error = str(exc)
            self.ready_event.set()
        finally:
            self.stop_event.set()
            try:
                self.frame_queue.put(None, timeout=2)
            except Exception:
                pass
            if self._writer_thread is not None:
                self._writer_thread.join(timeout=10)
            self.stop_depth_writer()
            try:
                self.write_metadata(final=True)
            except Exception:
                pass
            self._metadata_executor.shutdown(wait=False)
            if self.writer is not None:
                self.writer.release()
                self.writer = None
            if self.pipe is not None:
                try:
                    self.pipe.stop()
                except Exception:
                    pass
            if self.cfg.preview:
                try:
                    cv2.destroyWindow(self.window_name)
                except Exception:
                    pass

    @property
    def window_name(self) -> str:
        return f"camera_{self.info.index:02d} {self.info.serial or self.info.uid}"

    def target_count(self, now: float, final: bool) -> int:
        if self.cfg.duration_sec > 0 and final:
            return int(round(self.cfg.duration_sec * self.cfg.record_fps))
        elapsed = max(0.0, now - self.start_monotonic)
        if final:
            return int(round(elapsed * self.cfg.record_fps))
        return int(elapsed * self.cfg.record_fps)

    def output_target_count(self, timeline_target: int) -> int:
        if self.timeline_frame_offset is None:
            self.timeline_frame_offset = max(0, timeline_target - 1)
        return max(0, timeline_target - self.timeline_frame_offset)

    def source_fps(self) -> float:
        with self.rgb_lock:
            times = list(self.source_frame_times)
        if len(times) < 2:
            return 0.0
        span = times[-1] - times[0]
        return (len(times) - 1) / span if span > 0 else 0.0

    def metrics(self) -> dict[str, Any]:
        with self.rgb_lock:
            recorded_frames = self.recorded_frames
            source_frames = self.source_frames
            duplicated_frames = self.duplicated_frames
            placeholder_frames = self.placeholder_frames
            source_frame_times = list(self.source_frame_times)
        if len(source_frame_times) >= 2:
            source_span = source_frame_times[-1] - source_frame_times[0]
            source_frame_fps = (len(source_frame_times) - 1) / source_span if source_span > 0 else 0.0
        else:
            source_frame_fps = 0.0
        with self.depth_lock:
            depth_source_frames = self.depth_source_frames
            depth_saved_frames = self.depth_saved_frames
            depth_placeholder_frames = self.depth_placeholder_frames
            depth_queue_drops = self.depth_queue_drops
            depth_write_errors = self.depth_write_errors
            depth_preview_frames = self.depth_preview_frames
            depth_preview_errors = self.depth_preview_errors
            depth_queue_size = self.depth_queue.qsize() if self.depth_queue is not None else 0

        now = time.monotonic()
        wall_elapsed = max(0.0, now - self.start_monotonic)
        video_elapsed = recorded_frames / self.cfg.record_fps if self.cfg.record_fps else 0.0
        return {
            "recorded_frames": recorded_frames,
            "source_frames": source_frames,
            "duplicated_frames": duplicated_frames,
            "placeholder_frames": placeholder_frames,
            "depth_enabled": self.cfg.enable_depth,
            "depth_requested": self.cfg.enable_depth or bool(self.depth_unavailable_reason),
            "depth_unavailable_reason": self.depth_unavailable_reason,
            "depth_source_frames": depth_source_frames,
            "depth_saved_frames": depth_saved_frames,
            "depth_placeholder_frames": depth_placeholder_frames,
            "depth_queue_size": depth_queue_size,
            "depth_queue_drops": depth_queue_drops,
            "depth_write_errors": depth_write_errors,
            "depth_preview_video_enabled": self.cfg.save_depth_preview_video,
            "depth_preview_frames": depth_preview_frames,
            "depth_preview_errors": depth_preview_errors,
            "duplicate_frame_ratio": round(duplicated_frames / recorded_frames, 4) if recorded_frames else 0.0,
            "source_frame_fps": round(source_frame_fps, 3),
            "record_fps": self.cfg.record_fps,
            "camera_fps": self.profile.fps,
            "wall_elapsed_sec": round(wall_elapsed, 3),
            "video_elapsed_sec": round(video_elapsed, 3),
            "time_drift_sec": round(wall_elapsed - video_elapsed, 3),
            "error": self.error,
        }

    def metadata(self, final: bool) -> dict[str, Any]:
        with self.rgb_lock:
            frame_records_snapshot = list(self.frame_records)
        with self.depth_lock:
            depth_records_snapshot = list(self.depth_records)
        return {
            "schema": "orbbec_multi_rgbd_camera_metadata_v1" if self.cfg.enable_depth else "orbbec_multi_rgb_camera_metadata_v1",
            "final": final,
            "updated_at_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "device": asdict(self.info),
            "profile": asdict(self.profile) | {"label": self.profile.label},
            "video_path": str(self.video_path),
            "metadata_path": str(self.metadata_path),
            "depth_enabled": self.cfg.enable_depth,
            "depth_requested": self.cfg.enable_depth or bool(self.depth_unavailable_reason),
            "depth_unavailable_reason": self.depth_unavailable_reason,
            "depth_profile": self.depth_profile,
            "depth_dir": str(self.depth_dir) if self.cfg.enable_depth else None,
            "depth_frames_csv": str(self.depth_csv_path) if self.cfg.enable_depth else None,
            "depth_preview_video_path": str(self.depth_preview_video_path) if self.cfg.enable_depth and self.cfg.save_depth_preview_video else None,
            "start_epoch_ms": int(round(self.start_wall_epoch * 1000)),
            "start_utc": utc_iso_from_epoch(self.start_wall_epoch),
            "recording": self.metrics(),
            "camera_param": self.camera_param,
            "frame_timestamps": frame_records_snapshot,
            "depth_frame_timestamps": depth_records_snapshot,
        }

    def write_metadata(self, final: bool) -> None:
        data = self.metadata(final=final)
        tmp_path = self.metadata_path.with_suffix(self.metadata_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(self.metadata_path)

    def draw_preview(self) -> None:
        import cv2
        import numpy as np

        with self._preview_lock:
            frame = self._preview_bgr.copy() if self._preview_bgr is not None else None
        if frame is None:
            frame = np.zeros((self.profile.height, self.profile.width, 3), dtype=np.uint8)
        if frame.shape[1] > 960:
            scale = 960 / frame.shape[1]
            frame = cv2.resize(frame, None, fx=scale, fy=scale)
        elapsed = max(0.0, time.monotonic() - self.start_monotonic)
        metrics = self.metrics()
        line1 = f"cam {self.info.index:02d} {elapsed:08.3f}s"
        line2 = (
            f"src {metrics['source_frame_fps']:.2f} fps  out {metrics['record_fps']} fps  "
            f"dup {metrics['duplicated_frames']}"
        )
        cv2.rectangle(frame, (0, 0), (frame.shape[1], 62), (0, 0, 0), -1)
        cv2.putText(frame, line1, (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2, cv2.LINE_AA)
        cv2.putText(frame, line2, (12, 51), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (180, 255, 180), 1, cv2.LINE_AA)
        cv2.imshow(self.window_name, frame)


def list_devices() -> None:
    configure_sdk_paths()
    import Context
    import Pipeline
    import ObTypes as ob

    ctx = Context.Context(None)
    device_list = ctx.queryDeviceList()
    count = device_list.deviceCount()
    print(f"Found {count} Orbbec device(s).")
    for index in range(count):
        info = device_info_from_list(device_list, index)
        print(f"\n[{index}] {info.name}")
        print(f"    serial: {info.serial}")
        print(f"    uid: {info.uid}")
        print(f"    vid: {info.vid} pid: {info.pid}")
        pipe = None
        try:
            device = device_list.getDevice(index)
            pipe = Pipeline.Pipeline(device, None)
            profiles = get_color_profiles(pipe, ob)
            print("    RGB profiles:")
            for profile in profiles:
                print(f"      - [{profile.profile_index}] {profile.label}")
            try:
                depth_profiles = pipe.getStreamProfileList(ob.OB_PY_SENSOR_DEPTH)
                print("    Depth profiles:")
                for depth_index in range(depth_profiles.count()):
                    try:
                        stream = depth_profiles.getProfile(depth_index).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)
                        print(
                            f"      - [{depth_index}] {stream.width()}x{stream.height()} "
                            f"@ {stream.fps()} FPS ({format_name(stream.format(), ob)})"
                        )
                    except Exception:
                        continue
            except Exception as exc:
                print(f"    Depth profiles unavailable: {sdk_exception_message(exc)}")
        except Exception as exc:
            print(f"    Failed to query profiles: {exc}")
        finally:
            if pipe is not None:
                try:
                    pipe.stop()
                except Exception:
                    pass


def write_session_json(
    path: Path,
    cfg: RecorderConfig,
    session_name: str,
    session_dir: Path,
    start_wall_epoch: float,
    recorders: list[MultiCameraRecorder],
    final: bool,
) -> None:
    data = {
        "schema": "orbbec_multi_rgbd_session_metadata_v1" if cfg.enable_depth else "orbbec_multi_rgb_session_metadata_v1",
        "final": final,
        "session_name": session_name,
        "session_dir": str(session_dir),
        "created_or_updated_at_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "start_epoch_ms": int(round(start_wall_epoch * 1000)),
        "start_utc": utc_iso_from_epoch(start_wall_epoch),
        "config": {
            "prefix": cfg.prefix,
            "width": cfg.width,
            "height": cfg.height,
            "camera_fps": cfg.camera_fps,
            "record_fps": cfg.record_fps,
            "duration_sec": cfg.duration_sec,
            "max_cameras": cfg.max_cameras,
            "format_name": cfg.format_name,
            "save_images": cfg.save_images,
            "enable_depth": cfg.enable_depth,
            "depth_width": cfg.depth_width,
            "depth_height": cfg.depth_height,
            "depth_queue_size": cfg.depth_queue_size,
            "save_depth_preview_video": cfg.save_depth_preview_video,
            "depth_preview_max_mm": cfg.depth_preview_max_mm,
        },
        "cameras": [
            {
                "device": asdict(rec.info),
                "profile": asdict(rec.profile) | {"label": rec.profile.label},
                "video_path": str(rec.video_path),
                "metadata_path": str(rec.metadata_path),
                "depth_enabled": rec.cfg.enable_depth,
                "depth_requested": rec.cfg.enable_depth or bool(rec.depth_unavailable_reason),
                "depth_unavailable_reason": rec.depth_unavailable_reason,
                "depth_profile": rec.depth_profile,
                "depth_dir": str(rec.depth_dir) if rec.cfg.enable_depth else None,
                "depth_frames_csv": str(rec.depth_csv_path) if rec.cfg.enable_depth else None,
                "depth_preview_video_path": str(rec.depth_preview_video_path) if rec.cfg.enable_depth and rec.cfg.save_depth_preview_video else None,
                "metrics": rec.metrics(),
            }
            for rec in recorders
        ],
    }
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def run_recording(cfg: RecorderConfig) -> Path:
    configure_sdk_paths()
    import Context
    import ObTypes as ob

    ctx = Context.Context(None)
    device_list = ctx.queryDeviceList()
    count = device_list.deviceCount()
    if count <= 0:
        raise RuntimeError("No Orbbec device found.")

    selected_count = count if cfg.max_cameras <= 0 else min(count, cfg.max_cameras)
    cfg.output_dir.mkdir(parents=True, exist_ok=True)

    now_wall = time.time()
    if cfg.start_at_ms is not None:
        start_wall_epoch = cfg.start_at_ms / 1000.0
        if start_wall_epoch - now_wall < 1.0:
            raise ValueError("--start-at-ms must be at least 1 second in the future.")
    else:
        start_wall_epoch = now_wall + max(0, cfg.delay_ms) / 1000.0
    start_monotonic = time.monotonic() + (start_wall_epoch - now_wall)
    session_name = f"{sanitize_path_part(cfg.prefix, 'multi_orbbec')}_{local_stamp_from_epoch(start_wall_epoch)}"
    session_dir = cfg.output_dir / session_name
    session_dir.mkdir(parents=True, exist_ok=False)

    recorders: list[MultiCameraRecorder] = []
    for index in range(selected_count):
        device = device_list.getDevice(index)
        info = device_info_from_list(device_list, index)
        probe_pipe = None
        recorder_cfg = cfg
        depth_reason = ""
        try:
            import Pipeline

            probe_pipe = Pipeline.Pipeline(device, None)
            profiles = get_color_profiles(probe_pipe, ob)
            profile = select_profile(profiles, cfg)
        finally:
            if probe_pipe is not None:
                try:
                    probe_pipe.stop()
                except Exception:
                    pass
                probe_pipe = None
        recorders.append(
            MultiCameraRecorder(
                device=device,
                info=info,
                profile=profile,
                cfg=recorder_cfg,
                session_dir=session_dir,
                session_name=session_name,
                start_wall_epoch=start_wall_epoch,
                start_monotonic=start_monotonic,
                depth_unavailable_reason=depth_reason,
            )
        )

    session_json = session_dir / "session.json"
    for rec in recorders:
        rec.start()
    for rec in recorders:
        if not rec.ready_event.wait(timeout=15):
            raise TimeoutError(f"Timed out preparing camera {rec.info.index}.")
        if rec.error:
            raise RuntimeError(f"Camera {rec.info.index} failed: {rec.error}")

    write_session_json(session_json, cfg, session_name, session_dir, start_wall_epoch, recorders, final=False)
    print(f"Session folder: {session_dir}")
    print(f"Scheduled start: {int(round(start_wall_epoch * 1000))} ms / {utc_iso_from_epoch(start_wall_epoch)}")
    for rec in recorders:
        print(f"Camera {rec.info.index}: {rec.info.serial or rec.info.uid} -> {rec.video_path.name} ({rec.profile.label})")

    try:
        while True:
            alive = any(rec.is_alive() for rec in recorders)
            if not alive:
                break
            if cfg.preview:
                for rec in recorders:
                    rec.draw_preview()
                import cv2

                key = cv2.waitKey(20)
                if key in (27, ord("q"), ord("Q")):
                    break
            else:
                time.sleep(0.1)

            if any(rec.error for rec in recorders):
                break
            write_session_json(session_json, cfg, session_name, session_dir, start_wall_epoch, recorders, final=False)
    except KeyboardInterrupt:
        print("Stopping...")
    finally:
        for rec in recorders:
            rec.stop_event.set()
        for rec in recorders:
            rec.join(timeout=5)
        write_session_json(session_json, cfg, session_name, session_dir, start_wall_epoch, recorders, final=True)

    print("Completed.")
    print(f"Session metadata: {session_json}")
    for rec in recorders:
        print(
            f"Camera {rec.info.index}: frames={rec.recorded_frames}, "
            f"source={rec.source_frames}, duplicated={rec.duplicated_frames}, "
            f"video={rec.video_path}"
        )
        if rec.error:
            print(f"  error: {rec.error}")
    return session_dir


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Multi-camera Orbbec RGB recorder.")
    parser.add_argument("--list", action="store_true", help="List connected Orbbec devices and RGB profiles.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--prefix", default="multi_orbbec")
    parser.add_argument("--width", type=int, default=0, help="0 means auto.")
    parser.add_argument("--height", type=int, default=0, help="0 means auto.")
    parser.add_argument("--camera-fps", type=int, default=30, help="0 means auto.")
    parser.add_argument("--record-fps", type=int, default=15)
    parser.add_argument("--duration-sec", type=float, default=10.0, help="0 means record until q/ESC/Ctrl+C.")
    parser.add_argument("--max-cameras", type=int, default=0, help="0 means all connected devices.")
    parser.add_argument("--format", default="AUTO", help="AUTO, MJPG, RGB888, BGR, YUYV, UYVY, I420.")
    parser.add_argument("--delay-ms", type=int, default=1500)
    parser.add_argument("--start-at-ms", type=int, default=None, help="Unix epoch milliseconds.")
    parser.add_argument("--no-preview", action="store_true")
    parser.add_argument("--save-images", action="store_true")
    parser.add_argument("--exposure", type=int, default=None, help="Fixed color exposure value (0=auto, unset=mid-range).")
    parser.add_argument("--gain", type=int, default=None, help="Fixed color gain value (unset=min).")
    parser.add_argument("--enable-depth", action="store_true", help="Save synchronized uint16 PNG depth frames next to RGB videos.")
    parser.add_argument("--depth-resolution", default="auto", help="Depth resolution: auto, 320x200, 640x400, or 1280x800.")
    parser.add_argument("--depth-queue-size", type=int, default=120, help="Depth frame write queue size.")
    parser.add_argument("--no-depth-preview-video", action="store_true", help="Do not save the human-viewable pseudo-color depth preview MP4.")
    parser.add_argument("--depth-preview-max-mm", type=int, default=5000, help="Max depth in millimeters used to colorize the preview video.")
    parser.add_argument("--no-auto-merge", action="store_true", help="Do not auto-create the aligned merged video after recording.")
    parser.add_argument("--merge-mode", choices=("vstack", "hstack"), default="vstack", help="Merged video layout; vstack puts camera_00 above camera_01.")
    parser.add_argument("--merge-tolerance-ms", type=float, default=1.0, help="Timestamp tolerance for frame pairing.")
    parser.add_argument("--merge-draw-timestamp", action="store_true", help="Draw timestamp text on merged frames.")
    parser.add_argument("--no-ffmpeg", action="store_true", help="Disable FFmpeg hardware encoding, use cv2.VideoWriter instead.")
    parser.add_argument("--ffmpeg-encoder", default=None, help="FFmpeg encoder: h264_nvenc, h264_qsv, libx264, or auto-detect.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.list:
        list_devices()
        return 0

    if args.record_fps <= 0:
        raise ValueError("--record-fps must be positive.")
    if args.duration_sec < 0:
        raise ValueError("--duration-sec must be >= 0.")
    if args.camera_fps > 0 and args.record_fps > args.camera_fps:
        raise ValueError("--record-fps cannot exceed --camera-fps.")
    if args.enable_depth and args.width >= 1920 and args.record_fps > 15:
        print("[WARN] RGBD 1920-wide recording above 15 FPS is unstable on this dual-camera setup; using --record-fps 15.", file=sys.stderr)
        args.record_fps = 15
    depth_width, depth_height = parse_resolution(args.depth_resolution)

    output_dir = args.output_dir
    if args.enable_depth and output_dir == DEFAULT_OUTPUT_DIR:
        output_dir = DEFAULT_RGBD_OUTPUT_DIR

    cfg = RecorderConfig(
        output_dir=output_dir,
        prefix=args.prefix,
        width=args.width,
        height=args.height,
        camera_fps=args.camera_fps,
        record_fps=args.record_fps,
        duration_sec=args.duration_sec,
        max_cameras=args.max_cameras,
        format_name=args.format,
        delay_ms=args.delay_ms,
        start_at_ms=args.start_at_ms,
        preview=not args.no_preview,
        save_images=args.save_images,
        exposure=args.exposure,
        gain=args.gain,
        enable_depth=args.enable_depth,
        depth_width=depth_width,
        depth_height=depth_height,
        depth_queue_size=args.depth_queue_size,
        save_depth_preview_video=not args.no_depth_preview_video,
        depth_preview_max_mm=args.depth_preview_max_mm,
        use_ffmpeg=not args.no_ffmpeg,
        ffmpeg_encoder=args.ffmpeg_encoder,
    )
    session_dir = run_recording(cfg)
    if not args.no_auto_merge:
        try:
            print("Merging aligned multi-camera video...")
            summary = merge_rec.merge_session(
                session_dir=session_dir,
                mode=args.merge_mode,
                timestamp_key="planned_host_epoch",
                tolerance_ms=args.merge_tolerance_ms,
                draw_timestamp=args.merge_draw_timestamp,
                dry_run=False,
            )
            print(f"Merged video: {summary['output_video']}")
            print(f"Alignment CSV: {summary['alignment_csv']}")
            if summary.get("merged_depth_preview_video"):
                print(f"Merged depth preview video: {summary['merged_depth_preview_video']}")
            print(
                f"Matched frames: {summary['matched_frames']}, "
                f"output_fps={float(summary['output_fps']):.6f}, "
                f"max_delta_ms={float(summary['max_delta_ms']):.6f}"
            )
        except Exception as exc:
            print(f"[WARN] Auto-merge skipped: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        raise SystemExit(1)
