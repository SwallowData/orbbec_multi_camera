#include <libobsensor/ObSensor.hpp>

#include <opencv2/opencv.hpp>

#include <atomic>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cctype>
#include <ctime>
#include <cstdint>
#include <deque>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <memory>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;

struct DeviceDescriptor {
    uint32_t listIndex = 0;
    std::string name;
    std::string serial;
    std::string uid;
    int vid = 0;
    int pid = 0;
};

struct AppConfig {
    fs::path outputRoot = fs::path("outputs");
    std::string prefix = "multi_orbbec";
    int width = 0;
    int height = 0;
    int cameraFps = 15;
    double recordFps = 15.0;
    int durationSec = 10;
    int maxCameras = 0;
    int delayMs = 1500;
    uint64_t startAtEpochMs = 0;
    bool preview = true;
    bool saveImages = false;
    OBFormat requestedFormat = OB_FORMAT_UNKNOWN;
};

struct SelectedProfile {
    uint32_t width = 0;
    uint32_t height = 0;
    uint32_t fps = 0;
    OBFormat format = OB_FORMAT_UNKNOWN;
};

struct FrameRecord {
    uint64_t frameIndex = 0;
    double videoPtsSec = 0.0;
    uint64_t plannedEpochMs = 0;
    uint64_t emitEpochMs = 0;
    int64_t emitLagMs = 0;
    uint64_t sourceHostEpochMs = 0;
    uint64_t sdkSystemTimestamp = 0;
    uint64_t deviceTimestampUs = 0;
    uint64_t sourceFrameIndex = 0;
    bool duplicated = false;
    bool placeholder = false;
};

struct LatestFrame {
    cv::Mat bgr;
    uint64_t sourceHostEpochMs = 0;
    uint64_t sdkSystemTimestamp = 0;
    uint64_t deviceTimestampUs = 0;
    uint64_t sourceFrameIndex = 0;
    bool valid = false;
};

struct RecorderStatus {
    uint64_t sourceFrames = 0;
    uint64_t outputFrames = 0;
    uint64_t duplicateFrames = 0;
    uint64_t placeholderFrames = 0;
    double sourceFps = 0.0;
    double outputFps = 0.0;
    double driftMs = 0.0;
    bool done = false;
    std::string error;
};

uint64_t nowEpochMs() {
    return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::milliseconds>(
                                    std::chrono::system_clock::now().time_since_epoch())
                                    .count());
}

std::string formatUtc(uint64_t epochMs) {
    const std::time_t sec = static_cast<std::time_t>(epochMs / 1000);
    std::tm tmValue{};
#ifdef _WIN32
    gmtime_s(&tmValue, &sec);
#else
    gmtime_r(&sec, &tmValue);
#endif
    std::ostringstream oss;
    oss << std::put_time(&tmValue, "%Y-%m-%dT%H:%M:%S") << "."
        << std::setw(3) << std::setfill('0') << (epochMs % 1000) << "Z";
    return oss.str();
}

std::string formatLocalForPath(uint64_t epochMs) {
    const std::time_t sec = static_cast<std::time_t>(epochMs / 1000);
    std::tm tmValue{};
#ifdef _WIN32
    localtime_s(&tmValue, &sec);
#else
    localtime_r(&sec, &tmValue);
#endif
    std::ostringstream oss;
    oss << std::put_time(&tmValue, "%Y%m%d_%H%M%S") << "_"
        << std::setw(3) << std::setfill('0') << (epochMs % 1000);
    return oss.str();
}

std::string jsonEscape(const std::string &value) {
    std::ostringstream oss;
    for(char ch : value) {
        switch(ch) {
        case '\\':
            oss << "\\\\";
            break;
        case '"':
            oss << "\\\"";
            break;
        case '\b':
            oss << "\\b";
            break;
        case '\f':
            oss << "\\f";
            break;
        case '\n':
            oss << "\\n";
            break;
        case '\r':
            oss << "\\r";
            break;
        case '\t':
            oss << "\\t";
            break;
        default:
            if(static_cast<unsigned char>(ch) < 0x20) {
                oss << "\\u" << std::hex << std::setw(4) << std::setfill('0')
                    << static_cast<int>(static_cast<unsigned char>(ch));
            }
            else {
                oss << ch;
            }
            break;
        }
    }
    return oss.str();
}

std::string sanitizePathPart(const std::string &raw) {
    std::string out;
    for(char ch : raw) {
        const unsigned char uch = static_cast<unsigned char>(ch);
        if(std::isalnum(uch) || ch == '-' || ch == '_') {
            out.push_back(ch);
        }
        else if(ch == ' ' || ch == '.') {
            out.push_back('_');
        }
    }
    if(out.empty()) {
        out = "unnamed";
    }
    return out;
}

std::string formatToString(OBFormat format) {
    switch(format) {
    case OB_FORMAT_YUYV:
        return "YUYV";
    case OB_FORMAT_YUY2:
        return "YUY2";
    case OB_FORMAT_UYVY:
        return "UYVY";
    case OB_FORMAT_NV12:
        return "NV12";
    case OB_FORMAT_NV21:
        return "NV21";
    case OB_FORMAT_MJPG:
        return "MJPG";
    case OB_FORMAT_H264:
        return "H264";
    case OB_FORMAT_H265:
        return "H265";
    case OB_FORMAT_I420:
        return "I420";
    case OB_FORMAT_RGB:
        return "RGB";
    case OB_FORMAT_BGR:
        return "BGR";
    case OB_FORMAT_BGRA:
        return "BGRA";
    case OB_FORMAT_GRAY:
        return "GRAY";
    case OB_FORMAT_UNKNOWN:
        return "UNKNOWN";
    default:
        return "FORMAT_" + std::to_string(static_cast<int>(format));
    }
}

