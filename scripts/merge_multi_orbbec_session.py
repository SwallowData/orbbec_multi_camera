from __future__ import annotations

import argparse
import csv
import json
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RECORDINGS_DIR = PROJECT_ROOT / "outputs" / "rgb_recordings"


@dataclass(frozen=True)
class VideoInfo:
    path: Path
    frame_count: int
    fps: float
    width: int
    height: int


@dataclass(frozen=True)
class FramePair:
    output_index: int
    timestamp_ms: float
    a_index: int
    a_time_ms: float
    b_index: int
    b_time_ms: float
    delta_ms: float


def camera_sort_key(path: Path) -> tuple[int, str]:
    parts = path.stem.split("_")
    if len(parts) >= 2 and parts[0] == "camera":
        try:
            return int(parts[1]), path.name
        except ValueError:
            pass
    return 9999, path.name


def latest_session_dir() -> Path:
    candidates = [
        path
        for path in DEFAULT_RECORDINGS_DIR.iterdir()
        if path.is_dir() and (path / "session.json").exists() and list(path.glob("camera_*_rgb_*.mp4"))
    ]
    if not candidates:
        raise RuntimeError(f"No multi-camera session found in {DEFAULT_RECORDINGS_DIR}")
    return max(candidates, key=lambda path: path.stat().st_mtime)


def find_camera_videos(session_dir: Path) -> list[Path]:
    videos = sorted(session_dir.glob("camera_*_rgb_*.mp4"), key=camera_sort_key)
    if len(videos) != 2:
        raise RuntimeError(f"Expected exactly 2 camera_*_rgb_*.mp4 files in {session_dir}, found {len(videos)}")
    return videos


def find_depth_preview_videos(session_dir: Path) -> list[Path]:
    return sorted(session_dir.glob("camera_*_depth_preview_*.mp4"), key=camera_sort_key)


def open_video(path: Path) -> VideoInfo:
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open video: {path}")
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()
    if frame_count <= 0 or fps <= 0 or width <= 0 or height <= 0:
        raise RuntimeError(f"Invalid video metadata: {path}")
    return VideoInfo(path=path, frame_count=frame_count, fps=fps, width=width, height=height)


def load_frame_times_ms(json_path: Path, frame_count: int, timestamp_key: str) -> list[float]:
    metadata = json.loads(json_path.read_text(encoding="utf-8-sig"))
    frame_timestamps = metadata.get("frame_timestamps")
    if not isinstance(frame_timestamps, list):
        raise RuntimeError(f"{json_path} has no frame_timestamps list")

    times = [math.nan] * frame_count
    for sequential_index, item in enumerate(frame_timestamps):
        if not isinstance(item, dict):
            continue
        frame_index = int(item.get("frame_index", sequential_index))
        value = item.get(timestamp_key)
        if not isinstance(value, (int, float)) or value <= 0:
            raise RuntimeError(f"{json_path} frame {frame_index} has invalid {timestamp_key}: {value!r}")
        if 0 <= frame_index < frame_count:
            times[frame_index] = float(value) * 1000.0

    missing = [index for index, value in enumerate(times) if math.isnan(value)]
    if missing:
        examples = ", ".join(str(index) for index in missing[:8])
        raise RuntimeError(f"{json_path} is missing timestamps for frame(s): {examples}")
    return times


def match_frame_pairs(a_times: list[float], b_times: list[float], tolerance_ms: float) -> list[FramePair]:
    pairs: list[FramePair] = []
    b_cursor = 0
    for a_index, a_time_ms in enumerate(a_times):
        while b_cursor + 1 < len(b_times) and abs(b_times[b_cursor + 1] - a_time_ms) <= abs(b_times[b_cursor] - a_time_ms):
            b_cursor += 1
        delta_ms = b_times[b_cursor] - a_time_ms
        if abs(delta_ms) <= tolerance_ms:
            pairs.append(
                FramePair(
                    output_index=len(pairs),
                    timestamp_ms=(a_time_ms + b_times[b_cursor]) / 2.0,
                    a_index=a_index,
                    a_time_ms=a_time_ms,
                    b_index=b_cursor,
                    b_time_ms=b_times[b_cursor],
                    delta_ms=delta_ms,
                )
            )
    return pairs


