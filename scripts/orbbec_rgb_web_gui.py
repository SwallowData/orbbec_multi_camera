from __future__ import annotations

import argparse
import gc
import json
import os
import queue
import re
import shutil
import sys
import threading
import time
import traceback
import webbrowser
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import orbbec_multi_rgb_recorder as multi_rec
import merge_multi_orbbec_session as merge_rec


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SDK_ROOT = (
    PROJECT_ROOT
    / "third_party"
    / "orbbec_sdk_python"
    / "OrbbecSDK_Python_v1.1.4_win_x64_release"
    / "python3.9"
)
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "outputs" / "rgb_recordings"
DEFAULT_RGBD_OUTPUT_DIR = PROJECT_ROOT / "outputs" / "rgbd_recordings"
INVALID_FILENAME_CHARS = '<>:"/\\|?*'
CAMERA_RELEASE_GRACE_SEC = 3.0
SCHEDULE_MIN_LEAD_SEC = 8.0
PREVIEW_MAX_WIDTH = 640
PREVIEW_JPEG_QUALITY = 70
PREVIEW_STREAM_FPS = 8.0


def sanitize_filename_prefix(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    cleaned = "".join("_" if char in INVALID_FILENAME_CHARS or ord(char) < 32 else char for char in raw)
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip(" ._")
    return cleaned[:80]


@dataclass(frozen=True)
class ColorProfile:
    index: int
    width: int
    height: int
    fps: int
    format_value: int
    format_name: str

    @property
    def resolution(self) -> str:
        return f"{self.width}x{self.height}"

    @property
    def label(self) -> str:
        return f"{self.width}x{self.height} @ {self.fps} FPS ({self.format_name})"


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


def load_color_profiles() -> list[ColorProfile]:
    configure_sdk_paths()
    import ObTypes as ob
    import Pipeline

    pipe = Pipeline.Pipeline(None, None)
    profile_list = pipe.getStreamProfileList(ob.OB_PY_SENSOR_COLOR)
    profiles: dict[tuple[int, int, int, int], ColorProfile] = {}
    for index in range(profile_list.count()):
        try:
            stream = profile_list.getProfile(index).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)
            key = (stream.width(), stream.height(), stream.fps(), enum_value(stream.format()))
            profiles.setdefault(
                key,
                ColorProfile(
                    index=index,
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

def load_camera_param(profile: ColorProfile) -> dict[str, Any]:
    import ObTypes as ob
    import Pipeline

    pipe = None
    try:
        pipe = Pipeline.Pipeline(None, None)
        config = Pipeline.Config()
        color_profiles = pipe.getStreamProfileList(ob.OB_PY_SENSOR_COLOR)
        color_profile = color_profiles.getProfile(profile.index).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)
        config.enableStream(color_profile)
        depth_enabled = False
        try:
            depth_profiles = pipe.getStreamProfileList(ob.OB_PY_SENSOR_DEPTH)
            depth_profile = depth_profiles.getProfile(0).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)
            config.enableStream(depth_profile)
            depth_enabled = True
        except Exception:
            pass
        pipe.start(config, None)
        camera_param = jsonable(pipe.getCameraParam())
        camera_param["depth_enabled_for_intrinsics"] = depth_enabled
        return camera_param
    finally:
        if pipe is not None:
            try:
                pipe.stop()
            except Exception:
                pass

def color_frame_to_bgr(frame: Any, ob: Any, width: int, height: int) -> Any:
    import cv2
    import numpy as np

    if frame.dataSize() == 0:
        return None

    data = frame.data()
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
        raise ValueError(f"Unsupported color format: {fmt}")

    if bgr is not None and (bgr.shape[1] != width or bgr.shape[0] != height):
        bgr = cv2.resize(bgr, (width, height))
    return bgr


def encode_preview_jpeg(bgr: Any, max_width: int = PREVIEW_MAX_WIDTH, quality: int = PREVIEW_JPEG_QUALITY) -> bytes | None:
    import cv2

    if bgr is None:
        return None
    frame = bgr
    height, width = frame.shape[:2]
    if width > max_width:
        scale = max_width / width
        frame = cv2.resize(frame, (max_width, max(1, int(round(height * scale)))), interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    return encoded.tobytes() if ok else None

def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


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


def frame_timestamp_us(frame: Any) -> int | None:
    for name in ("timeStampUs", "timeStamp"):
        method = getattr(frame, name, None)
        if callable(method):
            try:
                return int(method())
            except Exception:
                continue
    return None

class CameraWorker(threading.Thread):
    def __init__(self, profile: ColorProfile, events: queue.Queue) -> None:
        super().__init__(daemon=True)
        self.profile = profile
        self.events = events
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.latest_jpeg: bytes | None = None
        self.latest_cond = threading.Condition()
        self.ready_event = threading.Event()
        self.start_error: str | None = None
        self.writer = None
        self.recording_path: Path | None = None
        self.recording_fps = 0
        self.recorded_frames = 0
        self.recording_started_at = 0.0
        self.recording_started_wall_epoch = 0.0
        self.recording_started_wall_iso = ""
        self.last_write_ts = 0.0
        self.camera_param: dict[str, Any] | None = None
        self.metadata_path: Path | None = None
        self.frame_timestamps: list[dict[str, Any]] = []
        self.last_recorded_host_epoch = 0.0
        self.last_recorded_device_ts_us: int | None = None
        self.last_bgr_frame: Any = None
        self.last_source_host_epoch = 0.0
        self.last_source_monotonic_sec = 0.0
        self.last_source_device_ts_us: int | None = None
        self.duplicated_frame_count = 0
        self.recording_name_prefix = ""
        self.schedule_created_wall_epoch = 0.0
        self.schedule_created_wall_iso = ""
        self.scheduled_start_epoch_ms: int | None = None
        self.last_preview_encode_ts = 0.0
        self._preview_bgr: Any = None
        self._preview_lock = threading.Lock()
        self._preview_thread: threading.Thread | None = None

    def emit(self, event: str, payload: Any = None) -> None:
        try:
            self.events.put_nowait({"event": event, "payload": payload})
        except queue.Full:
            pass

    def _preview_encode_loop(self) -> None:
        while not self.stop_event.is_set():
            with self._preview_lock:
                bgr = self._preview_bgr
            if bgr is not None:
                jpeg = encode_preview_jpeg(bgr)
                if jpeg:
                    with self.latest_cond:
                        self.latest_jpeg = jpeg
                        self.latest_cond.notify_all()
            self.stop_event.wait(1 / PREVIEW_STREAM_FPS)

    def run(self) -> None:
        import cv2
        import ObTypes as ob
        import Pipeline

        pipe = None
        try:
            try:
                self.camera_param = load_camera_param(self.profile)
            except Exception as exc:
                self.camera_param = {"error": str(exc)}
            pipe = Pipeline.Pipeline(None, None)
            config = Pipeline.Config()
            profiles = pipe.getStreamProfileList(ob.OB_PY_SENSOR_COLOR)
            selected = profiles.getProfile(self.profile.index).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)
            config.enableStream(selected)
            pipe.start(config, None)

            device = pipe.getDevice()
            import Property
            try:
                if device.isPropertySupported(Property.OB_PY_PROP_COLOR_AUTO_EXPOSURE_BOOL, Property.OB_PY_PERMISSION_WRITE):
                    device.setBoolProperty(Property.OB_PY_PROP_COLOR_AUTO_EXPOSURE_BOOL, False)
                if device.isPropertySupported(Property.OB_PY_PROP_COLOR_EXPOSURE_INT, Property.OB_PY_PERMISSION_READ):
                    rng = device.getIntPropertyRange(Property.OB_PY_PROP_COLOR_EXPOSURE_INT)
                    mid = (rng["min"] + rng["max"]) // 2
                    if device.isPropertySupported(Property.OB_PY_PROP_COLOR_EXPOSURE_INT, Property.OB_PY_PERMISSION_WRITE):
                        device.setIntProperty(Property.OB_PY_PROP_COLOR_EXPOSURE_INT, mid)
                if device.isPropertySupported(Property.OB_PY_PROP_COLOR_GAIN_INT, Property.OB_PY_PERMISSION_READ):
                    rng = device.getIntPropertyRange(Property.OB_PY_PROP_COLOR_GAIN_INT)
                    if device.isPropertySupported(Property.OB_PY_PROP_COLOR_GAIN_INT, Property.OB_PY_PERMISSION_WRITE):
                        device.setIntProperty(Property.OB_PY_PROP_COLOR_GAIN_INT, rng["min"])
                if device.isPropertySupported(Property.OB_PY_PROP_COLOR_AUTO_WHITE_BALANCE_BOOL, Property.OB_PY_PERMISSION_WRITE):
                    device.setBoolProperty(Property.OB_PY_PROP_COLOR_AUTO_WHITE_BALANCE_BOOL, False)
            except Exception:
                pass

            self.ready_event.set()
            self.emit("camera_started", {"profile": asdict(self.profile), "camera_param": self.camera_param})

            self._preview_thread = threading.Thread(target=self._preview_encode_loop, daemon=True)
            self._preview_thread.start()

            while not self.stop_event.is_set():
                frameset = pipe.waitForFrames(100)
                if frameset is None:
                    continue
                frame = frameset.colorFrame()
                if frame is None:
                    continue
                bgr = color_frame_to_bgr(frame, ob, self.profile.width, self.profile.height)
                if bgr is None:
                    continue

                self.write_frame_if_needed(bgr, frame)

                with self._preview_lock:
                    self._preview_bgr = bgr
        except Exception as exc:
            self.start_error = str(exc)
            self.ready_event.set()
            self.emit("error", str(exc))
        finally:
            self.stop_recording()
            if pipe is not None:
                try:
                    pipe.stop()
                except Exception:
                    pass
            self.emit("camera_stopped")

    def recording_metrics_unlocked(self, now: float | None = None) -> dict[str, Any]:
        if now is None:
            now = time.monotonic()
        if not self.recording_started_at or self.recording_fps <= 0:
            return {
                "wall_elapsed_sec": 0.0,
                "video_elapsed_sec": 0.0,
                "time_drift_sec": 0.0,
                "actual_recording_fps": 0.0,
                "camera_fps": self.profile.fps,
                "video_fps": self.recording_fps,
                "target_recording_fps": self.recording_fps,
                "recorded_frames": self.recorded_frames,
                "source_frame_count": 0,
                "source_frame_fps": 0.0,
                "duplicate_frame_ratio": 0.0,
                "max_repeated_source_run": 0,
                "recording_started_host_epoch_ms": 0,
                "recording_started_host_utc_ms": "",
                "recording_pending": False,
                "scheduled_start_epoch_ms": self.scheduled_start_epoch_ms,
                "scheduled_start_utc_ms": "",
                "scheduled_countdown_ms": 0,
                "schedule_created_host_epoch_ms": 0,
                "schedule_created_utc_ms": "",
            }
        pending_sec = max(0.0, self.recording_started_at - now)
        wall_elapsed = max(0.0, now - self.recording_started_at)
        video_elapsed = self.recorded_frames / self.recording_fps if self.recording_fps else 0.0
        wall_average_fps = self.recorded_frames / wall_elapsed if wall_elapsed > 0 else 0.0
        write_span = 0.0
        effective_fps = wall_average_fps
        if len(self.frame_timestamps) >= 2:
            write_span = self.frame_timestamps[-1]["host_time_epoch"] - self.frame_timestamps[0]["host_time_epoch"]
            if write_span > 0:
                effective_fps = (len(self.frame_timestamps) - 1) / write_span
        source_times: list[float] = []
        max_repeated_source_run = 0
        current_source_key = None
        current_source_run = 0
        for item in self.frame_timestamps:
            source_time = item.get("source_host_time_epoch", item.get("host_time_epoch", 0.0))
            try:
                source_time_float = float(source_time)
            except (TypeError, ValueError):
                source_time_float = 0.0
            source_key = round(source_time_float, 6)
            if source_key == current_source_key:
                current_source_run += 1
            else:
                if current_source_run:
                    max_repeated_source_run = max(max_repeated_source_run, current_source_run)
                current_source_key = source_key
                current_source_run = 1
                source_times.append(source_time_float)
        if current_source_run:
            max_repeated_source_run = max(max_repeated_source_run, current_source_run)
        source_span = source_times[-1] - source_times[0] if len(source_times) >= 2 else 0.0
        source_frame_fps = 0.0
        if source_span > 0:
            source_frame_fps = (len(source_times) - 1) / source_span
        elif wall_elapsed > 0:
            source_frame_fps = len(source_times) / wall_elapsed
        duplicate_frame_ratio = self.duplicated_frame_count / self.recorded_frames if self.recorded_frames else 0.0
        return {
            "wall_elapsed_sec": round(wall_elapsed, 3),
            "video_elapsed_sec": round(video_elapsed, 3),
            "time_drift_sec": round(wall_elapsed - video_elapsed, 3),
            "actual_recording_fps": round(effective_fps, 3),
            "wall_average_fps": round(wall_average_fps, 3),
            "write_span_sec": round(write_span, 3),
            "camera_fps": self.profile.fps,
            "video_fps": self.recording_fps,
            "target_recording_fps": self.recording_fps,
            "recorded_frames": self.recorded_frames,
            "source_frame_count": len(source_times),
            "source_frame_fps": round(source_frame_fps, 3),
            "duplicate_frame_ratio": round(duplicate_frame_ratio, 4),
            "max_repeated_source_run": max_repeated_source_run,
            "recording_started_wall_epoch": self.recording_started_wall_epoch,
            "recording_started_wall_iso": self.recording_started_wall_iso,
            "recording_started_host_epoch_ms": int(round(self.recording_started_wall_epoch * 1000)),
            "recording_started_host_utc_ms": self.recording_started_wall_iso,
            "recording_pending": pending_sec > 0,
            "scheduled_start_epoch_ms": self.scheduled_start_epoch_ms,
            "scheduled_start_utc_ms": self.recording_started_wall_iso if self.scheduled_start_epoch_ms else "",
            "scheduled_countdown_ms": int(round(pending_sec * 1000)),
            "schedule_created_host_epoch_ms": int(round(self.schedule_created_wall_epoch * 1000)) if self.schedule_created_wall_epoch else 0,
            "schedule_created_utc_ms": self.schedule_created_wall_iso,
            "last_recorded_host_epoch": self.last_recorded_host_epoch,
            "last_recorded_device_ts_us": self.last_recorded_device_ts_us,
            "duplicated_frame_count": self.duplicated_frame_count,
            "recording_name_prefix": self.recording_name_prefix,
        }

    def build_metadata_unlocked(self, final: bool) -> dict[str, Any]:
        return {
            "schema": "orbbec_rgb_recording_metadata_v1",
            "final": final,
            "created_at_utc": self.recording_started_wall_iso,
            "updated_at_utc": utc_now_iso(),
            "video_path": str(self.recording_path) if self.recording_path else None,
            "metadata_path": str(self.metadata_path) if self.metadata_path else None,
            "profile": asdict(self.profile),
            "recording": self.recording_metrics_unlocked(),
            "camera_param": self.camera_param,
            "frame_timestamps": list(self.frame_timestamps),
        }

    def write_metadata_unlocked(self, final: bool) -> None:
        if self.metadata_path is None:
            return
        metadata = self.build_metadata_unlocked(final=final)
        tmp_path = self.metadata_path.with_suffix(self.metadata_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(self.metadata_path)
    def start_recording(
        self,
        output_dir: Path,
        sample_fps: int,
        filename_prefix: str = "",
        scheduled_start_epoch_ms: int | None = None,
    ) -> Path:
        import cv2

        if sample_fps <= 0:
            raise ValueError("Recording sample FPS must be positive.")
        if sample_fps > self.profile.fps:
            raise ValueError(f"Recording sample FPS ({sample_fps}) cannot exceed camera FPS ({self.profile.fps}).")

        now_wall_epoch = time.time()
        now_monotonic = time.monotonic()
        target_wall_epoch = now_wall_epoch
        target_monotonic = now_monotonic
        if scheduled_start_epoch_ms is not None:
            target_wall_epoch = scheduled_start_epoch_ms / 1000.0
            seconds_until_start = target_wall_epoch - now_wall_epoch
            if seconds_until_start < 1.0:
                raise ValueError("Scheduled start time must be at least 1 second in the future after camera preparation.")
            target_monotonic = now_monotonic + seconds_until_start

        output_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(target_wall_epoch).strftime("%Y%m%d_%H%M%S")
        safe_prefix = sanitize_filename_prefix(filename_prefix)
        base_name = f"orbbec_rgb_{self.profile.width}x{self.profile.height}_{sample_fps}fps_{stamp}"
        if safe_prefix:
            base_name = f"{safe_prefix}_{base_name}"
        path = output_dir / f"{base_name}.mp4"
        writer = None
        for fourcc_str in ("avc1", "H264", "mp4v"):
            w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*fourcc_str), sample_fps, (self.profile.width, self.profile.height))
            if w.isOpened():
                writer = w
                break
            w.release()
        if writer is None:
            raise RuntimeError(f"Failed to open video writer: {path}")
        if not writer.isOpened():
            raise RuntimeError(f"Failed to open video writer: {path}")

        with self.lock:
            if self.writer is not None:
                self.writer.release()
            self.writer = writer
            self.recording_path = path
            self.metadata_path = path.with_suffix(".json")
            self.recording_fps = sample_fps
            self.recorded_frames = 0
            self.recording_started_at = target_monotonic
            self.recording_started_wall_epoch = target_wall_epoch
            self.recording_started_wall_iso = datetime.fromtimestamp(self.recording_started_wall_epoch, tz=timezone.utc).isoformat(timespec="milliseconds")
            self.schedule_created_wall_epoch = now_wall_epoch
            self.schedule_created_wall_iso = datetime.fromtimestamp(now_wall_epoch, tz=timezone.utc).isoformat(timespec="milliseconds")
            self.scheduled_start_epoch_ms = scheduled_start_epoch_ms
            self.last_write_ts = 0.0
            self.frame_timestamps = []
            self.last_recorded_host_epoch = 0.0
            self.last_recorded_device_ts_us = None
            self.last_bgr_frame = None
            self.last_source_host_epoch = 0.0
            self.last_source_monotonic_sec = 0.0
            self.last_source_device_ts_us = None
            self.duplicated_frame_count = 0
            self.recording_name_prefix = safe_prefix
            self.write_metadata_unlocked(final=False)
        event = "recording_scheduled" if scheduled_start_epoch_ms is not None else "recording_started"
        self.emit(
            event,
            {
                "path": str(path),
                "metadata_path": str(path.with_suffix(".json")),
                "sample_fps": sample_fps,
                "scheduled_start_epoch_ms": scheduled_start_epoch_ms,
                "scheduled_start_utc_ms": self.recording_started_wall_iso,
            },
        )
        return path

    def stop_recording(self) -> None:
        with self.lock:
            if self.writer is not None:
                self.fill_video_to_wall_time_unlocked(time.monotonic(), final=True)
            writer = self.writer
            path = self.recording_path
            metadata_path = self.metadata_path
            frames = self.recorded_frames
            started = self.recording_started_at
            metrics = self.recording_metrics_unlocked()
            if writer is not None:
                self.write_metadata_unlocked(final=True)
            self.writer = None
            self.recording_path = None
            self.metadata_path = None
            self.recording_fps = 0
            self.recorded_frames = 0
            self.recording_started_at = 0.0
            self.recording_started_wall_epoch = 0.0
            self.recording_started_wall_iso = ""
            self.schedule_created_wall_epoch = 0.0
            self.schedule_created_wall_iso = ""
            self.scheduled_start_epoch_ms = None
            self.last_write_ts = 0.0

        if writer is not None:
            writer.release()
            duration = max(0.0, time.monotonic() - started) if started else 0.0
            self.emit(
                "recording_stopped",
                {
                    "path": str(path),
                    "metadata_path": str(metadata_path) if metadata_path else None,
                    "frames": frames,
                    "duration_sec": round(duration, 2),
                    "metrics": metrics,
                },
            )
        if self._preview_thread is not None:
            self._preview_thread.join(timeout=1)
            self._preview_thread = None

    def target_frame_count_unlocked(self, now: float, final: bool = False) -> int:
        if not self.recording_started_at or self.recording_fps <= 0:
            return self.recorded_frames
        elapsed = max(0.0, now - self.recording_started_at)
        if final:
            target = int(round(elapsed * self.recording_fps))
        else:
            target = int(elapsed * self.recording_fps)
        if elapsed > 0:
            target = max(1, target)
        return max(self.recorded_frames, target)

    def append_video_frame_unlocked(
        self,
        bgr: Any,
        source_host_epoch: float,
        source_monotonic_sec: float,
        device_ts_us: int | None,
        duplicated: bool,
    ) -> None:
        frame_index = self.recorded_frames
        video_pts_sec = frame_index / self.recording_fps
        nominal_host_epoch = self.recording_started_wall_epoch + video_pts_sec
        nominal_monotonic_sec = self.recording_started_at + video_pts_sec
        self.writer.write(bgr)
        self.recorded_frames += 1
        self.last_write_ts = time.monotonic()
        self.last_recorded_host_epoch = nominal_host_epoch
        self.last_recorded_device_ts_us = device_ts_us
        if duplicated:
            self.duplicated_frame_count += 1
        self.frame_timestamps.append(
            {
                "frame_index": frame_index,
                "video_pts_sec": round(video_pts_sec, 6),
                "host_time_epoch": nominal_host_epoch,
                "host_time_utc": datetime.fromtimestamp(nominal_host_epoch, tz=timezone.utc).isoformat(timespec="microseconds"),
                "host_monotonic_sec": nominal_monotonic_sec,
                "source_host_time_epoch": source_host_epoch,
                "source_host_time_utc": datetime.fromtimestamp(source_host_epoch, tz=timezone.utc).isoformat(timespec="microseconds"),
                "source_host_monotonic_sec": source_monotonic_sec,
                "device_timestamp_us": device_ts_us,
                "duplicated": duplicated,
            }
        )

    def fill_video_to_wall_time_unlocked(self, now: float, final: bool = False) -> None:
        if self.writer is None or self.recording_fps <= 0 or self.last_bgr_frame is None:
            return
        target_count = self.target_frame_count_unlocked(now, final=final)
        while self.recorded_frames < target_count:
            self.append_video_frame_unlocked(
                self.last_bgr_frame,
                self.last_source_host_epoch,
                self.last_source_monotonic_sec,
                self.last_source_device_ts_us,
                duplicated=True,
            )
    def write_frame_if_needed(self, bgr: Any, frame: Any) -> None:
        now = time.monotonic()
        host_epoch = time.time()
        device_ts_us = frame_timestamp_us(frame)
        with self.lock:
            if self.writer is None or self.recording_fps <= 0:
                return
            if now < self.recording_started_at:
                return
            self.last_bgr_frame = bgr.copy()
            self.last_source_host_epoch = host_epoch
            self.last_source_monotonic_sec = now
            self.last_source_device_ts_us = device_ts_us
            target_count = self.target_frame_count_unlocked(now, final=False)
            first_write_for_source = True
            while self.recorded_frames < target_count:
                self.append_video_frame_unlocked(
                    self.last_bgr_frame,
                    host_epoch,
                    now,
                    device_ts_us,
                    duplicated=not first_write_for_source,
                )
                first_write_for_source = False
            if self.recorded_frames == 1 or self.recorded_frames % max(1, self.recording_fps) == 0:
                self.write_metadata_unlocked(final=False)