OBFormat parseFormat(const std::string &raw) {
    std::string value;
    for(char ch : raw) {
        value.push_back(static_cast<char>(std::toupper(static_cast<unsigned char>(ch))));
    }
    if(value == "AUTO" || value.empty()) {
        return OB_FORMAT_UNKNOWN;
    }
    if(value == "MJPG" || value == "MJPEG") {
        return OB_FORMAT_MJPG;
    }
    if(value == "RGB") {
        return OB_FORMAT_RGB;
    }
    if(value == "BGR") {
        return OB_FORMAT_BGR;
    }
    if(value == "BGRA") {
        return OB_FORMAT_BGRA;
    }
    if(value == "YUYV" || value == "YUY2") {
        return OB_FORMAT_YUYV;
    }
    if(value == "UYVY") {
        return OB_FORMAT_UYVY;
    }
    if(value == "NV12") {
        return OB_FORMAT_NV12;
    }
    if(value == "NV21") {
        return OB_FORMAT_NV21;
    }
    if(value == "I420") {
        return OB_FORMAT_I420;
    }
    if(value == "GRAY") {
        return OB_FORMAT_GRAY;
    }
    throw std::runtime_error("Unsupported --format: " + raw);
}

bool isSupportedColorFormat(OBFormat format) {
    switch(format) {
    case OB_FORMAT_MJPG:
    case OB_FORMAT_RGB:
    case OB_FORMAT_BGR:
    case OB_FORMAT_BGRA:
    case OB_FORMAT_YUYV:
    case OB_FORMAT_YUY2:
    case OB_FORMAT_UYVY:
    case OB_FORMAT_NV12:
    case OB_FORMAT_NV21:
    case OB_FORMAT_I420:
    case OB_FORMAT_GRAY:
        return true;
    default:
        return false;
    }
}

int formatPriority(OBFormat format) {
    switch(format) {
    case OB_FORMAT_MJPG:
        return 0;
    case OB_FORMAT_RGB:
        return 1;
    case OB_FORMAT_BGR:
        return 2;
    case OB_FORMAT_YUYV:
    case OB_FORMAT_YUY2:
        return 3;
    case OB_FORMAT_UYVY:
        return 4;
    case OB_FORMAT_NV12:
    case OB_FORMAT_NV21:
    case OB_FORMAT_I420:
        return 5;
    case OB_FORMAT_BGRA:
        return 6;
    case OB_FORMAT_GRAY:
        return 7;
    default:
        return 100;
    }
}

bool parseBool(const std::string &raw) {
    std::string value;
    for(char ch : raw) {
        value.push_back(static_cast<char>(std::tolower(static_cast<unsigned char>(ch))));
    }
    if(value == "1" || value == "true" || value == "yes" || value == "on") {
        return true;
    }
    if(value == "0" || value == "false" || value == "no" || value == "off") {
        return false;
    }
    throw std::runtime_error("Invalid boolean value: " + raw);
}

std::string getArgValue(int argc, char **argv, const std::string &name, const std::string &fallback) {
    for(int i = 1; i < argc; ++i) {
        if(argv[i] == name && i + 1 < argc) {
            return argv[i + 1];
        }
    }
    return fallback;
}

bool hasArg(int argc, char **argv, const std::string &name) {
    for(int i = 1; i < argc; ++i) {
        if(argv[i] == name) {
            return true;
        }
    }
    return false;
}

AppConfig parseConfig(int argc, char **argv) {
    AppConfig cfg;
    cfg.outputRoot = fs::path(getArgValue(argc, argv, "--output", cfg.outputRoot.string()));
    cfg.prefix = getArgValue(argc, argv, "--prefix", cfg.prefix);
    cfg.width = std::stoi(getArgValue(argc, argv, "--width", std::to_string(cfg.width)));
    cfg.height = std::stoi(getArgValue(argc, argv, "--height", std::to_string(cfg.height)));
    cfg.cameraFps = std::stoi(getArgValue(argc, argv, "--camera-fps", std::to_string(cfg.cameraFps)));
    cfg.recordFps = std::stod(getArgValue(argc, argv, "--record-fps", std::to_string(cfg.recordFps)));
    cfg.durationSec = std::stoi(getArgValue(argc, argv, "--duration-sec", std::to_string(cfg.durationSec)));
    cfg.maxCameras = std::stoi(getArgValue(argc, argv, "--max-cameras", std::to_string(cfg.maxCameras)));
    cfg.delayMs = std::stoi(getArgValue(argc, argv, "--delay-ms", std::to_string(cfg.delayMs)));
    cfg.startAtEpochMs = static_cast<uint64_t>(
        std::stoull(getArgValue(argc, argv, "--start-at-ms", std::to_string(cfg.startAtEpochMs))));
    cfg.preview = parseBool(getArgValue(argc, argv, "--preview", cfg.preview ? "true" : "false"));
    cfg.saveImages = parseBool(getArgValue(argc, argv, "--save-images", cfg.saveImages ? "true" : "false"));
    cfg.requestedFormat = parseFormat(getArgValue(argc, argv, "--format", "auto"));

    if(cfg.recordFps <= 0.0 || cfg.recordFps > 240.0) {
        throw std::runtime_error("--record-fps must be in (0, 240]");
    }
    if(cfg.durationSec < 0) {
        throw std::runtime_error("--duration-sec must be >= 0");
    }
    if(cfg.width < 0 || cfg.height < 0 || cfg.cameraFps < 0 || cfg.maxCameras < 0) {
        throw std::runtime_error("--width/--height/--camera-fps/--max-cameras must be >= 0");
    }
    return cfg;
}

std::string usageText() {
    return R"(Orbbec multi-camera RGB recorder

Usage:
  orbbec_multi_recorder.exe --list
  orbbec_multi_recorder.exe [options]

Options:
  --output DIR              Output root. Default: outputs
  --prefix NAME             Prefix before timestamp in session folder. Default: multi_orbbec
  --width N                 Color width. 0 means auto. Default: 0
  --height N                Color height. 0 means auto. Default: 0
  --camera-fps N            Camera stream FPS. 0 means auto. Default: 15
  --record-fps N            Saved video FPS/timeline FPS. Default: 15
  --duration-sec N          Recording duration. 0 means until ENTER/q. Default: 10
  --max-cameras N           0 means all connected devices. Default: 0
  --format auto|mjpg|rgb|bgr|yuyv|uyvy|nv12|nv21|i420|gray
  --start-at-ms EPOCH_MS    Scheduled start time in Unix epoch milliseconds.
  --delay-ms N              Start N ms after all devices are prepared. Default: 1500
  --preview true|false      Show OpenCV preview windows with timer/fps. Default: true
  --save-images true|false  Also save one JPG per emitted video frame. Default: false
)";
}