def infer_output_fps(pairs: list[FramePair], fallback_fps: float) -> float:
    intervals = [
        pairs[index].timestamp_ms - pairs[index - 1].timestamp_ms
        for index in range(1, len(pairs))
        if pairs[index].timestamp_ms > pairs[index - 1].timestamp_ms
    ]
    if not intervals:
        return fallback_fps
    avg_interval_ms = sum(intervals) / len(intervals)
    return 1000.0 / avg_interval_ms if avg_interval_ms > 0 else fallback_fps


def seek_or_read(cap: cv2.VideoCapture, current_index: int, target_index: int) -> tuple[bool, np.ndarray | None, int]:
    if target_index < current_index or target_index - current_index > 3:
        cap.set(cv2.CAP_PROP_POS_FRAMES, target_index)
        current_index = target_index
    while current_index <= target_index:
        ok, frame = cap.read()
        if not ok:
            return False, None, current_index
        if current_index == target_index:
            return True, frame, current_index + 1
        current_index += 1
    return False, None, current_index


def resize_to_width(frame: np.ndarray, width: int) -> np.ndarray:
    if frame.shape[1] == width:
        return frame
    height = max(1, int(round(frame.shape[0] * width / frame.shape[1])))
    return cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)


def resize_to_height(frame: np.ndarray, height: int) -> np.ndarray:
    if frame.shape[0] == height:
        return frame
    width = max(1, int(round(frame.shape[1] * height / frame.shape[0])))
    return cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)


def fuse_frames(a_frame: np.ndarray, b_frame: np.ndarray, mode: str) -> np.ndarray:
    if mode == "vstack":
        target_width = min(a_frame.shape[1], b_frame.shape[1])
        return np.vstack((resize_to_width(a_frame, target_width), resize_to_width(b_frame, target_width)))
    if mode == "hstack":
        target_height = min(a_frame.shape[0], b_frame.shape[0])
        return np.hstack((resize_to_height(a_frame, target_height), resize_to_height(b_frame, target_height)))
    raise ValueError(f"Unsupported mode: {mode}")


