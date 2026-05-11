from __future__ import annotations  # 启用未来注解以支持类型提示

import argparse  # 用于解析命令行参数
import os  # 操作系统接口
import sys  # 系统特定参数和函数
import time  # 时间相关函数
from pathlib import Path  # 路径操作
from typing import Any  # 类型提示


PROJECT_ROOT = Path(__file__).resolve().parents[1]  # 获取项目根目录
DEFAULT_SDK_ROOT = (  # 默认SDK根目录路径
    PROJECT_ROOT
    / "third_party"
    / "orbbec_sdk_python"
    / "OrbbecSDK_Python_v1.1.4_win_x64_release"
    / "python3.9"
)
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "outputs" / "orbbec_capture"  # 默认输出目录


def configure_sdk_paths(sdk_root: Path) -> None:  # 配置SDK路径的函数
    sdk_root = sdk_root.resolve()  # 解析为绝对路径
    python_lib = sdk_root / "lib" / "python_lib"  # Python库路径
    c_lib = sdk_root / "lib" / "c_lib"  # C库路径

    missing = [path for path in (python_lib, c_lib) if not path.exists()]  # 检查缺失路径
    if missing:  # 如果有缺失
        formatted = "\n".join(f"  - {path}" for path in missing)  # 格式化缺失路径
        raise FileNotFoundError(f"Orbbec SDK path is incomplete:\n{formatted}")  # 抛出错误

    os.environ.setdefault("GLOG_minloglevel", "3")  # 设置日志级别
    sys.path.insert(0, str(python_lib))  # 将Python库添加到sys.path
    os.environ["PATH"] = f"{c_lib}{os.pathsep}{os.environ.get('PATH', '')}"  # 添加C库到PATH
    if hasattr(os, "add_dll_directory"):  # 如果支持添加DLL目录
        os.add_dll_directory(str(c_lib))  # 添加DLL目录


def safe_text(value: Any) -> str:  # 安全转换为文本的函数
    if callable(value):  # 如果是可调用对象
        value = value()  # 调用它
    if isinstance(value, bytes):  # 如果是字节
        return value.decode("utf-8", errors="replace")  # 解码为字符串
    return str(value)  # 否则转换为字符串


def print_device_info(device: Any, index: int, ob: Any) -> None:  # 打印设备信息的函数
    info = device.getDeviceInfo()  # 获取设备信息
    print(f"[device {index}]")  # 打印设备索引
    print(f"  name: {safe_text(info.name)}")  # 打印设备名称
    print(f"  vid/pid: {info.vid():#06x}/{info.pid():#06x}")  # 打印VID/PID
    print(f"  uid: {safe_text(info.uid)}")  # 打印UID
    print(f"  serial: {safe_text(info.serialNumber)}")  # 打印序列号
    print(f"  firmware: {safe_text(info.firmwareVersion)}")  # 打印固件版本

    sensor_names = {  # 传感器名称映射
        ob.OB_PY_SENSOR_COLOR: "color",  # 颜色传感器
        ob.OB_PY_SENSOR_DEPTH: "depth",  # 深度传感器
        ob.OB_PY_SENSOR_IR: "ir",  # IR传感器
        ob.OB_PY_SENSOR_GYRO: "gyro",  # 陀螺仪
        ob.OB_PY_SENSOR_ACCEL: "accel",  # 加速度计
    }
    sensors = device.getSensorList()  # 获取传感器列表
    labels = []  # 标签列表
    for sensor_index in range(sensors.count()):  # 遍历传感器
        sensor = sensors.getSensorByIndex(sensor_index)  # 获取传感器
        labels.append(sensor_names.get(sensor.type(), f"unknown({sensor.type()})"))  # 添加标签
    print(f"  sensors: {', '.join(labels) if labels else 'none'}")  # 打印传感器