std::vector<std::shared_ptr<ob::VideoStreamProfile>> getColorProfiles(std::shared_ptr<ob::Pipeline> pipeline) {
    std::vector<std::shared_ptr<ob::VideoStreamProfile>> profiles;
    auto profileList = pipeline->getStreamProfileList(OB_SENSOR_COLOR);
    for(uint32_t i = 0; i < profileList->count(); ++i) {
        try {
            auto profile = profileList->getProfile(i)->as<ob::VideoStreamProfile>();
            profiles.push_back(profile);
        }
        catch(...) {
        }
    }
    return profiles;
}

std::string profileListText(const std::vector<std::shared_ptr<ob::VideoStreamProfile>> &profiles) {
    std::ostringstream oss;
    for(size_t i = 0; i < profiles.size(); ++i) {
        const auto &p = profiles[i];
        oss << "    [" << i << "] " << p->width() << "x" << p->height()
            << " " << p->fps() << "fps " << formatToString(p->format()) << "\n";
    }
    return oss.str();
}

std::shared_ptr<ob::VideoStreamProfile> selectColorProfile(
    const std::vector<std::shared_ptr<ob::VideoStreamProfile>> &profiles, const AppConfig &cfg) {
    std::shared_ptr<ob::VideoStreamProfile> best;
    for(const auto &profile : profiles) {
        if(!isSupportedColorFormat(profile->format())) {
            continue;
        }
        if(cfg.requestedFormat != OB_FORMAT_UNKNOWN && profile->format() != cfg.requestedFormat) {
            continue;
        }
        if(cfg.width > 0 && static_cast<int>(profile->width()) != cfg.width) {
            continue;
        }
        if(cfg.height > 0 && static_cast<int>(profile->height()) != cfg.height) {
            continue;
        }
        if(cfg.cameraFps > 0 && static_cast<int>(profile->fps()) != cfg.cameraFps) {
            continue;
        }
        if(!best) {
            best = profile;
            continue;
        }
        const int currentPriority = formatPriority(profile->format());
        const int bestPriority = formatPriority(best->format());
        const uint64_t currentArea = static_cast<uint64_t>(profile->width()) * profile->height();
        const uint64_t bestArea = static_cast<uint64_t>(best->width()) * best->height();
        if(currentPriority < bestPriority ||
           (currentPriority == bestPriority && currentArea > bestArea)) {
            best = profile;
        }
    }

    if(!best) {
        std::ostringstream oss;
        oss << "No matching color profile. Requested width=" << cfg.width
            << " height=" << cfg.height << " camera_fps=" << cfg.cameraFps
            << " format=" << formatToString(cfg.requestedFormat) << "\nAvailable profiles:\n"
            << profileListText(profiles);
        throw std::runtime_error(oss.str());
    }
    return best;
}

cv::Mat decodeColorFrame(const std::shared_ptr<ob::ColorFrame> &frame) {
    const int width = static_cast<int>(frame->width());
    const int height = static_cast<int>(frame->height());
    auto *data = static_cast<uint8_t *>(frame->data());
    const uint32_t size = frame->dataSize();
    cv::Mat bgr;

    switch(frame->format()) {
    case OB_FORMAT_MJPG: {
        std::vector<uint8_t> buffer(data, data + size);
        bgr = cv::imdecode(buffer, cv::IMREAD_COLOR);
        break;
    }
    case OB_FORMAT_RGB: {
        cv::Mat rgb(height, width, CV_8UC3, data);
        cv::cvtColor(rgb, bgr, cv::COLOR_RGB2BGR);
        break;
    }
    case OB_FORMAT_BGR: {
        bgr = cv::Mat(height, width, CV_8UC3, data).clone();
        break;
    }
    case OB_FORMAT_BGRA: {
        cv::Mat bgra(height, width, CV_8UC4, data);
        cv::cvtColor(bgra, bgr, cv::COLOR_BGRA2BGR);
        break;
    }
    case OB_FORMAT_YUYV:
    case OB_FORMAT_YUY2: {
        cv::Mat yuyv(height, width, CV_8UC2, data);
        cv::cvtColor(yuyv, bgr, cv::COLOR_YUV2BGR_YUY2);
        break;
    }
    case OB_FORMAT_UYVY: {
        cv::Mat uyvy(height, width, CV_8UC2, data);
        cv::cvtColor(uyvy, bgr, cv::COLOR_YUV2BGR_UYVY);
        break;
    }
    case OB_FORMAT_NV12: {
        cv::Mat nv12(height + height / 2, width, CV_8UC1, data);
        cv::cvtColor(nv12, bgr, cv::COLOR_YUV2BGR_NV12);
        break;
    }
    case OB_FORMAT_NV21: {
        cv::Mat nv21(height + height / 2, width, CV_8UC1, data);
        cv::cvtColor(nv21, bgr, cv::COLOR_YUV2BGR_NV21);
        break;
    }
    case OB_FORMAT_I420: {
        cv::Mat i420(height + height / 2, width, CV_8UC1, data);
        cv::cvtColor(i420, bgr, cv::COLOR_YUV2BGR_I420);
        break;
    }
    case OB_FORMAT_GRAY: {
        cv::Mat gray(height, width, CV_8UC1, data);
        cv::cvtColor(gray, bgr, cv::COLOR_GRAY2BGR);
        break;
    }
    default:
        throw std::runtime_error("Unsupported frame format: " + formatToString(frame->format()));
    }

    if(bgr.empty()) {
        throw std::runtime_error("Failed to decode color frame");
    }
    return bgr;
}

std::string intrinsicJson(const OBCameraIntrinsic &v, int indent) {
    const std::string pad(indent, ' ');
    std::ostringstream oss;
    oss << "{\n"
        << pad << "  \"fx\": " << v.fx << ",\n"
        << pad << "  \"fy\": " << v.fy << ",\n"
        << pad << "  \"cx\": " << v.cx << ",\n"
        << pad << "  \"cy\": " << v.cy << ",\n"
        << pad << "  \"width\": " << v.width << ",\n"
        << pad << "  \"height\": " << v.height << "\n"
        << pad << "}";
    return oss.str();
}