class MultiPreviewWorker(threading.Thread):
    def __init__(self, device: Any, info: multi_rec.DeviceInfo, profile: ColorProfile, events: queue.Queue) -> None:
        super().__init__(daemon=True)
        self.device = device
        self.info = info
        self.profile = profile
        self.events = events
        self.stop_event = threading.Event()
        self.ready_event = threading.Event()
        self.start_error: str | None = None
        self.lock = threading.Lock()
        self.latest_jpeg: bytes | None = None
        self.latest_cond = threading.Condition()
        self.camera_param: dict[str, Any] | None = None
        self.source_frames = 0
        self.started_at = time.monotonic()
        self.last_preview_encode_ts = 0.0

    def emit(self, event: str, payload: Any = None) -> None:
        try:
            self.events.put_nowait({"event": event, "payload": payload})
        except queue.Full:
            pass

    def metrics(self) -> dict[str, Any]:
        elapsed = max(0.0, time.monotonic() - self.started_at)
        return {
            "recorded_frames": 0,
            "source_frames": self.source_frames,
            "source_frame_fps": round(self.source_frames / elapsed, 3) if elapsed > 0 else 0.0,
            "duplicated_frames": 0,
            "placeholder_frames": 0,
            "wall_elapsed_sec": round(elapsed, 3),
            "video_elapsed_sec": 0.0,
            "time_drift_sec": 0.0,
            "camera_fps": self.profile.fps,
            "record_fps": 0,
            "error": self.start_error,
        }

    def run(self) -> None:
        import cv2
        import ObTypes as ob
        import Pipeline

        pipe = None
        try:
            pipe = Pipeline.Pipeline(self.device, None)
            config = Pipeline.Config()
            profiles = pipe.getStreamProfileList(ob.OB_PY_SENSOR_COLOR)
            selected = profiles.getProfile(self.profile.index).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)
            config.enableStream(selected)
            pipe.start(config, None)
            try:
                self.camera_param = jsonable(pipe.getCameraParam())
            except Exception as exc:
                self.camera_param = {"error": str(exc)}
            self.started_at = time.monotonic()
            self.ready_event.set()
            self.emit("multi_preview_camera_started", {"camera_index": self.info.index, "profile": asdict(self.profile)})

            while not self.stop_event.is_set():
                frameset = pipe.waitForFrames(100)
                if frameset is None:
                    continue
                frame = frameset.colorFrame()
                if frame is None:
                    continue
                bgr = color_frame_to_bgr(frame, ob, self.profile.width, self.profile.height)
                if bgr is None:
                    continue
                self.source_frames += 1
                now = time.monotonic()
                if now - self.last_preview_encode_ts < 1 / PREVIEW_STREAM_FPS:
                    continue
                self.last_preview_encode_ts = now
                jpeg = encode_preview_jpeg(bgr)
                if jpeg:
                    with self.latest_cond:
                        self.latest_jpeg = jpeg
                        self.latest_cond.notify_all()
        except Exception as exc:
            self.start_error = str(exc)
            self.ready_event.set()
            self.emit("error", str(exc))
        finally:
            if pipe is not None:
                try:
                    pipe.stop()
                except Exception:
                    pass
            self.emit("multi_preview_camera_stopped", {"camera_index": self.info.index})


