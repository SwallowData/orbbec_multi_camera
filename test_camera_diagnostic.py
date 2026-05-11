"""Diagnostic script to isolate the camera initialization error."""
import sys
import os

SDK_ROOT = r"E:\abz_camera\third_party\orbbec_sdk_python\OrbbecSDK_Python_v1.1.4_win_x64_release\python3.9"
python_lib = os.path.join(SDK_ROOT, "lib", "python_lib")
c_lib = os.path.join(SDK_ROOT, "lib", "c_lib")

print("=" * 60)
print("STEP 1: SDK path setup")
print("=" * 60)
sys.path.insert(0, python_lib)
os.environ["PATH"] = c_lib + os.pathsep + os.environ.get("PATH", "")
if hasattr(os, "add_dll_directory"):
    os.add_dll_directory(c_lib)
print(f"sys.path[0]: {sys.path[0]}")
print(f"PATH includes c_lib: {c_lib in os.environ['PATH']}")

print()
print("=" * 60)
print("STEP 2: Import ObTypes and Pipeline")
print("=" * 60)
import ObTypes as ob
import Pipeline
print("Import OK")

print()
print("=" * 60)
print("STEP 3: Create Pipeline with None (enumerate devices)")
print("=" * 60)
pipe = Pipeline.Pipeline(None, None)
print("Pipeline created OK")

print()
print("=" * 60)
print("STEP 4: Get color profile list")
print("=" * 60)
profiles = pipe.getStreamProfileList(ob.OB_PY_SENSOR_COLOR)
print(f"Profile count: {profiles.count()}")

for i in range(profiles.count()):
    try:
        stream = profiles.getProfile(i).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)
        print(f"  Profile {i}: {stream.width()}x{stream.height()} @ {stream.fps()} FPS")
    except Exception as e:
        print(f"  Profile {i}: ERROR - {e}")

pipe.stop()
print()
print("All steps passed!")