std::string distortionJson(const OBCameraDistortion &v, int indent) {
    const std::string pad(indent, ' ');
    std::ostringstream oss;
    oss << "{\n"
        << pad << "  \"k1\": " << v.k1 << ", \"k2\": " << v.k2 << ", \"k3\": " << v.k3
        << ", \"k4\": " << v.k4 << ", \"k5\": " << v.k5 << ", \"k6\": " << v.k6 << ",\n"
        << pad << "  \"p1\": " << v.p1 << ", \"p2\": " << v.p2 << "\n"
        << pad << "}";
    return oss.str();
}

std::string transformJson(const OBD2CTransform &v, int indent) {
    const std::string pad(indent, ' ');
    std::ostringstream oss;
    oss << "{\n" << pad << "  \"rot\": [";
    for(int i = 0; i < 9; ++i) {
        if(i > 0) {
            oss << ", ";
        }
        oss << v.rot[i];
    }
    oss << "],\n" << pad << "  \"trans\": [";
    for(int i = 0; i < 3; ++i) {
        if(i > 0) {
            oss << ", ";
        }
        oss << v.trans[i];
    }
    oss << "]\n" << pad << "}";
    return oss.str();
}

std::string cameraParamJson(const OBCameraParam &param, int indent) {
    const std::string pad(indent, ' ');
    std::ostringstream oss;
    oss << "{\n"
        << pad << "  \"rgb_intrinsic\": " << intrinsicJson(param.rgbIntrinsic, indent + 2) << ",\n"
        << pad << "  \"rgb_distortion\": " << distortionJson(param.rgbDistortion, indent + 2) << ",\n"
        << pad << "  \"depth_intrinsic\": " << intrinsicJson(param.depthIntrinsic, indent + 2) << ",\n"
        << pad << "  \"depth_distortion\": " << distortionJson(param.depthDistortion, indent + 2) << ",\n"
        << pad << "  \"depth_to_color_transform\": " << transformJson(param.transform, indent + 2) << ",\n"
        << pad << "  \"is_mirrored\": " << (param.isMirrored ? "true" : "false") << "\n"
        << pad << "}";
    return oss.str();
}

uint64_t frameOffsetUs(uint64_t index, double fps) {
    return static_cast<uint64_t>(std::llround(static_cast<double>(index) * 1000000.0 / fps));
}

std::string secondsText(double seconds) {
    if(seconds < 0.0) {
        seconds = 0.0;
    }
    const int hours = static_cast<int>(seconds / 3600.0);
    const int minutes = static_cast<int>((seconds - hours * 3600) / 60.0);
    const int secs = static_cast<int>(seconds) % 60;
    const int millis = static_cast<int>(std::llround((seconds - std::floor(seconds)) * 1000.0));
    std::ostringstream oss;
    oss << std::setw(2) << std::setfill('0') << hours << ":"
        << std::setw(2) << minutes << ":" << std::setw(2) << secs << "."
        << std::setw(3) << millis;
    return oss.str();
}

class CameraRecorder {
public:
    CameraRecorder(DeviceDescriptor desc, std::shared_ptr<ob::Device> device, AppConfig cfg)
        : desc_(std::move(desc)), device_(std::move(device)), cfg_(std::move(cfg)) {}

    ~CameraRecorder() {
        requestStop_ = true;
        if(worker_.joinable()) {
            worker_.join();
        }
        if(pipelineStarted_) {
            try {
                pipeline_->stop();
            }
            catch(...) {
            }
        }
        if(writerOpened_) {
            writer_.release();
        }
    }

    void prepare(const fs::path &sessionDir, const std::string &sessionName) {
        sessionName_ = sessionName;
        const std::string serialPart = sanitizePathPart(desc_.serial.empty() ? desc_.uid : desc_.serial);
        cameraDir_ = sessionDir / ("camera_" + twoDigits(desc_.listIndex) + "_" + serialPart);
        fs::create_directories(cameraDir_);
        if(cfg_.saveImages) {
            imageDir_ = cameraDir_ / "frames";
            fs::create_directories(imageDir_);
        }

        videoPath_ = cameraDir_ / (sessionName_ + "_camera_" + twoDigits(desc_.listIndex) + "_rgb.mp4");
        metadataPath_ = cameraDir_ / (sessionName_ + "_camera_" + twoDigits(desc_.listIndex) + "_metadata.json");

        pipeline_ = std::make_shared<ob::Pipeline>(device_);
        auto profiles = getColorProfiles(pipeline_);
        auto selected = selectColorProfile(profiles, cfg_);
        selectedProfile_.width = selected->width();
        selectedProfile_.height = selected->height();
        selectedProfile_.fps = selected->fps();
        selectedProfile_.format = selected->format();

        auto sdkConfig = std::make_shared<ob::Config>();
        sdkConfig->enableStream(selected);
        pipeline_->start(sdkConfig);
        pipelineStarted_ = true;

        try {
            cameraParam_ = pipeline_->getCameraParam();
            cameraParamAvailable_ = true;
        }
        catch(const ob::Error &err) {
            cameraParamAvailable_ = false;
            cameraParamError_ = err.getMessage();
        }
        catch(const std::exception &err) {
            cameraParamAvailable_ = false;
            cameraParamError_ = err.what();
        }
        catch(...) {
            cameraParamAvailable_ = false;
            cameraParamError_ = "unknown error";
        }

        const int fourcc = cv::VideoWriter::fourcc('m', 'p', '4', 'v');
        writer_.open(videoPath_.string(), fourcc, cfg_.recordFps,
                     cv::Size(static_cast<int>(selectedProfile_.width), static_cast<int>(selectedProfile_.height)), true);
        if(!writer_.isOpened()) {
            if(pipelineStarted_) {
                try {
                    pipeline_->stop();
                }
                catch(...) {
                }
                pipelineStarted_ = false;
            }
            throw std::runtime_error("Failed to open video writer: " + videoPath_.string());
        }
        writerOpened_ = true;
    }

    void start(uint64_t startEpochMs, Clock::time_point startSteady) {
        startEpochMs_ = startEpochMs;
        startSteady_ = startSteady;
        requestStop_ = false;
        worker_ = std::thread(&CameraRecorder::run, this);
    }

