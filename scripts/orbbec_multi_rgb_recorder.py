from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass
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


def utc_iso_from_epoch(epoch_sec: float, timespec: str = "milliseconds") -> str:
    return datetime.fromtimestamp(epoch_sec, tz=timezone.utc).isoformat(timespec=timespec)


def local_stamp_from_epoch(epoch_sec: float) -> str:
    return datetime.fromtimestamp(epoch_sec).strftime("%Y%m%d_%H%M%S_%f")[:19]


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
        self.stop_event = threading.Event()
        self.ready_event = threading.Event()
        self.error: str | None = None
        self.lock = threading.Lock()

        serial_part = sanitize_path_part(info.serial or info.uid or f"device_{info.index}", f"device_{info.index}")
        camera_part = f"camera_{info.index:02d}_{serial_part}"
        base = f"{camera_part}_rgb_{profile.width}x{profile.height}_{cfg.record_fps}fps"
        self.video_path = session_dir / f"{base}.mp4"
        self.metadata_path = session_dir / f"{base}.json"
        self.image_dir = session_dir / f"{camera_part}_frames"

        self.pipe = None
        self.writer = None
        self.camera_param: dict[str, Any] | None = None
        self.latest_bgr: Any = None
        self.latest_source_host_epoch = 0.0
        self.latest_source_monotonic = 0.0
        self.latest_device_ts_us: int | None = None
        self.latest_source_seq = 0
        self.latest_jpeg: bytes | None = None
        self.latest_cond = threading.Condition()
        self.last_preview_encode_ts = 0.0
        self.last_metadata_write_ts = 0.0

        self._preview_thread: threading.Thread | None = None
        self._preview_bgr: Any = None
        self._preview_lock = threading.Lock()

        self.recorded_frames = 0
        self.source_frames = 0
        self.duplicated_frames = 0
        self.placeholder_frames = 0
        self.frame_records: list[dict[str, Any]] = []
        self.source_frame_times: list[float] = []

    @staticmethod
    def _create_video_writer(path: str, fps: int, size: tuple[int, int]) -> Any:
        import cv2

        for fourcc_str in ("avc1", "H264", "mp4v"):
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*fourcc_str), fps, size)
            if writer.isOpened():
                return writer
            writer.release()
        raise RuntimeError(f"Failed to open video writer with any codec: {path}")

    def open_writer(self) -> None:
        import cv2

        if self.cfg.save_images:
            self.image_dir.mkdir(parents=True, exist_ok=True)
        self.writer = self._create_video_writer(
            str(self.video_path),
            self.cfg.record_fps,
            (self.profile.width, self.profile.height),
        )

    def _fix_exposure(self) -> None:
        import Property

        device = self.pipe.getDevice() if self.pipe else self.device

        def _try(prop_id: int, getter, setter, value) -> None:
            try:
                if device.isPropertySupported(prop_id, Property.OB_PY_PERMISSION_WRITE):
                    setter(prop_id, value)
            except Exception:
                pass

        _try(
            Property.OB_PY_PROP_COLOR_AUTO_EXPOSURE_BOOL,
            device.getBoolProperty,
            device.setBoolProperty,
            False,
        )

        exposure_val = self.cfg.exposure
        if exposure_val is None:
            try:
                if device.isPropertySupported(Property.OB_PY_PROP_COLOR_EXPOSURE_INT, Property.OB_PY_PERMISSION_READ):
                    rng = device.getIntPropertyRange(Property.OB_PY_PROP_COLOR_EXPOSURE_INT)
                    exposure_val = (rng["min"] + rng["max"]) // 2
            except Exception:
                pass
        if exposure_val is not None and exposure_val > 0:
            _try(
                Property.OB_PY_PROP_COLOR_EXPOSURE_INT,
                device.getIntProperty,
                device.setIntProperty,
                exposure_val,
            )

        gain_val = self.cfg.gain
        if gain_val is None:
            try:
                if device.isPropertySupported(Property.OB_PY_PROP_COLOR_GAIN_INT, Property.OB_PY_PERMISSION_READ):
                    rng = device.getIntPropertyRange(Property.OB_PY_PROP_COLOR_GAIN_INT)
                    gain_val = rng["min"]
            except Exception:
                pass
        if gain_val is not None and gain_val >= 0:
            _try(
                Property.OB_PY_PROP_COLOR_GAIN_INT,
                device.getIntProperty,
                device.setIntProperty,
                gain_val,
            )

        _try(
            Property.OB_PY_PROP_COLOR_AUTO_WHITE_BALANCE_BOOL,
            device.getBoolProperty,
            device.setBoolProperty,
            False,
        )

    def prepare_pipe(self) -> None:
        import ObTypes as ob
        import Pipeline

        self.pipe = Pipeline.Pipeline(self.device, None)
        config = Pipeline.Config()
        profiles = self.pipe.getStreamProfileList(ob.OB_PY_SENSOR_COLOR)
        selected = profiles.getProfile(self.profile.profile_index).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)
        config.enableStream(selected)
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

    def run(self) -> None:
        import cv2
        import numpy as np
        import ObTypes as ob

        try:
            self.open_writer()
            self.prepare_pipe()
            self.ready_event.set()
            end_monotonic = self.start_monotonic + self.cfg.duration_sec if self.cfg.duration_sec > 0 else None

            if self.cfg.preview:
                self._preview_thread = threading.Thread(target=self._preview_encode_loop, daemon=True)
                self._preview_thread.start()

            while not self.stop_event.is_set():
                now = time.monotonic()
                if end_monotonic is not None and now >= end_monotonic:
                    break

                frameset = self.pipe.waitForFrames(100)
                if frameset is not None:
                    frame = frameset.colorFrame()
                    if frame is not None:
                        bgr = color_frame_to_bgr(frame, ob, self.profile.width, self.profile.height)
                        if bgr is not None:
                            with self.lock:
                                self.latest_bgr = bgr.copy()
                                self.latest_source_host_epoch = time.time()
                                self.latest_source_monotonic = time.monotonic()
                                self.latest_device_ts_us = frame_timestamp_us(frame)
                                self.latest_source_seq += 1
                                self.source_frames += 1
                                self.source_frame_times.append(self.latest_source_host_epoch)
                            with self._preview_lock:
                                self._preview_bgr = bgr

                self.write_due_frames(final=False)

            self.write_due_frames(final=True)
        except Exception as exc:
            self.error = str(exc)
            self.ready_event.set()
        finally:
            try:
                self.write_metadata(final=True)
            except Exception:
                pass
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

    def write_due_frames(self, final: bool) -> None:
        import cv2
        import numpy as np

        if self.writer is None:
            return
        now = time.monotonic()
        if now < self.start_monotonic:
            return
        target = self.target_count(now, final=final)
        while self.recorded_frames < target:
            with self.lock:
                if self.latest_bgr is None:
                    bgr = np.zeros((self.profile.height, self.profile.width, 3), dtype=np.uint8)
                    source_host_epoch = 0.0
                    source_monotonic = 0.0
                    device_ts_us = None
                    source_seq = 0
                    duplicated = False
                    placeholder = True
                else:
                    bgr = self.latest_bgr.copy()
                    source_host_epoch = self.latest_source_host_epoch
                    source_monotonic = self.latest_source_monotonic
                    device_ts_us = self.latest_device_ts_us
                    source_seq = self.latest_source_seq
                    duplicated = bool(self.frame_records and self.frame_records[-1].get("source_seq") == source_seq)
                    placeholder = False

            self.writer.write(bgr)
            if self.cfg.save_images:
                image_name = f"camera_{self.info.index:02d}_frame_{self.recorded_frames:08d}.jpg"
                cv2.imwrite(str(self.image_dir / image_name), bgr)

            video_pts_sec = self.recorded_frames / self.cfg.record_fps
            planned_epoch = self.start_wall_epoch + video_pts_sec
            emit_epoch = time.time()
            record = {
                "frame_index": self.recorded_frames,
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
            self.frame_records.append(record)
            self.recorded_frames += 1
            if duplicated:
                self.duplicated_frames += 1
            if placeholder:
                self.placeholder_frames += 1
            now_for_metadata = time.monotonic()
            if self.recorded_frames == 1 or now_for_metadata - self.last_metadata_write_ts >= 5.0:
                self.last_metadata_write_ts = now_for_metadata
                self.write_metadata(final=False)

    def source_fps(self) -> float:
        times = self.source_frame_times
        if len(times) < 2:
            return 0.0
        span = times[-1] - times[0]
        return (len(times) - 1) / span if span > 0 else 0.0

    def metrics(self) -> dict[str, Any]:
        now = time.monotonic()
        wall_elapsed = max(0.0, now - self.start_monotonic)
        video_elapsed = self.recorded_frames / self.cfg.record_fps if self.cfg.record_fps else 0.0
        return {
            "recorded_frames": self.recorded_frames,
            "source_frames": self.source_frames,
            "duplicated_frames": self.duplicated_frames,
            "placeholder_frames": self.placeholder_frames,
            "duplicate_frame_ratio": round(self.duplicated_frames / self.recorded_frames, 4) if self.recorded_frames else 0.0,
            "source_frame_fps": round(self.source_fps(), 3),
            "record_fps": self.cfg.record_fps,
            "camera_fps": self.profile.fps,
            "wall_elapsed_sec": round(wall_elapsed, 3),
            "video_elapsed_sec": round(video_elapsed, 3),
            "time_drift_sec": round(wall_elapsed - video_elapsed, 3),
            "error": self.error,
        }

    def metadata(self, final: bool) -> dict[str, Any]:
        return {
            "schema": "orbbec_multi_rgb_camera_metadata_v1",
            "final": final,
            "updated_at_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "device": asdict(self.info),
            "profile": asdict(self.profile) | {"label": self.profile.label},
            "video_path": str(self.video_path),
            "metadata_path": str(self.metadata_path),
            "start_epoch_ms": int(round(self.start_wall_epoch * 1000)),
            "start_utc": utc_iso_from_epoch(self.start_wall_epoch),
            "recording": self.metrics(),
            "camera_param": self.camera_param,
            "frame_timestamps": list(self.frame_records),
        }

    def write_metadata(self, final: bool) -> None:
        data = self.metadata(final=final)
        tmp_path = self.metadata_path.with_suffix(self.metadata_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(self.metadata_path)

    def draw_preview(self) -> None:
        import cv2
        import numpy as np

        with self.lock:
            frame = self.latest_bgr.copy() if self.latest_bgr is not None else None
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
        "schema": "orbbec_multi_rgb_session_metadata_v1",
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
        },
        "cameras": [
            {
                "device": asdict(rec.info),
                "profile": asdict(rec.profile) | {"label": rec.profile.label},
                "video_path": str(rec.video_path),
                "metadata_path": str(rec.metadata_path),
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
                cfg=cfg,
                session_dir=session_dir,
                session_name=session_name,
                start_wall_epoch=start_wall_epoch,
                start_monotonic=start_monotonic,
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
    parser.add_argument("--no-auto-merge", action="store_true", help="Do not auto-create the aligned merged video after recording.")
    parser.add_argument("--merge-mode", choices=("vstack", "hstack"), default="vstack", help="Merged video layout; vstack puts camera_00 above camera_01.")
    parser.add_argument("--merge-tolerance-ms", type=float, default=1.0, help="Timestamp tolerance for frame pairing.")
    parser.add_argument("--merge-draw-timestamp", action="store_true", help="Draw timestamp text on merged frames.")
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

    cfg = RecorderConfig(
        output_dir=args.output_dir,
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