def color_frame_to_bgr(frame: Any, ob: Any) -> Any:  # 将颜色帧转换为BGR的函数
    import cv2  # OpenCV库
    import numpy as np  # NumPy库

    data = frame.data()  # 获取帧数据
    width = frame.width()  # 获取宽度
    height = frame.height()  # 获取高度
    fmt = frame.format()  # 获取格式

    if fmt == ob.OB_PY_FORMAT_MJPG:  # 如果是MJPG格式
        return cv2.imdecode(data, cv2.IMREAD_COLOR)  # 解码为颜色图像
    if fmt == ob.OB_PY_FORMAT_RGB888:  # 如果是RGB888格式
        rgb = np.resize(data, (height, width, 3))  # 重塑为RGB
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)  # 转换为BGR
    if fmt == ob.OB_PY_FORMAT_YUYV:  # 如果是YUYV格式
        yuyv = np.resize(data, (height, width, 2))  # 重塑为YUYV
        return cv2.cvtColor(yuyv, cv2.COLOR_YUV2BGR_YUYV)  # 转换为BGR
    if fmt == ob.OB_PY_FORMAT_UYVY:  # 如果是UYVY格式
        uyvy = np.resize(data, (height, width, 2))  # 重塑为UYVY
        return cv2.cvtColor(uyvy, cv2.COLOR_YUV2BGR_UYVY)  # 转换为BGR
    if fmt == ob.OB_PY_FORMAT_I420:  # 如果是I420格式
        yuv = data.reshape((height * 3 // 2, width))  # 重塑为YUV
        return cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420)  # 转换为BGR
    raise ValueError(f"Unsupported color format: {fmt}")  # 抛出不支持格式错误


def depth_frame_to_uint16(frame: Any) -> Any:  # 将深度帧转换为uint16的函数
    import numpy as np  # NumPy库

    data = np.resize(frame.data(), (frame.height(), frame.width(), 2)).astype("uint16")  # 重塑数据
    depth = data[:, :, 0] + data[:, :, 1] * 256  # 计算深度
    return (depth * frame.getValueScale()).astype("uint16")  # 应用缩放并返回


def capture_frames(pipeline: Any, config: Any, ob: Any, output_dir: Path, frames: int, streams: set[str]) -> None:  # 捕获帧的函数
    import cv2  # OpenCV库

    output_dir.mkdir(parents=True, exist_ok=True)  # 创建输出目录
    pipeline.start(config, None)  # 启动管道

    saved_color = 0 if "color" in streams else frames  # 初始化保存的颜色帧数
    saved_depth = 0 if "depth" in streams else frames  # 初始化保存的深度帧数
    skipped = 0  # 跳过的帧数
    start = time.time()  # 开始时间

    try:  # 尝试块
        while saved_depth < frames or saved_color < frames:  # 当未保存足够帧时循环
            frameset = pipeline.waitForFrames(1000)  # 等待帧
            if frameset is None:  # 如果没有帧
                if time.time() - start > 20:  # 如果超时
                    raise TimeoutError("Timed out waiting for Orbbec frames.")  # 抛出超时错误
                continue  # 继续

            if skipped < 5:  # 如果跳过少于5帧
                skipped += 1  # 增加跳过计数
                continue  # 继续

            color = frameset.colorFrame()  # 获取颜色帧
            if color is not None and saved_color < frames:  # 如果有颜色帧且未保存足够
                try:  # 尝试保存
                    bgr = color_frame_to_bgr(color, ob)  # 转换为BGR
                    if bgr is not None:  # 如果转换成功
                        path = output_dir / f"color_{saved_color + 1:02d}.png"  # 路径
                        cv2.imwrite(str(path), bgr)  # 保存图像
                        print(f"saved {path}")  # 打印保存信息
                        saved_color += 1  # 增加保存计数
                except Exception as exc:  # 异常处理
                    print(f"warning: failed to save color frame: {exc}", file=sys.stderr)  # 打印警告
                    saved_color = frames  # 设置为最大以停止

            depth = frameset.depthFrame()  # 获取深度帧
            if depth is not None and saved_depth < frames:  # 如果有深度帧且未保存足够
                depth_mm = depth_frame_to_uint16(depth)  # 转换为uint16
                path = output_dir / f"depth_{saved_depth + 1:02d}.png"  # 路径
                cv2.imwrite(str(path), depth_mm)  # 保存图像
                print(f"saved {path}")  # 打印保存信息
                saved_depth += 1  # 增加保存计数
    finally:  # 最终块
        pipeline.stop()  # 停止管道


def main() -> int:  # 主函数
    parser = argparse.ArgumentParser(description="Connect to an Orbbec camera with the local Orbbec Python SDK.")  # 参数解析器
    parser.add_argument("--sdk-root", type=Path, default=DEFAULT_SDK_ROOT)  # SDK根参数
    parser.add_argument("--capture", action="store_true", help="Save color/depth PNG frames after connecting.")  # 捕获参数
    parser.add_argument("--frames", type=int, default=1, help="Number of color/depth frames to save.")  # 帧数参数
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)  # 输出目录参数
    args = parser.parse_args()  # 解析参数

    configure_sdk_paths(args.sdk_root)  # 配置SDK路径

    import ObTypes as ob  # 导入ObTypes
    import Context  # 导入Context
    import Pipeline  # 导入Pipeline
    import Version  # 导入Version
    from Error import ObException  # 导入异常

    try:  # 尝试块
        version = Version.Version()  # 获取版本
        print(f"Orbbec SDK: {version.getMajor()}.{version.getMinor()}.{version.getPatch()}")  # 打印版本

        context = Context.Context(None)  # 创建上下文
        context.setLoggerSeverity(ob.OB_PY_LOG_SEVERITY_ERROR)  # 设置日志严重性
        device_list = context.queryDeviceList()  # 查询设备列表
        device_count = device_list.deviceCount()  # 获取设备数量
        print(f"Detected SDK devices: {device_count}")  # 打印设备数量
        if device_count == 0:  # 如果没有设备
            print("No SDK device found. Check that SensorDriver is installed and the depth device is OK in Device Manager.")  # 打印错误信息
            return 2  # 返回错误码

        for index in range(device_count):  # 遍历设备
            print_device_info(device_list.getDevice(index), index, ob)  # 打印设备信息

        if not args.capture:  # 如果不捕获
            return 0  # 返回成功

        pipeline = Pipeline.Pipeline(None, None)  # 创建管道
        config = Pipeline.Config()  # 创建配置
        enabled = []  # 启用的流

        for sensor_type, label in ((ob.OB_PY_SENSOR_COLOR, "color"), (ob.OB_PY_SENSOR_DEPTH, "depth")):  # 遍历传感器类型
            try:  # 尝试启用流
                profiles = pipeline.getStreamProfileList(sensor_type)  # 获取流配置文件
                profile = profiles.getProfile(0).toConcreteStreamProfile(ob.OB_PY_STREAM_VIDEO)  # 获取配置文件
                config.enableStream(profile)  # 启用流
                enabled.append(label)  # 添加到启用列表
            except ObException as exc:  # 异常处理
                print(f"warning: {label} stream unavailable: {exc.getMessage()}", file=sys.stderr)  # 打印警告

        if not enabled:  # 如果没有启用
            print("No color/depth stream can be opened.")  # 打印错误
            return 3  # 返回错误码

        print(f"Enabled streams: {', '.join(enabled)}")  # 打印启用的流
        capture_frames(pipeline, config, ob, args.output_dir, max(1, args.frames), set(enabled))  # 捕获帧
        return 0  # 返回成功
    except ObException as exc:  # 异常处理
        print(  # 打印错误信息
            f"Orbbec SDK error: {exc.getName()} args={exc.getArgs()} "
            f"message={exc.getMessage()} type={exc.getExceptionType()} status={exc.getStatus()}",
            file=sys.stderr,
        )
        return 1  # 返回错误码


if __name__ == "__main__":  # 如果是主模块
    raise SystemExit(main())  # 退出并返回main的结果