    void stop() {
        requestStop_ = true;
        if(worker_.joinable()) {
            worker_.join();
        }
        if(pipelineStarted_) {
            try {
                pipeline_->stop();
            }
            catch(...) {
            }
            pipelineStarted_ = false;
        }
        if(writerOpened_) {
            writer_.release();
            writerOpened_ = false;
        }
        writeMetadata();
    }

    RecorderStatus status() const {
        std::lock_guard<std::mutex> lock(stateMutex_);
        return status_;
    }

    bool hasError() const {
        std::lock_guard<std::mutex> lock(stateMutex_);
        return !status_.error.empty();
    }

    bool done() const {
        std::lock_guard<std::mutex> lock(stateMutex_);
        return status_.done;
    }

    bool previewFrame(cv::Mat &frame, RecorderStatus &status) const {
        std::lock_guard<std::mutex> lock(stateMutex_);
        status = status_;
        if(latest_.valid && !latest_.bgr.empty()) {
            frame = latest_.bgr.clone();
            return true;
        }
        frame.release();
        return false;
    }

    const DeviceDescriptor &descriptor() const {
        return desc_;
    }

    const SelectedProfile &selectedProfile() const {
        return selectedProfile_;
    }

    const fs::path &cameraDir() const {
        return cameraDir_;
    }

    const fs::path &videoPath() const {
        return videoPath_;
    }

    const fs::path &metadataPath() const {
        return metadataPath_;
    }

private:
    static std::string twoDigits(uint32_t value) {
        std::ostringstream oss;
        oss << std::setw(2) << std::setfill('0') << value;
        return oss.str();
    }

    void run() {
        uint64_t nextOutputIndex = 0;
        const uint64_t totalFrames = cfg_.durationSec > 0
                                         ? static_cast<uint64_t>(std::llround(cfg_.durationSec * cfg_.recordFps))
                                         : std::numeric_limits<uint64_t>::max();
        uint64_t lastEmittedSourceIndex = std::numeric_limits<uint64_t>::max();

        try {
            while(!requestStop_) {
                auto nowSteady = Clock::now();
                while(nowSteady >= startSteady_ && nextOutputIndex < totalFrames && !requestStop_) {
                    const auto due = startSteady_ + std::chrono::microseconds(frameOffsetUs(nextOutputIndex, cfg_.recordFps));
                    if(nowSteady < due) {
                        break;
                    }
                    emitFrame(nextOutputIndex, lastEmittedSourceIndex);
                    ++nextOutputIndex;
                    nowSteady = Clock::now();
                }

                if(nextOutputIndex >= totalFrames) {
                    const auto endSteady = startSteady_ + std::chrono::microseconds(
                                                               static_cast<int64_t>(std::llround(cfg_.durationSec * 1000000.0)));
                    while(!requestStop_ && Clock::now() < endSteady) {
                        std::this_thread::sleep_for(std::chrono::milliseconds(5));
                    }
                    break;
                }

                auto frameSet = pipeline_->waitForFrames(5);
                if(frameSet && frameSet->colorFrame()) {
                    auto color = frameSet->colorFrame();
                    cv::Mat bgr = decodeColorFrame(color);
                    LatestFrame latest;
                    latest.bgr = bgr;
                    latest.sourceHostEpochMs = nowEpochMs();
                    latest.sdkSystemTimestamp = color->systemTimeStamp();
                    latest.deviceTimestampUs = color->timeStampUs();
                    latest.sourceFrameIndex = color->index();
                    latest.valid = true;
                    updateLatest(latest);
                }
            }
        }
        catch(const ob::Error &err) {
            setError(err.getMessage());
        }
        catch(const std::exception &err) {
            setError(err.what());
        }
        catch(...) {
            setError("unknown recorder error");
        }

        std::lock_guard<std::mutex> lock(stateMutex_);
        status_.done = true;
    }

    void updateLatest(const LatestFrame &latest) {
        std::lock_guard<std::mutex> lock(stateMutex_);
        latest_ = latest;
        ++status_.sourceFrames;
        sourceTimes_.push_back(latest.sourceHostEpochMs);
        const uint64_t cutoff = latest.sourceHostEpochMs > 2000 ? latest.sourceHostEpochMs - 2000 : 0;
        while(sourceTimes_.size() > 2 && sourceTimes_.front() < cutoff) {
            sourceTimes_.pop_front();
        }
        if(sourceTimes_.size() >= 2) {
            const double span = static_cast<double>(sourceTimes_.back() - sourceTimes_.front()) / 1000.0;
            status_.sourceFps = span > 0.0 ? static_cast<double>(sourceTimes_.size() - 1) / span : 0.0;
        }
    }

    void emitFrame(uint64_t frameIndex, uint64_t &lastEmittedSourceIndex) {
        LatestFrame local;
        {
            std::lock_guard<std::mutex> lock(stateMutex_);
            local = latest_;
            if(local.valid && !local.bgr.empty()) {
                local.bgr = local.bgr.clone();
            }
        }

        bool placeholder = false;
        if(!local.valid || local.bgr.empty()) {
            placeholder = true;
            local.bgr = cv::Mat::zeros(static_cast<int>(selectedProfile_.height),
                                       static_cast<int>(selectedProfile_.width), CV_8UC3);
        }
        if(local.bgr.cols != static_cast<int>(selectedProfile_.width) ||
           local.bgr.rows != static_cast<int>(selectedProfile_.height)) {
            cv::resize(local.bgr, local.bgr, cv::Size(static_cast<int>(selectedProfile_.width),
                                                      static_cast<int>(selectedProfile_.height)));
        }

        const bool duplicated = !placeholder && local.sourceFrameIndex == lastEmittedSourceIndex;
        if(!placeholder) {
            lastEmittedSourceIndex = local.sourceFrameIndex;
        }

        writer_.write(local.bgr);

        if(cfg_.saveImages) {
            std::ostringstream name;
            name << "frame_" << std::setw(8) << std::setfill('0') << frameIndex << ".jpg";
            cv::imwrite((imageDir_ / name.str()).string(), local.bgr);
        }

        const uint64_t emitMs = nowEpochMs();
        const uint64_t ptsUs = frameOffsetUs(frameIndex, cfg_.recordFps);
        const uint64_t plannedMs = startEpochMs_ + ptsUs / 1000;
        FrameRecord record;
        record.frameIndex = frameIndex;
        record.videoPtsSec = static_cast<double>(ptsUs) / 1000000.0;
        record.plannedEpochMs = plannedMs;
        record.emitEpochMs = emitMs;
        record.emitLagMs = static_cast<int64_t>(emitMs) - static_cast<int64_t>(plannedMs);
        record.sourceHostEpochMs = local.sourceHostEpochMs;
        record.sdkSystemTimestamp = local.sdkSystemTimestamp;
        record.deviceTimestampUs = local.deviceTimestampUs;
        record.sourceFrameIndex = local.sourceFrameIndex;
        record.duplicated = duplicated;
        record.placeholder = placeholder;

        {
            std::lock_guard<std::mutex> lock(stateMutex_);
            records_.push_back(record);
            ++status_.outputFrames;
            if(duplicated) {
                ++status_.duplicateFrames;
            }
            if(placeholder) {
                ++status_.placeholderFrames;
            }
            const double wallElapsed = static_cast<double>(emitMs - startEpochMs_) / 1000.0;
            status_.outputFps = wallElapsed > 0.0 ? static_cast<double>(status_.outputFrames) / wallElapsed : cfg_.recordFps;
            const double videoElapsedMs = static_cast<double>(status_.outputFrames) * 1000.0 / cfg_.recordFps;
            status_.driftMs = videoElapsedMs - wallElapsed * 1000.0;
        }
    }