class AppState:
    def __init__(self) -> None:
        self.events: queue.Queue = queue.Queue(maxsize=100)
        self.profiles: list[ColorProfile] = []
        self.profile_load_error = ""
        self.worker: CameraWorker | None = None
        self.multi_preview_workers: list[MultiPreviewWorker] = []
        self.multi_recorders: list[multi_rec.MultiCameraRecorder] = []
        self.multi_session_dir: Path | None = None
        self.multi_session_json: Path | None = None
        self.multi_config: multi_rec.RecorderConfig | None = None
        self.multi_session_name = ""
        self.multi_start_wall_epoch = 0.0
        self.last_multi_cameras: list[dict[str, Any]] = []
        self.auto_merge_multi = True
        self.merge_thread: threading.Thread | None = None
        self.merge_status = "idle"
        self.merge_session_dir: Path | None = None
        self.merge_video_path: Path | None = None
        self.merge_csv_path: Path | None = None
        self.merge_error = ""
        self.merge_summary: dict[str, Any] = {}
        self.merge_started_wall_epoch = 0.0
        self.merge_finished_wall_epoch = 0.0
        self.last_camera_release_monotonic = 0.0
        self.last_event = "ready"
        self.last_payload: Any = None
        self.lock = threading.Lock()
        self.operation_lock = threading.Lock()
        self.reload_profiles()

    def reload_profiles(self) -> None:
        try:
            self.profiles = load_color_profiles()
            self.profile_load_error = ""
        except Exception as exc:
            self.profiles = []
            self.profile_load_error = str(exc)

    def emit(self, event: str, payload: Any = None) -> None:
        try:
            self.events.put_nowait({"event": event, "payload": payload})
        except queue.Full:
            pass

    def profile_by_index(self, index: int) -> ColorProfile:
        if not self.profiles:
            self.reload_profiles()
        for profile in self.profiles:
            if profile.index == index:
                return profile
        if self.profile_load_error:
            raise RuntimeError(f"Failed to load camera profiles: {self.profile_load_error}")
        raise ValueError(f"Unknown profile index: {index}")

    def wait_after_camera_release(self) -> None:
        remaining = CAMERA_RELEASE_GRACE_SEC - (time.monotonic() - self.last_camera_release_monotonic)
        if remaining > 0:
            time.sleep(remaining)

    def start_camera(self, profile_index: int) -> None:
        if self.worker and self.worker.is_alive() and self.worker.profile.index == profile_index:
            return
        self.stop_camera()
        self.wait_after_camera_release()
        with self.lock:
            worker = CameraWorker(self.profile_by_index(profile_index), self.events)
            self.worker = worker
            worker.start()
        if not worker.ready_event.wait(timeout=10):
            raise TimeoutError("Timed out waiting for camera to start.")
        if worker.start_error:
            raise RuntimeError(worker.start_error)

    def stop_camera(self) -> None:
        if self.multi_recorders and any(recorder.is_alive() for recorder in self.multi_recorders):
            self.stop_recording()
        worker = self.worker
        if worker:
            worker.stop_event.set()
            worker.stop_recording()
            worker.join(timeout=3)
        self.worker = None
        for preview_worker in self.multi_preview_workers:
            preview_worker.stop_event.set()
        for preview_worker in self.multi_preview_workers:
            preview_worker.join(timeout=3)
        self.multi_preview_workers = []
        gc.collect()
        self.last_camera_release_monotonic = time.monotonic()

    def start_multi_preview(self, profile_index: int) -> None:
        import Context

        base_profile = self.profile_by_index(profile_index)
        self.stop_camera()
        self.wait_after_camera_release()
        with self.lock:
            if self.multi_preview_workers and all(worker.is_alive() for worker in self.multi_preview_workers):
                if all(
                    worker.profile.width == base_profile.width
                    and worker.profile.height == base_profile.height
                    and worker.profile.fps == base_profile.fps
                    and worker.profile.format_name == base_profile.format_name
                    for worker in self.multi_preview_workers
                ):
                    return

            ctx = Context.Context(None)
            device_list = ctx.queryDeviceList()
            device_count = device_list.deviceCount()
            if device_count <= 0:
                raise RuntimeError("No Orbbec device found.")

            workers: list[MultiPreviewWorker] = []
            for index in range(device_count):
                device = device_list.getDevice(index)
                info = multi_rec.device_info_from_list(device_list, index)
                local_profile = ColorProfile(
                    index=base_profile.index,
                    width=base_profile.width,
                    height=base_profile.height,
                    fps=base_profile.fps,
                    format_value=base_profile.format_value,
                    format_name=base_profile.format_name,
                )
                workers.append(MultiPreviewWorker(device, info, local_profile, self.events))
            self.multi_preview_workers = workers
            for worker in workers:
                worker.start()

        for worker in self.multi_preview_workers:
            if not worker.ready_event.wait(timeout=15):
                raise TimeoutError(f"Timed out waiting for camera {worker.info.index} preview.")
            if worker.start_error:
                raise RuntimeError(worker.start_error)
        self.emit("multi_preview_started", {"camera_count": len(self.multi_preview_workers)})

    def stop_finished_multi_recording_unlocked(self) -> None:
        if self.multi_recorders and not any(rec.is_alive() for rec in self.multi_recorders):
            recorders = list(self.multi_recorders)
            self.write_multi_session_unlocked(final=True, recorders=recorders)
            self.last_multi_cameras = self.multi_camera_summaries(recorders)
            self.multi_recorders = []
            self.multi_config = None
            gc.collect()
            self.last_camera_release_monotonic = time.monotonic()

    def multi_camera_summaries(self, recorders: list[multi_rec.MultiCameraRecorder]) -> list[dict[str, Any]]:
        return [
            {
                "device": asdict(recorder.info),
                "profile": asdict(recorder.profile) | {"label": recorder.profile.label},
                "video_path": str(recorder.video_path),
                "metadata_path": str(recorder.metadata_path),
                "depth_enabled": recorder.cfg.enable_depth,
                "depth_requested": recorder.cfg.enable_depth or bool(recorder.depth_unavailable_reason),
                "depth_unavailable_reason": recorder.depth_unavailable_reason,
                "depth_dir": str(recorder.depth_dir) if recorder.cfg.enable_depth else None,
                "depth_frames_csv": str(recorder.depth_csv_path) if recorder.cfg.enable_depth else None,
                "depth_preview_video_path": str(recorder.depth_preview_video_path) if recorder.cfg.enable_depth and recorder.cfg.save_depth_preview_video else None,
                "depth_profile": recorder.depth_profile,
                "metrics": recorder.metrics(),
                "alive": recorder.is_alive(),
            }
            for recorder in recorders
        ]

    def write_multi_session_unlocked(self, final: bool, recorders: list[multi_rec.MultiCameraRecorder] | None = None) -> None:
        if not self.multi_session_json or not self.multi_config or not self.multi_session_dir:
            return
        target_recorders = recorders if recorders is not None else self.multi_recorders
        multi_rec.write_session_json(
            self.multi_session_json,
            self.multi_config,
            self.multi_session_name,
            self.multi_session_dir,
            self.multi_start_wall_epoch,
            target_recorders,
            final=final,
        )

    def clear_finished_merge_unlocked(self) -> None:
        if self.merge_status == "running":
            return
        self.merge_thread = None
        self.merge_status = "idle"
        self.merge_session_dir = None
        self.merge_video_path = None
        self.merge_csv_path = None
        self.merge_error = ""
        self.merge_summary = {}
        self.merge_started_wall_epoch = 0.0
        self.merge_finished_wall_epoch = 0.0

    def start_merge_job(self, session_dir: Path | None, reason: str = "") -> None:
        if not self.auto_merge_multi or session_dir is None:
            return
        session_dir = Path(session_dir)
        with self.lock:
            if self.merge_status == "running":
                return
            self.merge_status = "running"
            self.merge_session_dir = session_dir
            self.merge_video_path = None
            self.merge_csv_path = None
            self.merge_error = ""
            self.merge_summary = {}
            self.merge_started_wall_epoch = time.time()
            self.merge_finished_wall_epoch = 0.0

        self.emit("multi_merge_started", {"session_dir": str(session_dir), "reason": reason})

        def merge_worker() -> None:
            try:
                summary = merge_rec.merge_session(
                    session_dir=session_dir,
                    mode="vstack",
                    timestamp_key="planned_host_epoch",
                    tolerance_ms=1.0,
                    draw_timestamp=False,
                    dry_run=False,
                )
                output_video = Path(str(summary["output_video"]))
                alignment_csv = Path(str(summary["alignment_csv"]))
                with self.lock:
                    self.merge_status = "completed"
                    self.merge_video_path = output_video
                    self.merge_csv_path = alignment_csv
                    self.merge_summary = summary
                    self.merge_error = ""
                    self.merge_finished_wall_epoch = time.time()
                self.emit(
                    "multi_merge_completed",
                    {
                        "session_dir": str(session_dir),
                        "output_video": str(output_video),
                        "alignment_csv": str(alignment_csv),
                        "merged_depth_preview_video": summary.get("merged_depth_preview_video"),
                        "matched_frames": summary.get("matched_frames"),
                        "output_fps": summary.get("output_fps"),
                    },
                )
            except Exception as exc:
                with self.lock:
                    self.merge_status = "failed"
                    self.merge_error = str(exc)
                    self.merge_finished_wall_epoch = time.time()
                self.emit("multi_merge_failed", {"session_dir": str(session_dir), "error": str(exc)})

        thread = threading.Thread(target=merge_worker, name="orbbec-multi-merge", daemon=True)
        with self.lock:
            self.merge_thread = thread
        thread.start()

    def cleanup_failed_session_dir(self, session_dir: Path) -> None:
        try:
            if session_dir.exists():
                shutil.rmtree(session_dir)
        except Exception:
            pass

    def start_multi_recording(
        self,
        profile_index: int,
        sample_fps: int,
        output_dir: Path,
        filename_prefix: str = "",
        scheduled_start_epoch_ms: int | None = None,
        capture_depth: bool = False,
        depth_resolution: str = "auto",
    ) -> Path:
        import Context

        base_profile = self.profile_by_index(profile_index)
        if sample_fps <= 0:
            raise ValueError("Recording sample FPS must be positive.")
        if sample_fps > base_profile.fps:
            raise ValueError(f"Recording sample FPS ({sample_fps}) cannot exceed camera FPS ({base_profile.fps}).")
        requested_sample_fps = sample_fps
        rgbd_fps_adjusted = False
        if capture_depth and base_profile.width >= 1920 and sample_fps > 15:
            sample_fps = 15
            rgbd_fps_adjusted = True
        depth_width, depth_height = multi_rec.parse_resolution(depth_resolution if capture_depth else "auto")

        if self.multi_recorders and any(rec.is_alive() for rec in self.multi_recorders):
            raise RuntimeError("Multi-camera recording is already running.")

        if scheduled_start_epoch_ms is not None:
            initial_start_wall_epoch = scheduled_start_epoch_ms / 1000.0
            initial_lead_sec = initial_start_wall_epoch - time.time()
            if initial_lead_sec < SCHEDULE_MIN_LEAD_SEC:
                raise ValueError(f"Scheduled start time must be at least {int(SCHEDULE_MIN_LEAD_SEC)} seconds in the future.")

        self.stop_camera()
        self.wait_after_camera_release()

        now_wall = time.time()
        if scheduled_start_epoch_ms is not None:
            start_wall_epoch = scheduled_start_epoch_ms / 1000.0
            if start_wall_epoch - now_wall < 1.0:
                raise ValueError("Scheduled start time is too close after camera preparation; choose a later time.")
        else:
            start_wall_epoch = now_wall + 1.5
        start_monotonic = time.monotonic() + (start_wall_epoch - now_wall)

        if capture_depth and output_dir.resolve() == DEFAULT_OUTPUT_DIR.resolve():
            output_dir = DEFAULT_RGBD_OUTPUT_DIR

        safe_prefix = sanitize_filename_prefix(filename_prefix) or ("multi_rgbd" if capture_depth else "multi_orbbec")
        session_name = f"{safe_prefix}_{datetime.fromtimestamp(start_wall_epoch).strftime('%Y%m%d_%H%M%S_%f')[:19]}"
        session_dir = output_dir / session_name
        session_dir.mkdir(parents=True, exist_ok=False)

        cfg = multi_rec.RecorderConfig(
            output_dir=output_dir,
            prefix=safe_prefix,
            width=base_profile.width,
            height=base_profile.height,
            camera_fps=base_profile.fps,
            record_fps=sample_fps,
            duration_sec=0.0,
            max_cameras=0,
            format_name=base_profile.format_name,
            delay_ms=1500,
            start_at_ms=scheduled_start_epoch_ms,
            preview=False,
            save_images=False,
            exposure=None,
            gain=None,
            enable_depth=capture_depth,
            depth_width=depth_width,
            depth_height=depth_height,
            depth_queue_size=120,
            save_depth_preview_video=True,
            depth_preview_max_mm=5000,
        )

        last_error: Exception | None = None
        for attempt in range(2):
            if attempt > 0:
                self.wait_after_camera_release()
                if scheduled_start_epoch_ms is None:
                    now_wall = time.time()
                    start_wall_epoch = now_wall + 1.5
                    start_monotonic = time.monotonic() + (start_wall_epoch - now_wall)

            recorders: list[multi_rec.MultiCameraRecorder] = []
            try:
                ctx = Context.Context(None)
                device_list = ctx.queryDeviceList()
                device_count = device_list.deviceCount()
                if device_count <= 0:
                    raise RuntimeError("No Orbbec device found.")

                for index in range(device_count):
                    device = device_list.getDevice(index)
                    info = multi_rec.device_info_from_list(device_list, index)
                    recorder_cfg = cfg
                    depth_unavailable_reason = ""
                    selected_profile = multi_rec.ColorProfile(
                        profile_index=base_profile.index,
                        width=base_profile.width,
                        height=base_profile.height,
                        fps=base_profile.fps,
                        format_value=base_profile.format_value,
                        format_name=base_profile.format_name,
                    )
                    recorders.append(
                        multi_rec.MultiCameraRecorder(
                            device=device,
                            info=info,
                            profile=selected_profile,
                            cfg=recorder_cfg,
                            session_dir=session_dir,
                            session_name=session_name,
                            start_wall_epoch=start_wall_epoch,
                            start_monotonic=start_monotonic,
                            depth_unavailable_reason=depth_unavailable_reason,
                        )
                    )

                for recorder in recorders:
                    recorder.start()
                for recorder in recorders:
                    if not recorder.ready_event.wait(timeout=15):
                        raise TimeoutError(f"Timed out preparing camera {recorder.info.index}.")
                    if recorder.error:
                        raise RuntimeError(f"Camera {recorder.info.index} failed: {recorder.error}")

                with self.lock:
                    self.multi_recorders = recorders
                    self.multi_config = cfg
                    self.multi_session_dir = session_dir
                    self.multi_session_json = session_dir / "session.json"
                    self.multi_session_name = session_name
                    self.multi_start_wall_epoch = start_wall_epoch
                    self.last_multi_cameras = []
                    if self.merge_status != "running":
                        self.clear_finished_merge_unlocked()
                    self.write_multi_session_unlocked(final=False)
                self.emit(
                    "multi_recording_started" if scheduled_start_epoch_ms is None else "multi_recording_scheduled",
                    {
                        "session_dir": str(session_dir),
                        "session_json": str(session_dir / "session.json"),
                        "camera_count": len(recorders),
                        "scheduled_start_epoch_ms": scheduled_start_epoch_ms,
                        "start_attempt": attempt + 1,
                        "requested_sample_fps": requested_sample_fps,
                        "effective_sample_fps": sample_fps,
                        "rgbd_fps_adjusted": rgbd_fps_adjusted,
                        "depth_resolution": depth_resolution if capture_depth else "auto",
                    },
                )
                return session_dir
            except Exception as exc:
                last_error = exc
                for recorder in recorders:
                    recorder.stop_event.set()
                for recorder in recorders:
                    recorder.join(timeout=5)
                try:
                    if recorders:
                        multi_rec.write_session_json(
                            session_dir / "session.json",
                            cfg,
                            session_name,
                            session_dir,
                            start_wall_epoch,
                            recorders,
                            final=True,
                        )
                except Exception:
                    pass
                gc.collect()
                self.last_camera_release_monotonic = time.monotonic()
                if attempt == 0:
                    continue
                self.cleanup_failed_session_dir(session_dir)
                raise RuntimeError(f"Failed to start multi-camera recording after retry: {exc}") from exc

        raise RuntimeError(f"Failed to start multi-camera recording: {last_error}")

    def start_recording(
        self,
        profile_index: int,
        sample_fps: int,
        output_dir: Path,
        filename_prefix: str = "",
        scheduled_start_epoch_ms: int | None = None,
    ) -> Path:
        self.start_camera(profile_index)
        if self.worker is None:
            raise RuntimeError("Camera worker did not start.")
        return self.worker.start_recording(output_dir, sample_fps, filename_prefix, scheduled_start_epoch_ms)

    def stop_recording(self) -> None:
        if self.multi_recorders:
            session_dir = self.multi_session_dir
            session_json = self.multi_session_json
            recorders = list(self.multi_recorders)
            for recorder in recorders:
                recorder.stop_event.set()
            for recorder in recorders:
                recorder.join(timeout=5)
            with self.lock:
                self.write_multi_session_unlocked(final=True, recorders=recorders)
                self.last_multi_cameras = self.multi_camera_summaries(recorders)
                self.multi_recorders = []
                self.multi_config = None
                gc.collect()
                self.last_camera_release_monotonic = time.monotonic()
            self.emit(
                "multi_recording_stopped",
                {
                    "session_dir": str(session_dir) if session_dir else None,
                    "session_json": str(session_json) if session_json else None,
                    "camera_count": len(recorders),
                },
            )
            self.start_merge_job(session_dir, "stop_recording")
            return
        if self.worker:
            self.worker.stop_recording()

    def drain_events(self) -> list[dict[str, Any]]:
        events = []
        while True:
            try:
                event = self.events.get_nowait()
                self.last_event = event.get("event", "")
                self.last_payload = event.get("payload")
                events.append(event)
            except queue.Empty:
                break
        return events

    def snapshot(self) -> dict[str, Any]:
        self.drain_events()
        worker = self.worker
        with self.lock:
            self.stop_finished_multi_recording_unlocked()
            multi_preview_workers = list(self.multi_preview_workers)
            multi_recorders = list(self.multi_recorders)
            multi_session_dir = self.multi_session_dir
            multi_session_json = self.multi_session_json
            multi_start_wall_epoch = self.multi_start_wall_epoch
            last_multi_cameras = list(self.last_multi_cameras)
            merge_status = self.merge_status
            merge_session_dir = self.merge_session_dir
            merge_video_path = self.merge_video_path
            merge_csv_path = self.merge_csv_path
            merge_error = self.merge_error
            merge_summary = dict(self.merge_summary)
            merge_started_wall_epoch = self.merge_started_wall_epoch
            merge_finished_wall_epoch = self.merge_finished_wall_epoch
        running = bool(worker and worker.is_alive())
        multi_recording = bool(multi_recorders and any(rec.is_alive() for rec in multi_recorders))
        multi_preview = bool(multi_preview_workers and any(rec.is_alive() for rec in multi_preview_workers))
        recording = False
        recording_path = None
        metadata_path = None
        recorded_frames = 0
        recording_metrics = {}
        camera_param = None
        current_profile = None
        if worker:
            current_profile = asdict(worker.profile)
            with worker.lock:
                recording = worker.writer is not None
                recording_path = str(worker.recording_path) if worker.recording_path else None
                metadata_path = str(worker.metadata_path) if worker.metadata_path else None
                recorded_frames = worker.recorded_frames
                recording_metrics = worker.recording_metrics_unlocked()
                camera_param = worker.camera_param
        multi_cameras = []
        if multi_recorders and (multi_recording or worker is None):
            multi_cameras = self.multi_camera_summaries(multi_recorders)
            recorded_frames = sum(int(item["metrics"].get("recorded_frames") or 0) for item in multi_cameras)
            first_metrics = multi_cameras[0]["metrics"] if multi_cameras else {}
            pending_sec = max(0.0, multi_start_wall_epoch - time.time()) if multi_start_wall_epoch else 0.0
            recording_metrics = {
                "wall_elapsed_sec": first_metrics.get("wall_elapsed_sec", 0.0),
                "video_elapsed_sec": first_metrics.get("video_elapsed_sec", 0.0),
                "time_drift_sec": first_metrics.get("time_drift_sec", 0.0),
                "actual_recording_fps": first_metrics.get("record_fps", 0),
                "wall_average_fps": first_metrics.get("record_fps", 0),
                "camera_fps": first_metrics.get("camera_fps", 0),
                "video_fps": first_metrics.get("record_fps", 0),
                "target_recording_fps": first_metrics.get("record_fps", 0),
                "recorded_frames": recorded_frames,
                "source_frame_count": sum(int(item["metrics"].get("source_frames") or 0) for item in multi_cameras),
                "source_frame_fps": first_metrics.get("source_frame_fps", 0.0),
                "duplicate_frame_ratio": first_metrics.get("duplicate_frame_ratio", 0.0),
                "duplicated_frame_count": sum(int(item["metrics"].get("duplicated_frames") or 0) for item in multi_cameras),
                "depth_enabled": any(bool(item["metrics"].get("depth_enabled")) for item in multi_cameras),
                "depth_saved_frame_count": sum(int(item["metrics"].get("depth_saved_frames") or 0) for item in multi_cameras),
                "depth_source_frame_count": sum(int(item["metrics"].get("depth_source_frames") or 0) for item in multi_cameras),
                "depth_preview_frame_count": sum(int(item["metrics"].get("depth_preview_frames") or 0) for item in multi_cameras),
                "depth_queue_size": sum(int(item["metrics"].get("depth_queue_size") or 0) for item in multi_cameras),
                "depth_write_errors": sum(int(item["metrics"].get("depth_write_errors") or 0) for item in multi_cameras),
                "max_repeated_source_run": 0,
                "recording_started_host_epoch_ms": int(round(multi_start_wall_epoch * 1000)) if multi_start_wall_epoch else 0,
                "recording_started_host_utc_ms": datetime.fromtimestamp(multi_start_wall_epoch, tz=timezone.utc).isoformat(timespec="milliseconds") if multi_start_wall_epoch else "",
                "recording_pending": pending_sec > 0,
                "scheduled_countdown_ms": int(round(pending_sec * 1000)),
            }
            recording_path = str(multi_session_dir) if multi_session_dir else None
            metadata_path = str(multi_session_json) if multi_session_json else None
            recording = multi_recording
            running = True
        elif multi_preview:
            for preview_worker in multi_preview_workers:
                multi_cameras.append(
                    {
                        "device": asdict(preview_worker.info),
                        "profile": asdict(preview_worker.profile) | {"label": preview_worker.profile.label},
                        "video_path": None,
                        "metadata_path": None,
                        "metrics": preview_worker.metrics(),
                        "alive": preview_worker.is_alive(),
                    }
                )
            running = True
        elif last_multi_cameras:
            multi_cameras = last_multi_cameras
        return {
            "profiles": [asdict(profile) | {"label": profile.label, "resolution": profile.resolution} for profile in self.profiles],
            "default_output_dir": str(DEFAULT_OUTPUT_DIR),
            "default_rgbd_output_dir": str(DEFAULT_RGBD_OUTPUT_DIR),
            "profile_load_error": self.profile_load_error,
            "running": running,
            "recording": recording,
            "multi_recording": multi_recording,
            "multi_preview": multi_preview,
            "multi_session_dir": str(multi_session_dir) if multi_session_dir else None,
            "multi_session_json": str(multi_session_json) if multi_session_json else None,
            "multi_cameras": multi_cameras,
            "recording_path": recording_path,
            "metadata_path": metadata_path,
            "recorded_frames": recorded_frames,
            "recording_metrics": recording_metrics,
            "camera_param": camera_param,
            "current_profile": current_profile,
            "auto_merge_multi": self.auto_merge_multi,
            "merge_status": merge_status,
            "merge_session_dir": str(merge_session_dir) if merge_session_dir else None,
            "merged_video_path": str(merge_video_path) if merge_video_path else None,
            "merge_alignment_csv": str(merge_csv_path) if merge_csv_path else None,
            "merge_error": merge_error,
            "merge_summary": merge_summary,
            "merge_started_host_epoch_ms": int(round(merge_started_wall_epoch * 1000)) if merge_started_wall_epoch else 0,
            "merge_finished_host_epoch_ms": int(round(merge_finished_wall_epoch * 1000)) if merge_finished_wall_epoch else 0,
            "last_event": self.last_event,
            "last_payload": self.last_payload,
        }


HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Orbbec RGB Recorder</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f5f6f8;
      --panel: #ffffff;
      --text: #1f2933;
      --muted: #687382;
      --line: #d9dee7;
      --primary: #0f766e;
      --danger: #b42318;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: "Segoe UI", "Microsoft YaHei", Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
    }
    header {
      height: 56px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0 24px;
      border-bottom: 1px solid var(--line);
      background: var(--panel);
    }
    h1 { font-size: 18px; margin: 0; font-weight: 650; }
    main {
      display: grid;
      grid-template-columns: minmax(520px, 1fr) 360px;
      gap: 16px;
      padding: 16px;
      max-width: 1280px;
      margin: 0 auto;
    }
    .preview, .controls {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      overflow: hidden;
    }
    .preview-frame {
      min-height: 520px;
      display: flex;
      align-items: center;
      justify-content: center;
      position: relative;
      background: #101820;
    }
    #stream {
      max-width: 100%;
      max-height: 72vh;
      object-fit: contain;
      display: none;
    }
    #multi-streams {
      width: 100%;
      padding: 8px;
      display: none;
      grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
      gap: 8px;
    }
    .multi-tile {
      position: relative;
      min-height: 220px;
      background: #0b1118;
      border: 1px solid rgba(255,255,255,0.16);
      border-radius: 6px;
      overflow: hidden;
    }
    .multi-tile img {
      width: 100%;
      height: 100%;
      min-height: 220px;
      object-fit: contain;
      display: block;
    }
    .multi-label {
      position: absolute;
      left: 8px;
      top: 8px;
      padding: 3px 7px;
      border-radius: 4px;
      background: rgba(0,0,0,0.68);
      color: #fff;
      font-size: 12px;
    }
    .record-timer {
      position: absolute;
      top: 14px;
      right: 14px;
      display: none;
      align-items: center;
      gap: 8px;
      height: 34px;
      padding: 0 12px;
      border-radius: 6px;
      background: rgba(8, 13, 20, 0.78);
      color: #ffffff;
      font-variant-numeric: tabular-nums;
      font-size: 15px;
      letter-spacing: 0;
      border: 1px solid rgba(255,255,255,0.22);
    }
    .record-timer::before {
      content: "";
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #ef4444;
      box-shadow: 0 0 0 4px rgba(239,68,68,0.18);
    }
    .empty {
      color: #c9d1d9;
      font-size: 15px;
    }
    .controls { padding: 16px; }
    .field { margin-bottom: 14px; }
    label {
      display: block;
      font-size: 13px;
      color: var(--muted);
      margin-bottom: 6px;
    }
    select, input {
      width: 100%;
      height: 36px;
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 0 10px;
      background: #fff;
      color: var(--text);
      font-size: 14px;
    }
    .buttons {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 8px;
      margin-top: 10px;
    }
    button {
      height: 38px;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: #fff;
      color: var(--text);
      cursor: pointer;
      font-size: 14px;
    }
    button.primary {
      background: var(--primary);
      border-color: var(--primary);
      color: #fff;
    }
    button.danger {
      background: var(--danger);
      border-color: var(--danger);
      color: #fff;
    }
    button:disabled {
      opacity: .55;
      cursor: not-allowed;
    }
    .status {
      margin-top: 16px;
      padding: 12px;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: #fbfcfd;
      font-size: 13px;
      line-height: 1.55;
      white-space: pre-wrap;
      min-height: 220px;
    }
    .pill {
      display: inline-flex;
      align-items: center;
      min-width: 72px;
      justify-content: center;
      height: 26px;
      border-radius: 999px;
      border: 1px solid var(--line);
      color: var(--muted);
      font-size: 13px;
    }
    .pill.on { color: #065f46; border-color: #99d8c9; background: #ecfdf5; }
    .pill.rec { color: #991b1b; border-color: #fecaca; background: #fff1f2; }
    @media (max-width: 900px) {
      main { grid-template-columns: 1fr; }
      .preview-frame { min-height: 320px; }
    }
  </style>
</head>
<body>
  <header>
    <h1>Orbbec RGB Recorder</h1>
    <div>
      <span id="running-pill" class="pill">未启动</span>
      <span id="recording-pill" class="pill">未录制</span>
    </div>
  </header>
  <main>
    <section class="preview">
      <div class="preview-frame">
        <img id="stream" alt="RGB preview" />
        <div id="multi-streams"></div>
        <div id="record-timer" class="record-timer">00:00:00</div>
        <div id="empty" class="empty">启动预览后显示 RGB 画面</div>
      </div>
    </section>
    <aside class="controls">
      <div class="field">
        <label for="resolution">视频分辨率</label>
        <select id="resolution"></select>
      </div>
      <div class="field">
        <label for="camera-fps">相机帧率</label>
        <select id="camera-fps"></select>
      </div>
      <div class="field">
        <label for="format">流格式</label>
        <select id="format"></select>
      </div>
      <div class="field">
        <label for="sample-fps">录制采样率 / 视频 FPS</label>
        <select id="sample-fps"></select>
      </div>
      <div class="field">
        <label for="output-dir">输出目录</label>
        <input id="output-dir" />
      </div>
      <div class="field">
        <label for="filename-prefix">保存名称前缀</label>
        <input id="filename-prefix" placeholder="例如 camera1 / 左侧相机" />
      </div>
      <div class="field">
        <label><input id="multi-camera" type="checkbox" checked style="width:auto;height:auto;margin-right:8px;" />多路录制：保存全部已连接相机</label>
      </div>
      <div class="field">
        <label><input id="capture-depth" type="checkbox" style="width:auto;height:auto;margin-right:8px;" />采集深度数据（RGBD MVP，uint16 PNG）</label>
      </div>
      <div class="field">
        <label for="scheduled-start">定时开始时间</label>
        <input id="scheduled-start" type="datetime-local" step="0.001" />
      </div>
      <div class="buttons">
        <button id="reload-profiles-btn">刷新相机参数</button>
        <button id="preview-btn">开始预览</button>
        <button id="record-btn" class="primary">开始录制</button>
        <button id="schedule-record-btn">定时开始录制</button>
        <button id="stop-record-btn">停止录制</button>
        <button id="stop-camera-btn" class="danger">停止相机</button>
      </div>
      <div id="status" class="status">正在加载相机参数...</div>
    </aside>
  </main>
  <script>
    let profiles = [];
    let state = {};

    const el = (id) => document.getElementById(id);
    const resolutionEl = el("resolution");
    const cameraFpsEl = el("camera-fps");
    const formatEl = el("format");
    const sampleFpsEl = el("sample-fps");
    const outputDirEl = el("output-dir");
    const filenamePrefixEl = el("filename-prefix");
    const multiCameraEl = el("multi-camera");
    const captureDepthEl = el("capture-depth");
    const scheduledStartEl = el("scheduled-start");
    const statusEl = el("status");
    const streamEl = el("stream");
    const multiStreamsEl = el("multi-streams");
    const emptyEl = el("empty");
    const timerEl = el("record-timer");
    let busy = false;
    const actionButtonIds = [
      "reload-profiles-btn",
      "preview-btn",
      "record-btn",
      "schedule-record-btn",
      "stop-record-btn",
      "stop-camera-btn",
    ];

    function setBusy(next) {
      busy = next;
      actionButtonIds.forEach((id) => {
        const button = el(id);
        if (button) button.disabled = next;
      });
    }

    async function runAction(action) {
      if (busy) return;
      setBusy(true);
      try {
        await action();
      } catch (e) {
        setStatus("错误: " + e.message);
      } finally {
        setBusy(false);
      }
    }

    function uniq(values) {
      return [...new Set(values)];
    }

    function selectedResolutionProfiles() {
      return profiles.filter((p) => p.resolution === resolutionEl.value);
    }

    function selectedFpsProfiles() {
      return selectedResolutionProfiles().filter((p) => String(p.fps) === cameraFpsEl.value);
    }

    function selectedProfile() {
      const fpsProfiles = selectedFpsProfiles();
      return fpsProfiles.find((p) => p.format_name === formatEl.value) || fpsProfiles.find((p) => p.format_name === "MJPG") || fpsProfiles[0] || profiles[0];
    }

    function fillSelect(select, values, current) {
      select.innerHTML = "";
      values.forEach((value) => {
        const option = document.createElement("option");
        option.value = String(value);
        option.textContent = String(value);
        select.appendChild(option);
      });
      if (values.map(String).includes(String(current))) select.value = String(current);
    }

    function updateControlsFromProfiles() {
      if (!profiles.length) {
        fillSelect(resolutionEl, [], "");
        fillSelect(cameraFpsEl, [], "");
        fillSelect(formatEl, [], "");
        fillSelect(sampleFpsEl, [], "");
        return;
      }
      const currentRes = resolutionEl.value;
      const resolutions = uniq(profiles.map((p) => p.resolution));
      fillSelect(resolutionEl, resolutions, currentRes || resolutions[0]);

      const currentCameraFps = cameraFpsEl.value;
      const fpsValues = uniq(selectedResolutionProfiles().map((p) => p.fps)).sort((a, b) => b - a);
      fillSelect(cameraFpsEl, fpsValues, currentCameraFps || fpsValues[0]);

      const currentFormat = formatEl.value;
      const formats = uniq(selectedFpsProfiles().map((p) => p.format_name)).sort((a, b) => {
        if (a === "MJPG") return -1;
        if (b === "MJPG") return 1;
        return String(a).localeCompare(String(b));
      });
      fillSelect(formatEl, formats, currentFormat || formats[0]);

      const profile = selectedProfile();
      const sampleValues = [5, 10, 15, 20, 25, 30, 60].filter((fps) => fps <= profile.fps);
      if (!sampleValues.includes(profile.fps)) sampleValues.push(profile.fps);
      fillSelect(sampleFpsEl, uniq(sampleValues).sort((a, b) => a - b), sampleFpsEl.value || Math.min(30, profile.fps));
    }

    function formatTimerSeconds(seconds) {
      const total = Math.max(0, Math.floor(Number(seconds) || 0));
      const h = String(Math.floor(total / 3600)).padStart(2, "0");
      const m = String(Math.floor((total % 3600) / 60)).padStart(2, "0");
      const s = String(total % 60).padStart(2, "0");
      return `${h}:${m}:${s}`;
    }

    function syncMultiStreams(cameras, show) {
      multiStreamsEl.style.display = show ? "grid" : "none";
      if (!show) {
        multiStreamsEl.querySelectorAll("img").forEach((img) => img.removeAttribute("src"));
        multiStreamsEl.innerHTML = "";
        return;
      }
      const existing = new Set([...multiStreamsEl.querySelectorAll("[data-camera-index]")].map((node) => node.dataset.cameraIndex));
      cameras.forEach((cam, idx) => {
        const key = String(idx);
        if (existing.has(key)) return;
        const tile = document.createElement("div");
        tile.className = "multi-tile";
        tile.dataset.cameraIndex = key;
        const img = document.createElement("img");
        img.alt = `camera ${idx}`;
        img.src = `/stream_multi.mjpg?camera=${idx}&ts=${Date.now()}`;
        const label = document.createElement("div");
        label.className = "multi-label";
        const dev = cam.device || {};
        label.textContent = `相机 ${idx} ${dev.uid || dev.serial || ""}`;
        tile.appendChild(img);
        tile.appendChild(label);
        multiStreamsEl.appendChild(tile);
      });
      [...multiStreamsEl.querySelectorAll("[data-camera-index]")].forEach((node) => {
        if (Number(node.dataset.cameraIndex) >= cameras.length) node.remove();
      });
    }

    function formatDateTimeLocalMs(date) {
      const pad = (value, width = 2) => String(value).padStart(width, "0");
      return [
        date.getFullYear(),
        "-",
        pad(date.getMonth() + 1),
        "-",
        pad(date.getDate()),
        "T",
        pad(date.getHours()),
        ":",
        pad(date.getMinutes()),
        ":",
        pad(date.getSeconds()),
        ".",
        pad(date.getMilliseconds(), 3),
      ].join("");
    }

    function scheduledStartEpochMs() {
      if (!scheduledStartEl.value) return null;
      const target = new Date(scheduledStartEl.value);
      const ms = target.getTime();
      if (!Number.isFinite(ms)) throw new Error("定时开始时间格式无效");
      return ms;
    }

    function setDefaultScheduledStart() {
      if (!scheduledStartEl.value) {
        const now = new Date();
        const target = new Date(now.getTime());
        target.setSeconds(0, 0);
        target.setMinutes(target.getMinutes() + 1);
        if (target.getTime() - now.getTime() < 10000) target.setMinutes(target.getMinutes() + 1);
        scheduledStartEl.value = formatDateTimeLocalMs(target);
      }
    }

    function setStatus(extra) {
      const profile = selectedProfile();
      const metrics = state.recording_metrics || {};
      const multiCameras = state.multi_cameras || [];
      const rgb = state.camera_param && state.camera_param.rgbIntrinsic ? state.camera_param.rgbIntrinsic : null;
      const fmt = (value, digits = 3) => Number.isFinite(Number(value)) ? Number(value).toFixed(digits) : "0.000";
      const pending = Boolean(metrics.recording_pending);
      const lines = [
        `状态: ${state.running ? "相机运行中" : "相机未启动"}`,
        `录制: ${state.recording ? (pending ? "定时等待" : "进行中") : "未录制"}`,
        `当前参数: ${profile ? profile.label : "无"}`,
        state.profile_load_error ? `相机参数错误: ${state.profile_load_error}` : "",
        pending ? `定时倒计时(ms): ${metrics.scheduled_countdown_ms || 0}` : "",
        metrics.scheduled_start_epoch_ms ? `定时目标时间戳(ms): ${metrics.scheduled_start_epoch_ms}` : "",
        metrics.scheduled_start_utc_ms ? `定时目标时间(UTC): ${metrics.scheduled_start_utc_ms}` : "",
        `开始时间戳(ms): ${metrics.recording_started_host_epoch_ms || 0}`,
        `开始时间(UTC): ${metrics.recording_started_host_utc_ms || ""}`,
        `相机 FPS: ${metrics.camera_fps || (profile ? profile.fps : 0)}`,
        `目标录制 FPS: ${metrics.target_recording_fps || Number(sampleFpsEl.value) || 0}`,
        `视频文件 FPS: ${metrics.video_fps || metrics.target_recording_fps || Number(sampleFpsEl.value) || 0}`,
        `实际写入 FPS: ${fmt(metrics.actual_recording_fps || 0, 2)}`,
        `真实源帧 FPS: ${fmt(metrics.source_frame_fps || 0, 2)}`,
        `真实源帧数: ${metrics.source_frame_count || 0}`,
        `补帧数/比例: ${metrics.duplicated_frame_count || 0} / ${fmt((metrics.duplicate_frame_ratio || 0) * 100, 1)}%`,
        `最大连续重复源帧: ${metrics.max_repeated_source_run || 0}`,
        `端到端平均 FPS: ${fmt(metrics.wall_average_fps || 0, 2)}`,
        `墙钟录制时间: ${fmt(metrics.wall_elapsed_sec || 0, 3)} s`,
        `视频时间: ${fmt(metrics.video_elapsed_sec || 0, 3)} s`,
        `时间偏差(墙钟-视频): ${fmt(metrics.time_drift_sec || 0, 3)} s`,
        `已写帧数: ${state.recorded_frames || 0}`,
        metrics.depth_enabled ? `深度保存: ${metrics.depth_saved_frame_count || 0} / 源帧 ${metrics.depth_source_frame_count || 0} / 彩色视频帧 ${metrics.depth_preview_frame_count || 0} / 队列 ${metrics.depth_queue_size || 0}` : "",
      ];
      if (rgb && rgb.width) lines.push(`RGB内参: fx=${fmt(rgb.fx, 3)}, fy=${fmt(rgb.fy, 3)}, cx=${fmt(rgb.cx, 3)}, cy=${fmt(rgb.cy, 3)}, ${rgb.width}x${rgb.height}`);
      if (state.recording_path) lines.push(`输出文件: ${state.recording_path}`);
      if (state.metadata_path) lines.push(`元数据JSON: ${state.metadata_path}`);
      if (state.multi_recording || multiCameras.length) {
        lines.push(`多路相机: ${multiCameras.length} 路`);
        if (state.multi_session_dir) lines.push(`Session文件夹: ${state.multi_session_dir}`);
        if (state.multi_session_json) lines.push(`Session JSON: ${state.multi_session_json}`);
        multiCameras.forEach((cam, idx) => {
          const m = cam.metrics || {};
          const dev = cam.device || {};
          lines.push(`相机${idx}: ${dev.uid || dev.serial || ""} 帧=${m.recorded_frames || 0} 源帧=${m.source_frames || 0} 补帧=${m.duplicated_frames || 0}`);
          if (m.depth_enabled) lines.push(`  深度: 保存=${m.depth_saved_frames || 0} 源帧=${m.depth_source_frames || 0} 预览视频帧=${m.depth_preview_frames || 0} 队列=${m.depth_queue_size || 0} 错误=${m.depth_write_errors || 0}`);
          if (!m.depth_enabled && (m.depth_requested || cam.depth_requested) && (m.depth_unavailable_reason || cam.depth_unavailable_reason)) {
            lines.push(`  深度: 不可用，已仅录RGB (${m.depth_unavailable_reason || cam.depth_unavailable_reason})`);
          }
          if (cam.video_path) lines.push(`  视频: ${cam.video_path}`);
          if (cam.metadata_path) lines.push(`  源信息JSON: ${cam.metadata_path}`);
          if (cam.depth_dir) lines.push(`  深度PNG目录: ${cam.depth_dir}`);
          if (cam.depth_frames_csv) lines.push(`  深度CSV: ${cam.depth_frames_csv}`);
          if (cam.depth_preview_video_path) lines.push(`  深度彩色视频: ${cam.depth_preview_video_path}`);
        });
      }
      if (state.last_event) lines.push(`最近事件: ${state.last_event}`);
      if (state.merge_status && state.merge_status !== "idle") {
        const mergeNames = {running: "合并中", completed: "已完成", failed: "失败"};
        lines.push(`自动合并: ${mergeNames[state.merge_status] || state.merge_status}`);
        if (state.merge_session_dir) lines.push(`合并Session: ${state.merge_session_dir}`);
        if (state.merged_video_path) lines.push(`合并视频: ${state.merged_video_path}`);
        if (state.merge_summary && state.merge_summary.merged_depth_preview_video) lines.push(`合并深度彩色视频: ${state.merge_summary.merged_depth_preview_video}`);
        if (state.merge_alignment_csv) lines.push(`合并CSV: ${state.merge_alignment_csv}`);
        if (state.merge_summary && state.merge_summary.matched_frames) {
          lines.push(`合并帧数: ${state.merge_summary.matched_frames}, FPS: ${fmt(state.merge_summary.output_fps || 0, 2)}`);
        }
        if (state.merge_error) lines.push(`合并错误: ${state.merge_error}`);
      }
      if (extra) lines.push(extra || "");
      statusEl.textContent = lines.filter(Boolean).join("\n");
      el("running-pill").textContent = state.running ? "预览中" : "未启动";
      el("running-pill").className = state.running ? "pill on" : "pill";
      el("recording-pill").textContent = state.recording ? (pending ? "定时等待" : "录制中") : "未录制";
      el("recording-pill").className = state.recording ? "pill rec" : "pill";
      const showMulti = Boolean((state.multi_preview || state.multi_recording) && multiCameras.length > 1);
      syncMultiStreams(multiCameras, showMulti);
      streamEl.style.display = state.running && !showMulti ? "block" : "none";
      emptyEl.style.display = state.running ? "none" : "block";
      timerEl.textContent = formatTimerSeconds(metrics.wall_elapsed_sec || 0);
      timerEl.style.display = state.recording && !pending ? "flex" : "none";
    }

    async function api(path, payload) {
      const response = await fetch(path, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload || {}),
      });
      const data = await response.json();
      if (!response.ok || data.ok === false) throw new Error(data.error || response.statusText);
      return data;
    }

    async function refreshState() {
      const response = await fetch("/api/state");
      state = await response.json();
      profiles = state.profiles || [];
      if (!outputDirEl.value) outputDirEl.value = state.default_output_dir || "";
      updateControlsFromProfiles();
      setStatus();
    }

    async function reloadProfiles() {
      await api("/api/reload_profiles", {});
      await refreshState();
      return selectedProfile();
    }

    async function startPreview() {
      let profile = selectedProfile();
      if (!profile) profile = await reloadProfiles();
      if (!profile) throw new Error(state.profile_load_error || "没有可用相机参数");
      await api("/api/start_preview", {profile_index: profile.index, multi_camera: multiCameraEl.checked});
      if (!multiCameraEl.checked) streamEl.src = "/stream.mjpg?ts=" + Date.now();
      await refreshState();
    }

    async function startRecording(scheduledEpochMs = null) {
      let profile = selectedProfile();
      if (!profile) profile = await reloadProfiles();
      if (!profile) throw new Error(state.profile_load_error || "没有可用相机参数");
      await api("/api/start_recording", {
        profile_index: profile.index,
        sample_fps: Number(sampleFpsEl.value),
        output_dir: outputDirEl.value,
        filename_prefix: filenamePrefixEl.value,
        scheduled_start_epoch_ms: scheduledEpochMs,
        multi_camera: Boolean((captureDepthEl && captureDepthEl.checked) || multiCameraEl.checked),
        capture_depth: captureDepthEl ? captureDepthEl.checked : false,
      });
      if (multiCameraEl.checked) {
        streamEl.removeAttribute("src");
      } else {
        streamEl.src = "/stream.mjpg?ts=" + Date.now();
      }
      await refreshState();
    }

    async function scheduleRecording() {
      const targetMs = scheduledStartEpochMs();
      if (!targetMs) throw new Error("请先填写定时开始时间");
      if (targetMs - Date.now() < 8000) throw new Error("定时开始时间至少要晚于当前时间 8 秒，给相机预留初始化时间");
      await startRecording(targetMs);
    }

    async function stopRecording() {
      const wasMulti = Boolean(state.multi_recording || multiCameraEl.checked);
      await api("/api/stop_recording", {});
      if (wasMulti) streamEl.removeAttribute("src");
      await refreshState();
    }

    async function stopCamera() {
      await api("/api/stop_camera", {});
      streamEl.removeAttribute("src");
      await refreshState();
    }

    resolutionEl.addEventListener("change", updateControlsFromProfiles);
    cameraFpsEl.addEventListener("change", updateControlsFromProfiles);
    formatEl.addEventListener("change", updateControlsFromProfiles);
    if (captureDepthEl) captureDepthEl.addEventListener("change", () => {
      if (captureDepthEl.checked && state.default_rgbd_output_dir && (!outputDirEl.value || outputDirEl.value === state.default_output_dir)) {
        outputDirEl.value = state.default_rgbd_output_dir;
      }
      if (captureDepthEl.checked) multiCameraEl.checked = true;
      setStatus();
    });
    el("reload-profiles-btn").addEventListener("click", () => runAction(reloadProfiles));
    el("preview-btn").addEventListener("click", () => runAction(startPreview));
    el("record-btn").addEventListener("click", () => runAction(() => startRecording()));
    el("schedule-record-btn").addEventListener("click", () => runAction(scheduleRecording));
    el("stop-record-btn").addEventListener("click", () => runAction(stopRecording));
    el("stop-camera-btn").addEventListener("click", () => runAction(stopCamera));

    setDefaultScheduledStart();
    refreshState().catch((e) => setStatus("错误: " + e.message));
    setInterval(refreshState, 1000);
  </script>