def draw_label(frame: np.ndarray, label: str) -> None:
    cv2.putText(frame, label, (16, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 3, cv2.LINE_AA)
    cv2.putText(frame, label, (16, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (0, 0, 0), 1, cv2.LINE_AA)


def write_alignment_csv(path: Path, pairs: list[FramePair]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(("output_frame", "timestamp_ms", "a_frame", "a_time_ms", "b_frame", "b_time_ms", "delta_ms"))
        for pair in pairs:
            writer.writerow(
                (
                    pair.output_index,
                    f"{pair.timestamp_ms:.6f}",
                    pair.a_index,
                    f"{pair.a_time_ms:.6f}",
                    pair.b_index,
                    f"{pair.b_time_ms:.6f}",
                    f"{pair.delta_ms:.6f}",
                )
            )


def render_video(
    a_info: VideoInfo,
    b_info: VideoInfo,
    pairs: list[FramePair],
    output_path: Path,
    output_fps: float,
    mode: str,
    draw_timestamp: bool,
) -> None:
    cap_a = cv2.VideoCapture(str(a_info.path))
    cap_b = cv2.VideoCapture(str(b_info.path))
    if not cap_a.isOpened() or not cap_b.isOpened():
        raise RuntimeError("Failed to reopen input videos")

    writer: cv2.VideoWriter | None = None
    current_a = 0
    current_b = 0
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            for pair in pairs:
                future_a = pool.submit(seek_or_read, cap_a, current_a, pair.a_index)
                future_b = pool.submit(seek_or_read, cap_b, current_b, pair.b_index)
                ok_a, a_frame, current_a = future_a.result()
                ok_b, b_frame, current_b = future_b.result()
                if not ok_a or a_frame is None:
                    raise RuntimeError(f"Failed to read frame {pair.a_index} from {a_info.path}")
                if not ok_b or b_frame is None:
                    raise RuntimeError(f"Failed to read frame {pair.b_index} from {b_info.path}")

                fused = fuse_frames(a_frame, b_frame, mode)
                if draw_timestamp:
                    draw_label(fused, f"t={pair.timestamp_ms:.3f} ms | A#{pair.a_index} B#{pair.b_index} | d={pair.delta_ms:+.3f} ms")
                if writer is None:
                    height, width = fused.shape[:2]
                    writer = cv2.VideoWriter(str(output_path), cv2.VideoWriter_fourcc(*"mp4v"), output_fps, (width, height))
                    if not writer.isOpened():
                        raise RuntimeError(f"Cannot open output video writer: {output_path}")
                writer.write(fused)
    finally:
        cap_a.release()
        cap_b.release()
        if writer is not None:
            writer.release()
    if writer is None:
        raise RuntimeError("No frames were written")


def summarize_pairs(pairs: list[FramePair]) -> str:
    deltas = [abs(pair.delta_ms) for pair in pairs]
    return (
        f"matched={len(pairs)}, "
        f"A[{pairs[0].a_index}->{pairs[-1].a_index}], "
        f"B[{pairs[0].b_index}->{pairs[-1].b_index}], "
        f"max_delta_ms={max(deltas):.6f}, "
        f"avg_delta_ms={sum(deltas) / len(deltas):.6f}"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Align and vertically/horizontally merge two videos in one multi-Orbbec session.")
    parser.add_argument("--session-dir", type=Path, default=None, help="multi-camera session folder; default is latest session")
    parser.add_argument("--output", type=Path, default=None, help="output merged mp4; default is inside session folder")
    parser.add_argument("--mode", choices=("vstack", "hstack"), default="vstack", help="vstack puts camera_00 above camera_01")
    parser.add_argument("--timestamp-key", choices=("planned_host_epoch", "emit_host_epoch"), default="planned_host_epoch")
    parser.add_argument("--tolerance-ms", type=float, default=1.0)
    parser.add_argument("--draw-timestamp", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def merge_session(
    session_dir: Path,
    output: Path | None = None,
    mode: str = "vstack",
    timestamp_key: str = "planned_host_epoch",
    tolerance_ms: float = 1.0,
    draw_timestamp: bool = False,
    dry_run: bool = False,
) -> dict[str, object]:
    session_dir = session_dir.resolve()
    if not session_dir.exists():
        raise RuntimeError(f"Session directory does not exist: {session_dir}")
    if tolerance_ms < 0:
        raise RuntimeError("tolerance_ms must be non-negative")

    videos = find_camera_videos(session_dir)
    infos = [open_video(path) for path in videos]
    json_paths = [path.with_suffix(".json") for path in videos]
    for json_path in json_paths:
        if not json_path.exists():
            raise RuntimeError(f"Missing JSON metadata for video: {json_path}")

    a_times = load_frame_times_ms(json_paths[0], infos[0].frame_count, timestamp_key)
    b_times = load_frame_times_ms(json_paths[1], infos[1].frame_count, timestamp_key)
    pairs = match_frame_pairs(a_times, b_times, tolerance_ms)
    if not pairs:
        raise RuntimeError("No matched frames; check timestamp key and tolerance")

    output_path = output or (session_dir / f"{session_dir.name}_{mode}_aligned.mp4")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    alignment_csv = output_path.with_suffix(".alignment.csv")
    write_alignment_csv(alignment_csv, pairs)
    output_fps = infer_output_fps(pairs, min(infos[0].fps, infos[1].fps))

    summary: dict[str, object] = {
        "session_dir": str(session_dir),
        "camera_a": str(videos[0]),
        "camera_b": str(videos[1]),
        "a_frames": infos[0].frame_count,
        "a_fps": infos[0].fps,
        "b_frames": infos[1].frame_count,
        "b_fps": infos[1].fps,
        "timestamp_key": timestamp_key,
        "matched_frames": len(pairs),
        "a_first_frame": pairs[0].a_index,
        "a_last_frame": pairs[-1].a_index,
        "b_first_frame": pairs[0].b_index,
        "b_last_frame": pairs[-1].b_index,
        "max_delta_ms": max(abs(pair.delta_ms) for pair in pairs),
        "avg_delta_ms": sum(abs(pair.delta_ms) for pair in pairs) / len(pairs),
        "output_fps": output_fps,
        "alignment_csv": str(alignment_csv),
        "output_video": str(output_path),
        "dry_run": dry_run,
        "mode": mode,
    }

    if not dry_run:
        render_video(
            a_info=infos[0],
            b_info=infos[1],
            pairs=pairs,
            output_path=output_path,
            output_fps=output_fps,
            mode=mode,
            draw_timestamp=draw_timestamp,
        )
        out_info = open_video(output_path)
        summary.update(
            {
                "output_frames": out_info.frame_count,
                "output_width": out_info.width,
                "output_height": out_info.height,
                "output_size_bytes": output_path.stat().st_size,
            }
        )
        depth_preview_videos = find_depth_preview_videos(session_dir)
        if len(depth_preview_videos) == 2:
            depth_infos = [open_video(path) for path in depth_preview_videos]
            if pairs[-1].a_index < depth_infos[0].frame_count and pairs[-1].b_index < depth_infos[1].frame_count:
                depth_output_path = session_dir / f"{session_dir.name}_depth_preview_{mode}_aligned.mp4"
                render_video(
                    a_info=depth_infos[0],
                    b_info=depth_infos[1],
                    pairs=pairs,
                    output_path=depth_output_path,
                    output_fps=output_fps,
                    mode=mode,
                    draw_timestamp=draw_timestamp,
                )
                depth_out_info = open_video(depth_output_path)
                summary.update(
                    {
                        "depth_preview_video_a": str(depth_preview_videos[0]),
                        "depth_preview_video_b": str(depth_preview_videos[1]),
                        "merged_depth_preview_video": str(depth_output_path),
                        "merged_depth_preview_frames": depth_out_info.frame_count,
                        "merged_depth_preview_width": depth_out_info.width,
                        "merged_depth_preview_height": depth_out_info.height,
                    }
                )
    return summary


def main() -> int:
    args = parse_args()
    session_dir = args.session_dir or latest_session_dir()
    summary = merge_session(
        session_dir=session_dir,
        output=args.output,
        mode=args.mode,
        timestamp_key=args.timestamp_key,
        tolerance_ms=args.tolerance_ms,
        draw_timestamp=args.draw_timestamp,
        dry_run=args.dry_run,
    )
    print(f"session_dir={summary['session_dir']}")
    print(f"camera_a={summary['camera_a']}")
    print(f"camera_b={summary['camera_b']}")
    print(f"a_frames={summary['a_frames']}, a_fps={float(summary['a_fps']):.6f}")
    print(f"b_frames={summary['b_frames']}, b_fps={float(summary['b_fps']):.6f}")
    print(f"timestamp_key={summary['timestamp_key']}")
    print(
        f"matched={summary['matched_frames']}, "
        f"A[{summary['a_first_frame']}->{summary['a_last_frame']}], "
        f"B[{summary['b_first_frame']}->{summary['b_last_frame']}], "
        f"max_delta_ms={float(summary['max_delta_ms']):.6f}, "
        f"avg_delta_ms={float(summary['avg_delta_ms']):.6f}"
    )
    print(f"output_fps={float(summary['output_fps']):.6f}")
    print(f"alignment_csv={summary['alignment_csv']}")
    if args.dry_run:
        print("dry_run=true; video rendering skipped")
    else:
        print(f"output_video={summary['output_video']}")
        if summary.get("merged_depth_preview_video"):
            print(f"merged_depth_preview_video={summary['merged_depth_preview_video']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