    void setError(const std::string &message) {
        std::lock_guard<std::mutex> lock(stateMutex_);
        status_.error = message;
    }

    void writeMetadata() const {
        std::vector<FrameRecord> records;
        RecorderStatus status;
        {
            std::lock_guard<std::mutex> lock(stateMutex_);
            records = records_;
            status = status_;
        }

        std::ofstream out(metadataPath_, std::ios::binary);
        out << std::fixed << std::setprecision(6);
        out << "{\n";
        out << "  \"schema\": \"orbbec_multi_rgb_cpp_metadata_v1\",\n";
        out << "  \"device\": {\n";
        out << "    \"list_index\": " << desc_.listIndex << ",\n";
        out << "    \"name\": \"" << jsonEscape(desc_.name) << "\",\n";
        out << "    \"serial\": \"" << jsonEscape(desc_.serial) << "\",\n";
        out << "    \"uid\": \"" << jsonEscape(desc_.uid) << "\",\n";
        out << "    \"vid\": " << desc_.vid << ",\n";
        out << "    \"pid\": " << desc_.pid << "\n";
        out << "  },\n";
        out << "  \"selected_profile\": {\n";
        out << "    \"width\": " << selectedProfile_.width << ",\n";
        out << "    \"height\": " << selectedProfile_.height << ",\n";
        out << "    \"camera_fps\": " << selectedProfile_.fps << ",\n";
        out << "    \"format\": \"" << formatToString(selectedProfile_.format) << "\"\n";
        out << "  },\n";
        out << "  \"recording\": {\n";
        out << "    \"record_fps\": " << cfg_.recordFps << ",\n";
        out << "    \"duration_sec_requested\": " << cfg_.durationSec << ",\n";
        out << "    \"start_epoch_ms\": " << startEpochMs_ << ",\n";
        out << "    \"start_utc\": \"" << formatUtc(startEpochMs_) << "\",\n";
        out << "    \"video_path\": \"" << jsonEscape(videoPath_.string()) << "\",\n";
        out << "    \"frame_count\": " << records.size() << ",\n";
        out << "    \"video_duration_sec\": " << (cfg_.recordFps > 0.0 ? records.size() / cfg_.recordFps : 0.0) << ",\n";
        out << "    \"source_frames_seen\": " << status.sourceFrames << ",\n";
        out << "    \"duplicate_frames\": " << status.duplicateFrames << ",\n";
        out << "    \"placeholder_frames\": " << status.placeholderFrames << ",\n";
        out << "    \"final_source_fps_estimate\": " << status.sourceFps << ",\n";
        out << "    \"final_output_fps_estimate\": " << status.outputFps << ",\n";
        out << "    \"final_drift_ms\": " << status.driftMs << ",\n";
        out << "    \"error\": \"" << jsonEscape(status.error) << "\"\n";
        out << "  },\n";
        out << "  \"camera_param\": ";
        if(cameraParamAvailable_) {
            out << cameraParamJson(cameraParam_, 2) << ",\n";
        }
        else {
            out << "null,\n";
        }
        out << "  \"camera_param_error\": \"" << jsonEscape(cameraParamError_) << "\",\n";
        out << "  \"frames\": [\n";
        for(size_t i = 0; i < records.size(); ++i) {
            const auto &r = records[i];
            out << "    {"
                << "\"frame_index\": " << r.frameIndex << ", "
                << "\"video_pts_sec\": " << r.videoPtsSec << ", "
                << "\"planned_epoch_ms\": " << r.plannedEpochMs << ", "
                << "\"planned_utc\": \"" << formatUtc(r.plannedEpochMs) << "\", "
                << "\"emit_epoch_ms\": " << r.emitEpochMs << ", "
                << "\"emit_utc\": \"" << formatUtc(r.emitEpochMs) << "\", "
                << "\"emit_lag_ms\": " << r.emitLagMs << ", "
                << "\"source_host_epoch_ms\": " << r.sourceHostEpochMs << ", "
                << "\"source_host_utc\": \"" << (r.sourceHostEpochMs ? formatUtc(r.sourceHostEpochMs) : "") << "\", "
                << "\"sdk_system_timestamp\": " << r.sdkSystemTimestamp << ", "
                << "\"device_timestamp_us\": " << r.deviceTimestampUs << ", "
                << "\"source_frame_index\": " << r.sourceFrameIndex << ", "
                << "\"duplicated\": " << (r.duplicated ? "true" : "false") << ", "
                << "\"placeholder\": " << (r.placeholder ? "true" : "false")
                << "}";
            if(i + 1 != records.size()) {
                out << ",";
            }
            out << "\n";
        }
        out << "  ]\n";
        out << "}\n";
    }

    DeviceDescriptor desc_;
    std::shared_ptr<ob::Device> device_;
    AppConfig cfg_;
    std::shared_ptr<ob::Pipeline> pipeline_;
    bool pipelineStarted_ = false;
    cv::VideoWriter writer_;
    bool writerOpened_ = false;
    std::thread worker_;
    std::atomic<bool> requestStop_{false};