</body>
</html>
"""

HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Orbbec RGB 录制控制台</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f4f6f8;
      --panel: #ffffff;
      --text: #1f2933;
      --muted: #667085;
      --line: #d6dbe3;
      --primary: #1769aa;
      --primary-dark: #0f4f82;
      --danger: #b42318;
      --ok: #087443;
      --warn: #b54708;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      background: var(--bg);
      color: var(--text);
      font-family: "Microsoft YaHei", "Segoe UI", Arial, sans-serif;
    }
    header {
      height: 56px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0 20px;
      border-bottom: 1px solid var(--line);
      background: var(--panel);
    }
    h1 { margin: 0; font-size: 18px; font-weight: 650; }
    .pills { display: flex; gap: 8px; align-items: center; }
    .pill {
      min-width: 76px;
      padding: 4px 10px;
      border-radius: 999px;
      background: #eef1f5;
      color: var(--muted);
      font-size: 12px;
      text-align: center;
    }
    .pill.on { background: #e7f5ee; color: var(--ok); }
    .pill.rec { background: #fff4e5; color: var(--warn); }
    main {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 380px;
      min-height: calc(100vh - 56px);
    }
    .preview {
      position: relative;
      min-width: 0;
      padding: 16px;
      display: flex;
      align-items: center;
      justify-content: center;
      background: #111827;
      overflow: hidden;
    }
    .preview img {
      max-width: 100%;
      max-height: calc(100vh - 88px);
      object-fit: contain;
      background: #000;
      border: 1px solid #2f3745;
    }
    .multi-streams {
      width: 100%;
      display: none;
      grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
      gap: 12px;
      align-content: center;
    }
    .multi-tile {
      position: relative;
      min-height: 220px;
      background: #000;
      border: 1px solid #2f3745;
      display: flex;
      align-items: center;
      justify-content: center;
    }
    .multi-tile img {
      width: 100%;
      height: 100%;
      max-height: 42vh;
      object-fit: contain;
      border: 0;
    }
    .multi-label, .timer {
      position: absolute;
      top: 10px;
      padding: 5px 8px;
      border-radius: 4px;
      background: rgba(17, 24, 39, 0.78);
      color: #fff;
      font-size: 13px;
    }
    .multi-label { left: 10px; }
    .timer {
      right: 10px;
      display: none;
      font-variant-numeric: tabular-nums;
      letter-spacing: 0;
    }
    .empty {
      color: #cbd5e1;
      text-align: center;
      line-height: 1.7;
      max-width: 560px;
    }
    aside {
      border-left: 1px solid var(--line);
      background: var(--panel);
      padding: 16px;
      overflow: auto;
    }
    .field { margin-bottom: 12px; }
    label {
      display: block;
      margin-bottom: 6px;
      font-size: 13px;
      color: var(--muted);
    }
    select, input {
      width: 100%;
      height: 36px;
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 0 10px;
      font: inherit;
      background: #fff;
      color: var(--text);
    }
    .check {
      display: flex;
      gap: 8px;
      align-items: center;
      color: var(--text);
      line-height: 1.4;
    }
    .check input { width: auto; height: auto; }
    .buttons {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 8px;
      margin: 14px 0;
    }
    button {
      min-height: 36px;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: #fff;
      color: var(--text);
      cursor: pointer;
      font: inherit;
    }
    button.primary {
      border-color: var(--primary);
      background: var(--primary);
      color: #fff;
    }
    button.danger {
      border-color: #f5c2c7;
      color: var(--danger);
    }
    button:disabled {
      cursor: not-allowed;
      opacity: 0.52;
    }
    .status {
      white-space: pre-wrap;
      word-break: break-all;
      min-height: 260px;
      padding: 12px;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: #f8fafc;
      color: #334155;
      font-family: Consolas, "Microsoft YaHei", monospace;
      font-size: 12px;
      line-height: 1.55;
    }
    @media (max-width: 980px) {
      main { grid-template-columns: 1fr; }
      aside { border-left: 0; border-top: 1px solid var(--line); }
      .preview { min-height: 48vh; }
    }
  </style>
</head>
<body>
  <header>
    <h1>Orbbec RGB 录制控制台</h1>
    <div class="pills">
      <span id="running-pill" class="pill">未启动</span>
      <span id="recording-pill" class="pill">未录制</span>
    </div>
  </header>
  <main>
    <section class="preview">
      <img id="stream" alt="RGB 预览" style="display:none" />
      <div id="multi-streams" class="multi-streams"></div>
      <div id="record-timer" class="timer">00:00:00</div>
      <div id="empty" class="empty">
        请选择参数后点击“开始预览”或“开始录制”。多路模式会自动显示所有已连接相机。
      </div>
    </section>
    <aside>
      <div class="field">
        <label for="resolution">视频分辨率</label>
        <select id="resolution"></select>
      </div>
      <div class="field">
        <label for="camera-fps">相机输出 FPS</label>
        <select id="camera-fps"></select>
      </div>
      <div class="field">
        <label for="format">RGB 流格式</label>
        <select id="format"></select>
      </div>
      <div class="field">
        <label for="sample-fps">保存视频 FPS</label>
        <select id="sample-fps"></select>
      </div>
      <div class="field">
        <label for="output-dir">输出目录</label>
        <input id="output-dir" />
      </div>
      <div class="field">
        <label for="filename-prefix">保存名称前缀</label>
        <input id="filename-prefix" placeholder="例如 test_001 / left_camera" />
      </div>
      <div class="field">
        <label class="check"><input id="multi-camera" type="checkbox" checked />多路录制：保存全部已连接相机</label>
      </div>
      <div class="field">
        <label class="check"><input id="capture-depth" type="checkbox" />采集深度数据（RGBD MVP，uint16 PNG）</label>
      </div>
      <div class="field">
        <label for="depth-resolution">深度分辨率</label>
        <select id="depth-resolution">
          <option value="320x200" selected>320x200（默认，最稳）</option>
          <option value="640x400">640x400（中等）</option>
          <option value="1280x800">1280x800（高负载）</option>
          <option value="auto">自动（按 FPS 选最轻量）</option>
        </select>
      </div>
      <div class="field">
        <label for="scheduled-start">定时开始时间</label>
        <input id="scheduled-start" type="datetime-local" step="0.001" />
      </div>
      <div class="buttons">
        <button id="reload-profiles-btn">刷新参数</button>
        <button id="preview-btn">开始预览</button>
        <button id="record-btn" class="primary">开始录制</button>
        <button id="schedule-record-btn">定时录制</button>
        <button id="stop-record-btn">停止录制</button>
        <button id="stop-camera-btn" class="danger">停止相机</button>
      </div>
      <div id="status" class="status">正在加载相机参数...</div>
    </aside>
  </main>
  <script>
    let profiles = [];
    let state = {};
    let busy = false;

    const el = (id) => document.getElementById(id);
    const resolutionEl = el("resolution");
    const cameraFpsEl = el("camera-fps");
    const formatEl = el("format");
    const sampleFpsEl = el("sample-fps");
    const outputDirEl = el("output-dir");
    const filenamePrefixEl = el("filename-prefix");
    const multiCameraEl = el("multi-camera");
    const captureDepthEl = el("capture-depth");
    const depthResolutionEl = el("depth-resolution");
    const scheduledStartEl = el("scheduled-start");
    const statusEl = el("status");
    const streamEl = el("stream");
    const multiStreamsEl = el("multi-streams");
    const emptyEl = el("empty");
    const timerEl = el("record-timer");
    const buttonIds = ["reload-profiles-btn", "preview-btn", "record-btn", "schedule-record-btn", "stop-record-btn", "stop-camera-btn"];

    function uniq(values) {
      return [...new Set(values)];
    }

    function selectedResolutionProfiles() {
      return profiles.filter((p) => p.resolution === resolutionEl.value);
    }

    function selectedFpsProfiles() {
      return selectedResolutionProfiles().filter((p) => String(p.fps) === cameraFpsEl.value);
    }

    function selectedProfile() {
      const fpsProfiles = selectedFpsProfiles();
      return fpsProfiles.find((p) => p.format_name === formatEl.value)
        || fpsProfiles.find((p) => p.format_name === "MJPG")
        || fpsProfiles[0]
        || profiles[0];
    }

    function fillSelect(select, values, current) {
      select.innerHTML = "";
      values.forEach((value) => {
        const option = document.createElement("option");
        option.value = String(value);
        option.textContent = String(value);
        select.appendChild(option);
      });
      if (values.map(String).includes(String(current))) select.value = String(current);
    }

    function updateControlsFromProfiles() {
      if (!profiles.length) {
        [resolutionEl, cameraFpsEl, formatEl, sampleFpsEl].forEach((select) => fillSelect(select, [], ""));
        applyButtonState();
        return;
      }
      const currentRes = resolutionEl.value;
      const resolutions = uniq(profiles.map((p) => p.resolution));
      fillSelect(resolutionEl, resolutions, currentRes || resolutions[0]);

      const currentCameraFps = cameraFpsEl.value;
      const fpsValues = uniq(selectedResolutionProfiles().map((p) => p.fps)).sort((a, b) => b - a);
      fillSelect(cameraFpsEl, fpsValues, currentCameraFps || fpsValues[0]);

      const currentFormat = formatEl.value;
      const formats = uniq(selectedFpsProfiles().map((p) => p.format_name)).sort((a, b) => {
        if (a === "MJPG") return -1;
        if (b === "MJPG") return 1;
        return String(a).localeCompare(String(b));
      });
      fillSelect(formatEl, formats, currentFormat || formats[0]);

      const profile = selectedProfile();
      const currentSample = sampleFpsEl.value;
      const sampleValues = [5, 10, 15, 20, 25, 30, 60].filter((fps) => fps <= profile.fps);
      if (!sampleValues.includes(profile.fps)) sampleValues.push(profile.fps);
      const preferred = currentSample || (sampleValues.includes(profile.fps) ? profile.fps : sampleValues[sampleValues.length - 1]);
      fillSelect(sampleFpsEl, uniq(sampleValues).sort((a, b) => a - b), preferred);
      applyButtonState();
    }

    function selectOptionIfAvailable(select, value) {
      if ([...select.options].some((option) => option.value === String(value))) {
        select.value = String(value);
        return true;
      }
      return false;
    }

    function applyRgbdDefaults() {
      if (!captureDepthEl || !captureDepthEl.checked || !profiles.length) return;
      selectOptionIfAvailable(resolutionEl, "1280x720");
      updateControlsFromProfiles();
      selectOptionIfAvailable(cameraFpsEl, "30");
      updateControlsFromProfiles();
      selectOptionIfAvailable(formatEl, "MJPG");
      updateControlsFromProfiles();
      selectOptionIfAvailable(sampleFpsEl, "30");
      if (depthResolutionEl) selectOptionIfAvailable(depthResolutionEl, "320x200");
      if (resolutionEl.value === "1920x1080") selectOptionIfAvailable(sampleFpsEl, "15");
      applyButtonState();
    }

    function applyButtonState() {
      const isRecording = Boolean(state.recording);
      const isRunning = Boolean(state.running);
      const hasProfile = profiles.length > 0 && selectedProfile();
      if (depthResolutionEl) depthResolutionEl.disabled = !captureDepthEl.checked || isRecording || busy;
      buttonIds.forEach((id) => { el(id).disabled = busy; });
      if (busy) return;
      el("reload-profiles-btn").disabled = isRecording || isRunning;
      el("preview-btn").disabled = !hasProfile || isRecording || isRunning;
      el("record-btn").disabled = !hasProfile || isRecording;
      el("schedule-record-btn").disabled = !hasProfile || isRecording;
      el("stop-record-btn").disabled = !isRecording;
      el("stop-camera-btn").disabled = !isRecording && !isRunning;
    }

    function setBusy(next) {
      busy = next;
      applyButtonState();
    }

    function formatTimerSeconds(seconds) {
      const total = Math.max(0, Math.floor(Number(seconds) || 0));
      const h = String(Math.floor(total / 3600)).padStart(2, "0");
      const m = String(Math.floor((total % 3600) / 60)).padStart(2, "0");
      const s = String(total % 60).padStart(2, "0");
      return `${h}:${m}:${s}`;
    }

    function syncMultiStreams(cameras, show) {
      multiStreamsEl.style.display = show ? "grid" : "none";
      if (!show) {
        multiStreamsEl.querySelectorAll("img").forEach((img) => img.removeAttribute("src"));
        multiStreamsEl.innerHTML = "";
        return;
      }
      const existing = new Set([...multiStreamsEl.querySelectorAll("[data-camera-index]")].map((node) => node.dataset.cameraIndex));
      cameras.forEach((cam, idx) => {
        const key = String(idx);
        if (existing.has(key)) return;
        const tile = document.createElement("div");
        tile.className = "multi-tile";
        tile.dataset.cameraIndex = key;
        const img = document.createElement("img");
        img.alt = `camera ${idx}`;
        img.src = `/stream_multi.mjpg?camera=${idx}&ts=${Date.now()}`;
        const label = document.createElement("div");
        label.className = "multi-label";
        const dev = cam.device || {};
        label.textContent = `相机 ${idx} ${dev.uid || dev.serial || ""}`;
        tile.appendChild(img);
        tile.appendChild(label);
        multiStreamsEl.appendChild(tile);
      });
      [...multiStreamsEl.querySelectorAll("[data-camera-index]")].forEach((node) => {
        if (Number(node.dataset.cameraIndex) >= cameras.length) node.remove();
      });
    }

    function formatDateTimeLocalMs(date) {
      const pad = (value, width = 2) => String(value).padStart(width, "0");
      return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}.${pad(date.getMilliseconds(), 3)}`;
    }

    function scheduledStartEpochMs() {
      if (!scheduledStartEl.value) return null;
      const ms = new Date(scheduledStartEl.value).getTime();
      if (!Number.isFinite(ms)) throw new Error("定时开始时间格式无效");
      return ms;
    }

    function setDefaultScheduledStart() {
      if (scheduledStartEl.value) return;
      const now = new Date();
      const target = new Date(now.getTime());
      target.setSeconds(0, 0);
      target.setMinutes(target.getMinutes() + 1);
      if (target.getTime() - now.getTime() < 10000) target.setMinutes(target.getMinutes() + 1);
      scheduledStartEl.value = formatDateTimeLocalMs(target);
    }

    function setStatus(extra = "") {
      const profile = selectedProfile();
      const metrics = state.recording_metrics || {};
      const multiCameras = state.multi_cameras || [];
      const rgb = state.camera_param && state.camera_param.rgbIntrinsic ? state.camera_param.rgbIntrinsic : null;
      const fmt = (value, digits = 3) => Number.isFinite(Number(value)) ? Number(value).toFixed(digits) : "0.000";
      const pending = Boolean(metrics.recording_pending);
      const lines = [
        `状态: ${state.running ? "相机运行中" : "相机未启动"}`,
        `录制: ${state.recording ? (pending ? "等待写帧" : "进行中") : "未录制"}`,
        `当前参数: ${profile ? profile.label : "无"}`,
        state.profile_load_error ? `相机参数错误: ${state.profile_load_error}` : "",
        pending ? `开始倒计时(ms): ${metrics.scheduled_countdown_ms || 0}` : "",
        metrics.recording_started_host_epoch_ms ? `开始时间戳(ms): ${metrics.recording_started_host_epoch_ms}` : "",
        metrics.recording_started_host_utc_ms ? `开始时间(UTC): ${metrics.recording_started_host_utc_ms}` : "",
        `相机 FPS: ${metrics.camera_fps || (profile ? profile.fps : 0)}`,
        `目标保存 FPS: ${metrics.target_recording_fps || Number(sampleFpsEl.value) || 0}`,
        `视频文件 FPS: ${metrics.video_fps || metrics.target_recording_fps || Number(sampleFpsEl.value) || 0}`,
        `实际写入 FPS: ${fmt(metrics.actual_recording_fps || 0, 2)}`,
        `真实源帧 FPS: ${fmt(metrics.source_frame_fps || 0, 2)}`,
        `真实源帧数: ${metrics.source_frame_count || 0}`,
        `补帧数/比例: ${metrics.duplicated_frame_count || 0} / ${fmt((metrics.duplicate_frame_ratio || 0) * 100, 1)}%`,
        `墙钟录制时间: ${fmt(metrics.wall_elapsed_sec || 0, 3)} s`,
        `视频时间: ${fmt(metrics.video_elapsed_sec || 0, 3)} s`,
        `时间偏差(墙钟-视频): ${fmt(metrics.time_drift_sec || 0, 3)} s`,
        `已写帧数: ${state.recorded_frames || 0}`,
        metrics.depth_enabled ? `深度保存: ${metrics.depth_saved_frame_count || 0} / 源帧 ${metrics.depth_source_frame_count || 0} / 彩色视频帧 ${metrics.depth_preview_frame_count || 0} / 队列 ${metrics.depth_queue_size || 0}` : "",
      ];
      if (rgb && rgb.width) lines.push(`RGB内参: fx=${fmt(rgb.fx, 3)}, fy=${fmt(rgb.fy, 3)}, cx=${fmt(rgb.cx, 3)}, cy=${fmt(rgb.cy, 3)}, ${rgb.width}x${rgb.height}`);
      if (state.recording_path) lines.push(`输出文件: ${state.recording_path}`);
      if (state.metadata_path) lines.push(`元数据JSON: ${state.metadata_path}`);
      if (state.multi_recording || multiCameras.length) {
        lines.push(`多路相机: ${multiCameras.length} 路`);
        if (state.multi_session_dir) lines.push(`Session文件夹: ${state.multi_session_dir}`);
        if (state.multi_session_json) lines.push(`Session JSON: ${state.multi_session_json}`);
        multiCameras.forEach((cam, idx) => {
          const m = cam.metrics || {};
          const dev = cam.device || {};
          lines.push(`相机${idx}: ${dev.uid || dev.serial || ""} 写入=${m.recorded_frames || 0} 源帧=${m.source_frames || 0} 补帧=${m.duplicated_frames || 0}`);
          if (m.depth_enabled) lines.push(`  深度: 保存=${m.depth_saved_frames || 0} 源帧=${m.depth_source_frames || 0} 预览视频帧=${m.depth_preview_frames || 0} 队列=${m.depth_queue_size || 0} 错误=${m.depth_write_errors || 0}`);
          if (!m.depth_enabled && (m.depth_requested || cam.depth_requested) && (m.depth_unavailable_reason || cam.depth_unavailable_reason)) {
            lines.push(`  深度: 不可用，已仅录RGB (${m.depth_unavailable_reason || cam.depth_unavailable_reason})`);
          }
          if (cam.video_path) lines.push(`  视频: ${cam.video_path}`);
          if (cam.metadata_path) lines.push(`  源信息JSON: ${cam.metadata_path}`);
          if (cam.depth_dir) lines.push(`  深度PNG目录: ${cam.depth_dir}`);
          if (cam.depth_frames_csv) lines.push(`  深度CSV: ${cam.depth_frames_csv}`);
          if (cam.depth_preview_video_path) lines.push(`  深度彩色视频: ${cam.depth_preview_video_path}`);
          if (m.error) lines.push(`  错误: ${m.error}`);
        });
      }
      if (state.last_event) lines.push(`最近事件: ${state.last_event}`);
      if (state.last_payload && state.last_payload.session_dir) lines.push(`最近Session: ${state.last_payload.session_dir}`);
      if (state.merge_status && state.merge_status !== "idle") {
        const mergeNames = {running: "合并中", completed: "已完成", failed: "失败"};
        lines.push(`自动合并: ${mergeNames[state.merge_status] || state.merge_status}`);
        if (state.merge_session_dir) lines.push(`合并Session: ${state.merge_session_dir}`);
        if (state.merged_video_path) lines.push(`合并视频: ${state.merged_video_path}`);
        if (state.merge_summary && state.merge_summary.merged_depth_preview_video) lines.push(`合并深度彩色视频: ${state.merge_summary.merged_depth_preview_video}`);
        if (state.merge_alignment_csv) lines.push(`合并CSV: ${state.merge_alignment_csv}`);
        if (state.merge_summary && state.merge_summary.matched_frames) {
          lines.push(`合并帧数: ${state.merge_summary.matched_frames}, FPS: ${fmt(state.merge_summary.output_fps || 0, 2)}`);
        }
        if (state.merge_error) lines.push(`合并错误: ${state.merge_error}`);
      }
      if (extra) lines.push(extra || "");
      statusEl.textContent = lines.filter(Boolean).join("\n");

      el("running-pill").textContent = state.running ? "预览中" : "未启动";
      el("running-pill").className = state.running ? "pill on" : "pill";
      el("recording-pill").textContent = state.recording ? (pending ? "等待写帧" : "录制中") : "未录制";
      el("recording-pill").className = state.recording ? "pill rec" : "pill";

      const showMulti = Boolean((state.multi_preview || state.multi_recording) && multiCameras.length > 1);
      syncMultiStreams(multiCameras, showMulti);
      streamEl.style.display = state.running && !showMulti ? "block" : "none";
      emptyEl.style.display = state.running ? "none" : "block";
      timerEl.textContent = formatTimerSeconds(metrics.wall_elapsed_sec || 0);
      timerEl.style.display = state.recording && !pending ? "block" : "none";
      applyButtonState();
    }

    async function api(path, payload) {
      const response = await fetch(path, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload || {}),
      });
      const text = await response.text();
      let data = {};
      try { data = text ? JSON.parse(text) : {}; } catch (_) { data = {error: text || response.statusText}; }
      if (!response.ok || data.ok === false) throw new Error(data.error || response.statusText);
      return data;
    }

    async function refreshState() {
      const response = await fetch("/api/state", {cache: "no-store"});
      if (!response.ok) throw new Error(`状态接口失败: ${response.status}`);
      state = await response.json();
      profiles = state.profiles || [];
      if (!outputDirEl.value) outputDirEl.value = state.default_output_dir || "";
      updateControlsFromProfiles();
      setStatus();
    }

    async function reloadProfiles() {
      await api("/api/reload_profiles", {});
      await refreshState();
    }

    function selectedPayload(scheduledEpochMs = null) {
      const profile = selectedProfile();
      if (!profile) throw new Error(state.profile_load_error || "没有可用相机参数");
      if (!outputDirEl.value.trim()) throw new Error("请填写输出目录");
      return {
        profile_index: profile.index,
        sample_fps: Number(sampleFpsEl.value),
        output_dir: outputDirEl.value.trim(),
        filename_prefix: filenamePrefixEl.value,
        scheduled_start_epoch_ms: scheduledEpochMs,
        multi_camera: Boolean((captureDepthEl && captureDepthEl.checked) || multiCameraEl.checked),
        capture_depth: captureDepthEl ? captureDepthEl.checked : false,
        depth_resolution: depthResolutionEl ? depthResolutionEl.value : "auto",
      };
    }

    async function startPreview() {
      const profile = selectedProfile();
      if (!profile) await reloadProfiles();
      syncMultiStreams([], false);
      streamEl.removeAttribute("src");
      await api("/api/start_preview", {profile_index: selectedProfile().index, multi_camera: multiCameraEl.checked});
      if (!multiCameraEl.checked) streamEl.src = `/stream.mjpg?ts=${Date.now()}`;
      await refreshState();
      setStatus("预览已启动。");
    }

    async function startRecording(scheduledEpochMs = null) {
      syncMultiStreams([], false);
      streamEl.removeAttribute("src");
      const result = await api("/api/start_recording", selectedPayload(scheduledEpochMs));
      if (!multiCameraEl.checked) streamEl.src = `/stream.mjpg?ts=${Date.now()}`;
      await refreshState();
      setStatus(`录制已启动: ${result.path || ""}`);
    }

    async function scheduleRecording() {
      const targetMs = scheduledStartEpochMs();
      if (!targetMs) throw new Error("请先填写定时开始时间");
      if (targetMs - Date.now() < 1000) throw new Error("定时开始时间至少要晚于当前时间 1 秒");
      await startRecording(targetMs);
    }

    async function stopRecording() {
      await api("/api/stop_recording", {});
      syncMultiStreams([], false);
      streamEl.removeAttribute("src");
      await refreshState();
      setStatus("录制已停止，文件已写入输出目录。");
    }

    async function stopCamera() {
      await api("/api/stop_camera", {});
      syncMultiStreams([], false);
      streamEl.removeAttribute("src");
      await refreshState();
      setStatus("相机已停止。");
    }

    async function runAction(action) {
      if (busy) return;
      setBusy(true);
      try {
        await action();
      } catch (e) {
        setStatus(`错误: ${e.message}`);
      } finally {
        setBusy(false);
      }
    }

    resolutionEl.addEventListener("change", updateControlsFromProfiles);
    cameraFpsEl.addEventListener("change", updateControlsFromProfiles);
    formatEl.addEventListener("change", updateControlsFromProfiles);
    multiCameraEl.addEventListener("change", () => setStatus());
    if (captureDepthEl) captureDepthEl.addEventListener("change", () => {
      if (captureDepthEl.checked && state.default_rgbd_output_dir && (!outputDirEl.value || outputDirEl.value === state.default_output_dir)) {
        outputDirEl.value = state.default_rgbd_output_dir;
      }
      if (captureDepthEl.checked) multiCameraEl.checked = true;
      applyRgbdDefaults();
      setStatus();
    });
    if (depthResolutionEl) depthResolutionEl.addEventListener("change", () => setStatus());
    el("reload-profiles-btn").addEventListener("click", () => runAction(reloadProfiles));
    el("preview-btn").addEventListener("click", () => runAction(startPreview));
    el("record-btn").addEventListener("click", () => runAction(() => startRecording()));
    el("schedule-record-btn").addEventListener("click", () => runAction(scheduleRecording));
    el("stop-record-btn").addEventListener("click", () => runAction(stopRecording));
    el("stop-camera-btn").addEventListener("click", () => runAction(stopCamera));

    setDefaultScheduledStart();
    refreshState().catch((e) => setStatus(`错误: ${e.message}`));
    setInterval(() => refreshState().catch((e) => setStatus(`错误: ${e.message}`)), 1000);
  </script>
</body>
</html>
"""


