"""Diagnostic for start_recording in RGB GUI."""
import sys, os, threading, time, traceback

# Step 1: Configure SDK paths
SDK_ROOT = r"E:\abz_camera\third_party\orbbec_sdk_python\OrbbecSDK_Python_v1.1.4_win_x64_release\python3.9"
sys.path.insert(0, os.path.join(SDK_ROOT, "lib", "python_lib"))
os.environ["PATH"] = os.path.join(SDK_ROOT, "lib", "c_lib") + os.pathsep + os.environ.get("PATH", "")
if hasattr(os, "add_dll_directory"):
    os.add_dll_directory(os.path.join(SDK_ROOT, "lib", "c_lib"))

print("Step 1: SDK configured")

# Step 2: Import Orbbec SDK
import ObTypes as ob
import Pipeline
import Context
print("Step 2: SDK imports OK")

# Step 3: Start camera preview (simulate what GUI does before recording)
ctx = Context.Context(None)
device_list = ctx.queryDeviceList()
device_count = device_list.deviceCount()
print(f"Step 3: Found {device_count} device(s)")

if device_count == 0:
    print("ERROR: No devices found. Cannot test recording.")
    sys.exit(1)

# Step 4: Try to create pipeline and get color profile (like load_color_profiles)
pipe = Pipeline.Pipeline(None, None)
profiles = pipe.getStreamProfileList(ob.OB_PY_SENSOR_COLOR)
print(f"Step 4: Got {profiles.count()} color profiles")

# Step 5: Try to start recording by opening a video file (simulate CameraWorker.start_recording)
print("Step 5: Testing video writer creation...")
import cv2
test_path = r"E:\abz_camera\outputs\test_recording_diagnostic.mp4"

fourcc = cv2.VideoWriter_fourcc(*"avc1")
writer = cv2.VideoWriter(str(test_path), fourcc, 30, (640, 480))
print(f"  VideoWriter opened: {writer.isOpened()}")
writer.release()

# Step 6: Test creating MultiCameraRecorder (import and basic instantiation)
print("Step 6: Testing MultiCameraRecorder import and instantiation...")
import orbbec_multi_rgb_recorder as multi_rec
print("  Import OK")

# Step 7: Test RecorderConfig creation (what GUI builds when starting recording)
print("Step 7: Testing RecorderConfig creation...")
from pathlib import Path
from dataclasses import dataclass

# Just test that the config dataclass can be created
# Note: Can't actually start recording without more setup
print("  All basic components importable")

print()
print("All steps passed! If you see errors below, they come from actual recording test.")
print()

# Now test the actual recording path
print("=" * 60)
print("Testing actual recording path (multi-camera mode)")
print("=" * 60)

try:
    # Simulate what AppState.start_multi_recording does
    output_dir = Path(r"E:\abz_camera\outputs\rgbd_recordings")
    output_dir.mkdir(parents=True, exist_ok=True)

    from orbbec_multi_rgb_recorder import RecorderConfig, ColorProfile, device_info_from_list

    cfg = RecorderConfig(
        output_dir=output_dir,
        prefix="diagnostic_test",
        width=640,
        height=480,
        camera_fps=30,
        record_fps=30,
        duration_sec=0.0,
        max_cameras=0,
        format_name="MJPG",
        delay_ms=1500,
        start_at_ms=None,
        preview=False,
        save_images=False,
        exposure=None,
        gain=None,
        enable_depth=False,
        depth_width=0,
        depth_height=0,
        depth_queue_size=120,
        save_depth_preview_video=False,
        depth_preview_max_mm=5000,
    )
    print(f"  RecorderConfig created OK: {cfg}")

    # Test device_info_from_list
    info = device_info_from_list(device_list, 0)
    print(f"  device_info_from_list: index={info.index}, name={info.name}, serial={info.serial}")

    print()
    print("All recording components OK!")
    print("The issue might be in the HTTP request handling or server threading.")

except Exception as e:
    print(f"ERROR: {e}")
    traceback.print_exc()