    std::string sessionName_;
    fs::path cameraDir_;
    fs::path imageDir_;
    fs::path videoPath_;
    fs::path metadataPath_;
    SelectedProfile selectedProfile_;
    OBCameraParam cameraParam_{};
    bool cameraParamAvailable_ = false;
    std::string cameraParamError_;

    uint64_t startEpochMs_ = 0;
    Clock::time_point startSteady_;

    mutable std::mutex stateMutex_;
    LatestFrame latest_;
    RecorderStatus status_;
    std::deque<uint64_t> sourceTimes_;
    std::vector<FrameRecord> records_;
};

void listDevices() {
    ob::Context ctx;
    auto deviceList = ctx.queryDeviceList();
    const uint32_t count = deviceList->deviceCount();
    std::cout << "Found " << count << " Orbbec device(s).\n";
    for(uint32_t i = 0; i < count; ++i) {
        DeviceDescriptor desc;
        desc.listIndex = i;
        desc.name = deviceList->name(i) ? deviceList->name(i) : "";
        desc.serial = deviceList->serialNumber(i) ? deviceList->serialNumber(i) : "";
        desc.uid = deviceList->uid(i) ? deviceList->uid(i) : "";
        desc.vid = deviceList->vid(i);
        desc.pid = deviceList->pid(i);
        std::cout << "\n[" << i << "] " << desc.name << "\n"
                  << "    serial: " << desc.serial << "\n"
                  << "    uid: " << desc.uid << "\n"
                  << "    vid: " << desc.vid << " pid: " << desc.pid << "\n";
        try {
            auto device = deviceList->getDevice(i);
            auto pipeline = std::make_shared<ob::Pipeline>(device);
            auto profiles = getColorProfiles(pipeline);
            std::cout << "    color profiles:\n" << profileListText(profiles);
        }
        catch(const ob::Error &err) {
            std::cout << "    failed to query profiles: " << err.getMessage() << "\n";
        }
        catch(const std::exception &err) {
            std::cout << "    failed to query profiles: " << err.what() << "\n";
        }
    }
}

void drawPreview(const CameraRecorder &recorder, uint64_t startEpochMs) {
    cv::Mat frame;
    RecorderStatus status;
    const bool hasFrame = recorder.previewFrame(frame, status);
    const auto profile = recorder.selectedProfile();
    if(!hasFrame || frame.empty()) {
        frame = cv::Mat::zeros(static_cast<int>(profile.height), static_cast<int>(profile.width), CV_8UC3);
    }
    if(frame.cols > 960) {
        const double scale = 960.0 / static_cast<double>(frame.cols);
        cv::resize(frame, frame, cv::Size(), scale, scale);
    }

    const double elapsed = static_cast<double>(nowEpochMs() > startEpochMs ? nowEpochMs() - startEpochMs : 0) / 1000.0;
    std::ostringstream line1;
    line1 << "cam " << recorder.descriptor().listIndex << "  " << secondsText(elapsed);
    std::ostringstream line2;
    line2 << std::fixed << std::setprecision(2)
          << "src " << status.sourceFps << " fps  out " << status.outputFps
          << " fps  drift " << status.driftMs << " ms";
    if(!status.error.empty()) {
        line2 << "  ERROR";
    }

    cv::rectangle(frame, cv::Point(0, 0), cv::Point(frame.cols, 62), cv::Scalar(0, 0, 0), cv::FILLED);
    cv::putText(frame, line1.str(), cv::Point(12, 24), cv::FONT_HERSHEY_SIMPLEX, 0.65,
                cv::Scalar(255, 255, 255), 2, cv::LINE_AA);
    cv::putText(frame, line2.str(), cv::Point(12, 51), cv::FONT_HERSHEY_SIMPLEX, 0.55,
                cv::Scalar(180, 255, 180), 1, cv::LINE_AA);

    std::ostringstream title;
    title << "Orbbec camera " << recorder.descriptor().listIndex;
    cv::imshow(title.str(), frame);
}

void writeSessionJson(const fs::path &path, const AppConfig &cfg, const std::string &sessionName,
                      uint64_t startEpochMs, const std::vector<std::unique_ptr<CameraRecorder>> &recorders,
                      bool completed) {
    std::ofstream out(path, std::ios::binary);
    out << std::fixed << std::setprecision(6);
    out << "{\n";
    out << "  \"schema\": \"orbbec_multi_rgb_cpp_session_v1\",\n";
    out << "  \"session_name\": \"" << jsonEscape(sessionName) << "\",\n";
    out << "  \"start_epoch_ms\": " << startEpochMs << ",\n";
    out << "  \"start_utc\": \"" << formatUtc(startEpochMs) << "\",\n";
    out << "  \"completed\": " << (completed ? "true" : "false") << ",\n";
    out << "  \"config\": {\n";
    out << "    \"width\": " << cfg.width << ",\n";
    out << "    \"height\": " << cfg.height << ",\n";
    out << "    \"camera_fps\": " << cfg.cameraFps << ",\n";
    out << "    \"record_fps\": " << cfg.recordFps << ",\n";
    out << "    \"duration_sec\": " << cfg.durationSec << ",\n";
    out << "    \"requested_format\": \"" << formatToString(cfg.requestedFormat) << "\",\n";
    out << "    \"save_images\": " << (cfg.saveImages ? "true" : "false") << "\n";
    out << "  },\n";
    out << "  \"cameras\": [\n";
    for(size_t i = 0; i < recorders.size(); ++i) {
        const auto &rec = recorders[i];
        const auto status = rec->status();
        const auto profile = rec->selectedProfile();
        out << "    {\n";
        out << "      \"list_index\": " << rec->descriptor().listIndex << ",\n";
        out << "      \"name\": \"" << jsonEscape(rec->descriptor().name) << "\",\n";
        out << "      \"serial\": \"" << jsonEscape(rec->descriptor().serial) << "\",\n";
        out << "      \"uid\": \"" << jsonEscape(rec->descriptor().uid) << "\",\n";
        out << "      \"profile\": {\"width\": " << profile.width << ", \"height\": " << profile.height
            << ", \"camera_fps\": " << profile.fps << ", \"format\": \"" << formatToString(profile.format) << "\"},\n";
        out << "      \"camera_dir\": \"" << jsonEscape(rec->cameraDir().string()) << "\",\n";
        out << "      \"video_path\": \"" << jsonEscape(rec->videoPath().string()) << "\",\n";
        out << "      \"metadata_path\": \"" << jsonEscape(rec->metadataPath().string()) << "\",\n";
        out << "      \"output_frames\": " << status.outputFrames << ",\n";
        out << "      \"source_frames\": " << status.sourceFrames << ",\n";
        out << "      \"duplicate_frames\": " << status.duplicateFrames << ",\n";
        out << "      \"placeholder_frames\": " << status.placeholderFrames << ",\n";
        out << "      \"error\": \"" << jsonEscape(status.error) << "\"\n";
        out << "    }";
        if(i + 1 != recorders.size()) {
            out << ",";
        }
        out << "\n";
    }
    out << "  ]\n";
    out << "}\n";
}