class RequestHandler(BaseHTTPRequestHandler):
    state: AppState

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            data = HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif path == "/api/state":
            self.send_json(self.state.snapshot())
        elif path == "/stream.mjpg":
            self.stream_mjpeg()
        elif path == "/stream_multi.mjpg":
            query = urlparse(self.path).query
            camera_index = 0
            for item in query.split("&"):
                if item.startswith("camera="):
                    try:
                        camera_index = int(item.split("=", 1)[1])
                    except ValueError:
                        camera_index = 0
            self.stream_multi_mjpeg(camera_index)
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        try:
            payload = self.read_json()
            path = urlparse(self.path).path
            locked_paths = {
                "/api/reload_profiles",
                "/api/start_preview",
                "/api/start_recording",
                "/api/stop_recording",
                "/api/stop_camera",
            }
            locked = False
            if path in locked_paths:
                locked = self.state.operation_lock.acquire(blocking=False)
                if not locked:
                    self.send_json(
                        {"ok": False, "error": "Camera operation is still running. Please wait for the current action to finish."},
                        status=HTTPStatus.CONFLICT,
                    )
                    return
            try:
                if path == "/api/reload_profiles":
                    self.state.reload_profiles()
                    self.send_json(
                        {
                            "ok": not bool(self.state.profile_load_error),
                            "profiles": [asdict(profile) | {"label": profile.label, "resolution": profile.resolution} for profile in self.state.profiles],
                            "profile_load_error": self.state.profile_load_error,
                            "error": self.state.profile_load_error,
                        },
                        status=HTTPStatus.BAD_REQUEST if self.state.profile_load_error else HTTPStatus.OK,
                    )
                elif path == "/api/start_preview":
                    if payload.get("multi_camera", False):
                        self.state.start_multi_preview(int(payload["profile_index"]))
                    else:
                        self.state.start_camera(int(payload["profile_index"]))
                    self.send_json({"ok": True})
                elif path == "/api/start_recording":
                    output_dir = Path(payload.get("output_dir") or DEFAULT_OUTPUT_DIR)
                    scheduled_value = payload.get("scheduled_start_epoch_ms")
                    scheduled_start_epoch_ms = None
                    if scheduled_value not in (None, ""):
                        scheduled_start_epoch_ms = int(scheduled_value)
                    capture_depth = bool(payload.get("capture_depth", False))
                    depth_resolution = str(payload.get("depth_resolution") or "auto")
                    use_multi_camera = bool(payload.get("multi_camera", False) or capture_depth)
                    if use_multi_camera:
                        path_out = self.state.start_multi_recording(
                            int(payload["profile_index"]),
                            int(payload["sample_fps"]),
                            output_dir,
                            str(payload.get("filename_prefix") or ""),
                            scheduled_start_epoch_ms,
                            capture_depth,
                            depth_resolution,
                        )
                    else:
                        path_out = self.state.start_recording(
                            int(payload["profile_index"]),
                            int(payload["sample_fps"]),
                            output_dir,
                            str(payload.get("filename_prefix") or ""),
                            scheduled_start_epoch_ms,
                        )
                    self.send_json({"ok": True, "path": str(path_out)})
                elif path == "/api/stop_recording":
                    self.state.stop_recording()
                    self.send_json({"ok": True})
                elif path == "/api/stop_camera":
                    self.state.stop_camera()
                    self.send_json({"ok": True})
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
            finally:
                if locked:
                    self.state.operation_lock.release()
        except Exception as exc:
            self.send_json(
                {
                    "ok": False,
                    "error": str(exc),
                    "traceback": traceback.format_exc(),
                },
                status=HTTPStatus.BAD_REQUEST,
            )

    def stream_mjpeg(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Cache-Control", "no-cache, private")
        self.send_header("Pragma", "no-cache")
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.end_headers()

        while True:
            multi_recorders = list(self.state.multi_recorders)
            multi_live = [rec for rec in multi_recorders if rec.is_alive()]
            if multi_live:
                first = multi_live[0]
                with first.lock:
                    bgr = first.latest_bgr.copy() if first.latest_bgr is not None else None
                if bgr is None:
                    time.sleep(0.05)
                    continue
                jpeg = encode_preview_jpeg(bgr)
                if not jpeg:
                    time.sleep(0.05)
                    continue
                try:
                    self.wfile.write(b"--frame\r\n")
                    self.wfile.write(b"Content-Type: image/jpeg\r\n")
                    self.wfile.write(f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii"))
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
                except (BrokenPipeError, ConnectionResetError, OSError):
                    break
                time.sleep(1 / PREVIEW_STREAM_FPS)
                continue

            worker = self.state.worker
            if worker is None or not worker.is_alive():
                break
            with worker.latest_cond:
                worker.latest_cond.wait(timeout=1)
                jpeg = worker.latest_jpeg
            if not jpeg:
                continue
            try:
                self.wfile.write(b"--frame\r\n")
                self.wfile.write(b"Content-Type: image/jpeg\r\n")
                self.wfile.write(f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii"))
                self.wfile.write(jpeg)
                self.wfile.write(b"\r\n")
            except (BrokenPipeError, ConnectionResetError, OSError):
                break

    def stream_multi_mjpeg(self, camera_index: int) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Cache-Control", "no-cache, private")
        self.send_header("Pragma", "no-cache")
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.end_headers()

        while True:
            recorders = [rec for rec in self.state.multi_recorders if rec.is_alive()]
            previews = [rec for rec in self.state.multi_preview_workers if rec.is_alive()]
            source_list = recorders or previews
            if camera_index < 0 or camera_index >= len(source_list):
                break
            source = source_list[camera_index]
            latest_cond = getattr(source, "latest_cond", None)
            jpeg = None
            if latest_cond is not None:
                with latest_cond:
                    latest_cond.wait(timeout=0.15)
                    jpeg = getattr(source, "latest_jpeg", None)
            if not jpeg:
                source_lock = getattr(source, "lock", None)
                if source_lock is None:
                    bgr = None
                else:
                    with source_lock:
                        latest_bgr = getattr(source, "latest_bgr", None)
                        bgr = latest_bgr.copy() if latest_bgr is not None else None
                if bgr is not None:
                    jpeg = encode_preview_jpeg(bgr)
            if not jpeg:
                time.sleep(0.05)
                continue
            try:
                self.wfile.write(b"--frame\r\n")
                self.wfile.write(b"Content-Type: image/jpeg\r\n")
                self.wfile.write(f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii"))
                self.wfile.write(jpeg)
                self.wfile.write(b"\r\n")
            except (BrokenPipeError, ConnectionResetError, OSError):
                break
            time.sleep(1 / PREVIEW_STREAM_FPS)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Browser GUI for recording RGB video from an Orbbec camera.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--list-profiles", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        if args.list_profiles:
            profiles = load_color_profiles()
            for profile in profiles:
                print(f"{profile.index}: {profile.label}")
            return 0

        state = AppState()
        RequestHandler.state = state
        ThreadingHTTPServer.allow_reuse_address = True
        server = ThreadingHTTPServer((args.host, args.port), RequestHandler)
        url = f"http://{args.host}:{args.port}/"
        print(f"Orbbec RGB Recorder GUI: {url}")
        if state.profile_load_error:
            print(f"Camera profile warning: {state.profile_load_error}", file=sys.stderr)
        print("Press Ctrl+C to stop the server.")
        if not args.no_browser:
            threading.Timer(0.5, lambda: webbrowser.open(url)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            state.stop_camera()
            server.server_close()
        return 0
    except Exception as exc:
        print(f"Failed to start GUI: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