int runRecorder(int argc, char **argv) {
    AppConfig cfg = parseConfig(argc, argv);
    const uint64_t createMs = nowEpochMs();
    const std::string sessionName = sanitizePathPart(cfg.prefix) + "_" + formatLocalForPath(createMs);
    const fs::path sessionDir = cfg.outputRoot / sessionName;
    fs::create_directories(sessionDir);

    ob::Context ctx;
    auto deviceList = ctx.queryDeviceList();
    const uint32_t deviceCount = deviceList->deviceCount();
    if(deviceCount == 0) {
        throw std::runtime_error("No Orbbec device found");
    }
    const uint32_t selectedCount = cfg.maxCameras > 0
                                       ? std::min<uint32_t>(deviceCount, static_cast<uint32_t>(cfg.maxCameras))
                                       : deviceCount;
    std::vector<std::unique_ptr<CameraRecorder>> recorders;
    recorders.reserve(selectedCount);

    for(uint32_t i = 0; i < selectedCount; ++i) {
        DeviceDescriptor desc;
        desc.listIndex = i;
        desc.name = deviceList->name(i) ? deviceList->name(i) : "";
        desc.serial = deviceList->serialNumber(i) ? deviceList->serialNumber(i) : "";
        desc.uid = deviceList->uid(i) ? deviceList->uid(i) : "";
        desc.vid = deviceList->vid(i);
        desc.pid = deviceList->pid(i);
        auto device = deviceList->getDevice(i);
        auto recorder = std::make_unique<CameraRecorder>(desc, device, cfg);
        recorder->prepare(sessionDir, sessionName);
        const auto profile = recorder->selectedProfile();
        std::cout << "Prepared camera " << i << " serial=" << desc.serial
                  << " profile=" << profile.width << "x" << profile.height
                  << " " << profile.fps << "fps " << formatToString(profile.format) << "\n";
        recorders.push_back(std::move(recorder));
    }

    uint64_t startEpochMs = cfg.startAtEpochMs;
    if(startEpochMs == 0) {
        startEpochMs = nowEpochMs() + static_cast<uint64_t>(std::max(cfg.delayMs, 0));
    }
    const uint64_t currentMs = nowEpochMs();
    if(startEpochMs <= currentMs) {
        throw std::runtime_error("--start-at-ms is in the past or too close. Choose a future epoch millisecond value.");
    }
    const auto startSteady = Clock::now() + std::chrono::milliseconds(static_cast<int64_t>(startEpochMs - currentMs));

    const fs::path sessionJson = sessionDir / "session.json";
    writeSessionJson(sessionJson, cfg, sessionName, startEpochMs, recorders, false);

    std::cout << "Session: " << sessionDir.string() << "\n";
    std::cout << "Scheduled start: " << startEpochMs << " (" << formatUtc(startEpochMs) << ")\n";
    std::cout << "Record FPS: " << cfg.recordFps << " duration_sec=" << cfg.durationSec << "\n";

    for(auto &recorder : recorders) {
        recorder->start(startEpochMs, startSteady);
    }

    std::atomic<bool> stopRequested{false};
    std::thread inputThread;
    if(cfg.durationSec == 0) {
        std::cout << "Press ENTER in this console or q/ESC in preview to stop.\n";
        inputThread = std::thread([&stopRequested]() {
            std::cin.get();
            stopRequested = true;
        });
        inputThread.detach();
    }

    while(!stopRequested) {
        bool allDone = true;
        bool anyError = false;
        for(const auto &recorder : recorders) {
            allDone = allDone && recorder->done();
            anyError = anyError || recorder->hasError();
        }
        if(anyError || allDone) {
            break;
        }

        if(cfg.preview) {
            for(const auto &recorder : recorders) {
                drawPreview(*recorder, startEpochMs);
            }
            const int key = cv::waitKey(20);
            if(key == 27 || key == 'q' || key == 'Q') {
                stopRequested = true;
            }
        }
        else {
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
        }
    }

    for(auto &recorder : recorders) {
        recorder->stop();
    }
    if(cfg.preview) {
        cv::destroyAllWindows();
    }
    writeSessionJson(sessionJson, cfg, sessionName, startEpochMs, recorders, true);

    std::cout << "Completed. Session metadata: " << sessionJson.string() << "\n";
    for(const auto &recorder : recorders) {
        const auto status = recorder->status();
        std::cout << "Camera " << recorder->descriptor().listIndex
                  << " video=" << recorder->videoPath().string()
                  << " frames=" << status.outputFrames
                  << " duplicates=" << status.duplicateFrames
                  << " placeholders=" << status.placeholderFrames;
        if(!status.error.empty()) {
            std::cout << " error=" << status.error;
        }
        std::cout << "\n";
    }
    return 0;
}

int main(int argc, char **argv) {
    try {
        if(hasArg(argc, argv, "--help") || hasArg(argc, argv, "-h")) {
            std::cout << usageText();
            return 0;
        }
        if(hasArg(argc, argv, "--list")) {
            listDevices();
            return 0;
        }
        return runRecorder(argc, argv);
    }
    catch(const ob::Error &err) {
        std::cerr << "Orbbec SDK error: " << err.getMessage() << "\n";
        return 2;
    }
    catch(const std::exception &err) {
        std::cerr << "Error: " << err.what() << "\n";
        return 1;
    }
}
