// Native C++17 YOLO ONNX Runtime worker for Loona (aarch64 Linux glibc 2.28 & macOS).
// Supports both COCO-80 models and custom floor-object models via --labels <file.labels.txt>
// (auto-loads <model_stem>.labels.txt when present next to <model>.onnx).
// Zero external build dependencies beyond onnxruntime_c_api.h + libonnxruntime.so;
// decodes JPEG frames directly via dlopen("libturbojpeg.so.0") (ships in Loona /lib/) with PPM P6 fallback.
//
// Modes:
//   1. CLI / Benchmark:
//      yolo_worker --model loona_floor_320.onnx [--labels loona_floor_320.labels.txt] --image snap.jpg [--threads 2] [--conf 0.35] [--repeat 5]
//   2. Persistent NDJSON daemon (stdin -> stdout):
//      yolo_worker --model loona_floor_320.onnx [--labels ...] --threads 2 --serve
//      Req: {"id":1,"image":"/tmp/loona_obj_scan.jpg","conf":0.38,"iou":0.45,"max_det":12}
//      Req: {"id":2,"cmd":"ping"}
//      Req: {"id":3,"cmd":"quit"}

#include "onnxruntime_c_api.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <fstream>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#ifdef __APPLE__
#include <mach/mach.h>
#endif

static const OrtApi* g_ort = nullptr;

static void check_ort(OrtStatus* status, const char* ctx) {
    if (status != nullptr) {
        std::string msg = g_ort->GetErrorMessage(status);
        g_ort->ReleaseStatus(status);
        throw std::runtime_error(std::string(ctx) + ": " + msg);
    }
}

static double now_ms() {
    using clk = std::chrono::steady_clock;
    return std::chrono::duration<double, std::milli>(clk::now().time_since_epoch()).count();
}

static double get_rss_mb() {
#ifdef __APPLE__
    mach_task_basic_info info;
    mach_msg_type_number_t count = MACH_TASK_BASIC_INFO_COUNT;
    if (task_info(mach_task_self(), MACH_TASK_BASIC_INFO,
                  reinterpret_cast<task_info_t>(&info), &count) == KERN_SUCCESS) {
        return static_cast<double>(info.resident_size) / (1024.0 * 1024.0);
    }
    return 0.0;
#else
    std::ifstream f("/proc/self/status");
    std::string line;
    while (std::getline(f, line)) {
        if (line.rfind("VmRSS:", 0) == 0) {
            std::istringstream iss(line.substr(6));
            double kb = 0.0;
            iss >> kb;
            return kb / 1024.0;
        }
    }
    return 0.0;
#endif
}

// Canonical 80 COCO class names (exact Ultralytics / COCO index order 0..79)
static const char* const kCoco80Names[80] = {
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck",
    "boat", "traffic light", "fire hydrant", "stop sign", "parking meter", "bench",
    "bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra",
    "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
    "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove",
    "skateboard", "surfboard", "tennis racket", "bottle", "wine glass", "cup",
    "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange",
    "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch",
    "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse",
    "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier",
    "toothbrush"
};

// ============================================================================
// Minimal JSON helpers (zero external deps)
// ============================================================================

static std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", c);
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    return out;
}

static bool json_get_string(const std::string& j, const std::string& key, std::string& out) {
    const std::string pat = "\"" + key + "\"";
    size_t pos = j.find(pat);
    if (pos == std::string::npos) return false;
    pos = j.find(':', pos + pat.size());
    if (pos == std::string::npos) return false;
    ++pos;
    while (pos < j.size() && (j[pos] == ' ' || j[pos] == '\t')) ++pos;
    if (pos >= j.size() || j[pos] != '"') return false;
    ++pos;
    std::string res;
    while (pos < j.size()) {
        char c = j[pos++];
        if (c == '"') {
            out = res;
            return true;
        }
        if (c == '\\' && pos < j.size()) {
            char e = j[pos++];
            switch (e) {
                case '"': res.push_back('"'); break;
                case '\\': res.push_back('\\'); break;
                case '/': res.push_back('/'); break;
                case 'n': res.push_back('\n'); break;
                case 'r': res.push_back('\r'); break;
                case 't': res.push_back('\t'); break;
                default: res.push_back(e); break;
            }
        } else {
            res.push_back(c);
        }
    }
    return false;
}

static bool json_get_double(const std::string& j, const std::string& key, double& out) {
    const std::string pat = "\"" + key + "\"";
    size_t pos = j.find(pat);
    if (pos == std::string::npos) return false;
    pos = j.find(':', pos + pat.size());
    if (pos == std::string::npos) return false;
    ++pos;
    while (pos < j.size() && (j[pos] == ' ' || j[pos] == '\t')) ++pos;
    if (pos >= j.size()) return false;
    char* endp = nullptr;
    const double v = std::strtod(j.c_str() + pos, &endp);
    if (endp == j.c_str() + pos) return false;
    out = v;
    return true;
}

// ============================================================================
// Dynamic libturbojpeg loader + PPM P6 fallback
// ============================================================================

struct TurboJpegLoader {
    using tjInitDecompressFn = void* (*)();
    using tjDecompressHeader2Fn = int (*)(void*, unsigned char*, unsigned long, int*, int*, int*);
    using tjDecompress2Fn = int (*)(void*, const unsigned char*, unsigned long,
                                    unsigned char*, int, int, int, int, int);
    using tjDestroyFn = int (*)(void*);

    void* handle = nullptr;
    tjInitDecompressFn init_dec = nullptr;
    tjDecompressHeader2Fn dec_hdr2 = nullptr;
    tjDecompress2Fn dec2 = nullptr;
    tjDestroyFn destroy = nullptr;

    TurboJpegLoader() {
        static const char* const kPaths[] = {
            "/lib/libturbojpeg.so.0",
            "/usr/lib/libturbojpeg.so.0",
            "libturbojpeg.so.0",
            "libturbojpeg.so",
            "/opt/homebrew/lib/libturbojpeg.dylib",
            "/usr/local/lib/libturbojpeg.dylib",
            "libturbojpeg.dylib",
        };
        for (const char* p : kPaths) {
            void* h = ::dlopen(p, RTLD_LAZY | RTLD_LOCAL);
            if (!h) continue;
            auto f1 = reinterpret_cast<tjInitDecompressFn>(::dlsym(h, "tjInitDecompress"));
            auto f2 = reinterpret_cast<tjDecompressHeader2Fn>(::dlsym(h, "tjDecompressHeader2"));
            auto f3 = reinterpret_cast<tjDecompress2Fn>(::dlsym(h, "tjDecompress2"));
            auto f4 = reinterpret_cast<tjDestroyFn>(::dlsym(h, "tjDestroy"));
            if (f1 && f2 && f3 && f4) {
                handle = h;
                init_dec = f1;
                dec_hdr2 = f2;
                dec2 = f3;
                destroy = f4;
                break;
            }
            ::dlclose(h);
        }
    }

    ~TurboJpegLoader() {
        if (handle) ::dlclose(handle);
    }

    bool decode_jpeg(const std::vector<uint8_t>& buf,
                     std::vector<uint8_t>& rgb_out,
                     int& w_out, int& h_out,
                     int target_size,
                     std::string& err) const {
        if (!init_dec || buf.size() < 4) {
            err = "libturbojpeg_unavailable";
            return false;
        }
        void* tj = init_dec();
        if (!tj) {
            err = "tjInitDecompress_failed";
            return false;
        }
        int w = 0, h = 0, subsamp = 0;
        int rc = dec_hdr2(tj, const_cast<unsigned char*>(buf.data()),
                          static_cast<unsigned long>(buf.size()), &w, &h, &subsamp);
        if (rc != 0 || w <= 0 || h <= 0 || w > 8192 || h > 8192) {
            destroy(tj);
            err = "invalid_jpeg_header";
            return false;
        }
        // Use fast DCT 1/2 or 1/4 prescaling when source image is much larger than target
        int dw = w;
        int dh = h;
        const int max_dim = std::max(w, h);
        if (target_size > 0 && max_dim >= target_size * 4) {
            dw = (w + 3) / 4;
            dh = (h + 3) / 4;
        } else if (target_size > 0 && max_dim >= target_size * 2) {
            dw = (w + 1) / 2;
            dh = (h + 1) / 2;
        }
        rgb_out.resize(static_cast<size_t>(dw) * static_cast<size_t>(dh) * 3U);
        // TJPF_RGB = 0, TJFLAG_FASTDCT = 2048
        rc = dec2(tj, buf.data(), static_cast<unsigned long>(buf.size()),
                  rgb_out.data(), dw, 0, dh, 0, 2048);
        destroy(tj);
        if (rc != 0) {
            err = "tjDecompress2_failed";
            return false;
        }
        w_out = dw;
        h_out = dh;
        return true;
    }
};

static bool decode_ppm_p6(const std::vector<uint8_t>& buf,
                          std::vector<uint8_t>& rgb_out,
                          int& w_out, int& h_out,
                          std::string& err) {
    if (buf.size() < 12 || buf[0] != 'P' || buf[1] != '6') {
        err = "not_ppm_p6";
        return false;
    }
    size_t idx = 2;
    auto skip_ws = [&]() {
        while (idx < buf.size()) {
            if (buf[idx] == '#') {
                while (idx < buf.size() && buf[idx] != '\n') ++idx;
            } else if (buf[idx] == ' ' || buf[idx] == '\t' || buf[idx] == '\r' || buf[idx] == '\n') {
                ++idx;
            } else {
                break;
            }
        }
    };
    int vals[3] = {0, 0, 0};
    for (int k = 0; k < 3; ++k) {
        skip_ws();
        size_t s = idx;
        while (idx < buf.size() && buf[idx] >= '0' && buf[idx] <= '9') ++idx;
        if (idx == s) { err = "bad_ppm_header"; return false; }
        vals[k] = std::atoi(std::string(reinterpret_cast<const char*>(buf.data() + s), idx - s).c_str());
    }
    if (idx < buf.size() && (buf[idx] == ' ' || buf[idx] == '\t' || buf[idx] == '\r' || buf[idx] == '\n')) ++idx;
    if (vals[0] <= 0 || vals[1] <= 0 || vals[2] != 255) { err = "bad_ppm_dims"; return false; }
    const size_t need = static_cast<size_t>(vals[0]) * static_cast<size_t>(vals[1]) * 3U;
    if (buf.size() - idx < need) { err = "truncated_ppm"; return false; }
    rgb_out.assign(buf.begin() + static_cast<std::ptrdiff_t>(idx),
                   buf.begin() + static_cast<std::ptrdiff_t>(idx + need));
    w_out = vals[0];
    h_out = vals[1];
    return true;
}

static bool load_image_rgb(const std::string& path,
                           const TurboJpegLoader& tj,
                           int target_size,
                           std::vector<uint8_t>& rgb_out,
                           int& w_out, int& h_out,
                           std::string& err) {
    std::ifstream ifs(path, std::ios::binary | std::ios::ate);
    if (!ifs) {
        err = "cannot_open_image";
        return false;
    }
    const std::streamsize sz = ifs.tellg();
    if (sz <= 16 || sz > 24 * 1024 * 1024) {
        err = "invalid_image_size";
        return false;
    }
    ifs.seekg(0, std::ios::beg);
    std::vector<uint8_t> raw(static_cast<size_t>(sz));
    if (!ifs.read(reinterpret_cast<char*>(raw.data()), sz)) {
        err = "read_image_failed";
        return false;
    }
    if (raw.size() >= 2 && raw[0] == 'P' && raw[1] == '6') {
        return decode_ppm_p6(raw, rgb_out, w_out, h_out, err);
    }
    return tj.decode_jpeg(raw, rgb_out, w_out, h_out, target_size, err);
}

// ============================================================================
// Detection + Letterbox + NMS
// ============================================================================

struct Detection {
    int cls_id = 0;
    float conf = 0.0f;
    float x1 = 0.0f; // normalized 0..1
    float y1 = 0.0f;
    float x2 = 0.0f;
    float y2 = 0.0f;
};

static float box_iou(const Detection& a, const Detection& b) {
    const float ix1 = std::max(a.x1, b.x1);
    const float iy1 = std::max(a.y1, b.y1);
    const float ix2 = std::min(a.x2, b.x2);
    const float iy2 = std::min(a.y2, b.y2);
    const float iw = std::max(0.0f, ix2 - ix1);
    const float ih = std::max(0.0f, iy2 - iy1);
    const float inter = iw * ih;
    if (inter <= 0.0f) return 0.0f;
    const float area_a = std::max(0.0f, a.x2 - a.x1) * std::max(0.0f, a.y2 - a.y1);
    const float area_b = std::max(0.0f, b.x2 - b.x1) * std::max(0.0f, b.y2 - b.y1);
    const float uni = area_a + area_b - inter;
    return (uni > 1e-6f) ? (inter / uni) : 0.0f;
}

static std::string trim_ascii(const std::string& s) {
    size_t a = 0;
    while (a < s.size() && (s[a] == ' ' || s[a] == '\t' || s[a] == '\r' || s[a] == '\n')) ++a;
    size_t b = s.size();
    while (b > a && (s[b - 1] == ' ' || s[b - 1] == '\t' || s[b - 1] == '\r' || s[b - 1] == '\n')) --b;
    return s.substr(a, b - a);
}

static bool load_labels_file(const std::string& path, std::vector<std::string>& out) {
    std::ifstream ifs(path);
    if (!ifs) return false;
    std::vector<std::string> names;
    std::string line;
    while (std::getline(ifs, line)) {
        std::string t = trim_ascii(line);
        if (!t.empty()) names.push_back(t);
    }
    if (names.empty()) return false;
    out = std::move(names);
    return true;
}

static std::vector<std::string> resolve_labels(const std::string& model_path,
                                               const std::string& explicit_labels_path,
                                               std::string& loaded_from) {
    std::vector<std::string> names;
    if (!explicit_labels_path.empty()) {
        if (!load_labels_file(explicit_labels_path, names)) {
            throw std::runtime_error("Cannot load labels file: " + explicit_labels_path);
        }
        loaded_from = explicit_labels_path;
        return names;
    }
    // Auto-discover sidecar labels file: <stem>.labels.txt or <model>.labels.txt
    std::vector<std::string> candidates;
    if (model_path.size() > 5 && model_path.substr(model_path.size() - 5) == ".onnx") {
        candidates.push_back(model_path.substr(0, model_path.size() - 5) + ".labels.txt");
    }
    candidates.push_back(model_path + ".labels.txt");
    for (const auto& cand : candidates) {
        if (load_labels_file(cand, names)) {
            loaded_from = cand;
            return names;
        }
    }
    // Default backwards-compatible COCO-80 class list
    names.reserve(80);
    for (int i = 0; i < 80; ++i) names.emplace_back(kCoco80Names[i]);
    loaded_from = "builtin:coco80";
    return names;
}

class YoloOnnxDetector {
public:
    YoloOnnxDetector(const std::string& model_path, int threads, std::vector<std::string> labels,
                     const std::string& labels_source = "")
        : labels_(std::move(labels)) {
        g_ort = OrtGetApiBase()->GetApi(ORT_API_VERSION);
        if (!g_ort) throw std::runtime_error("OrtGetApiBase failed");

        check_ort(g_ort->CreateEnv(ORT_LOGGING_LEVEL_WARNING, "loona_yolo", &env_), "CreateEnv");
        check_ort(g_ort->CreateSessionOptions(&opts_), "CreateSessionOptions");
        check_ort(g_ort->SetIntraOpNumThreads(opts_, std::max(1, threads)), "SetIntraOpNumThreads");
        check_ort(g_ort->SetInterOpNumThreads(opts_, 1), "SetInterOpNumThreads");
        check_ort(g_ort->SetSessionGraphOptimizationLevel(opts_, ORT_ENABLE_ALL), "SetOptLevel");
        // Keep memory footprint predictable on embedded 2GB ARM board
        check_ort(g_ort->AddSessionConfigEntry(opts_, "session.intra_op.allow_spinning", "0"), "DisableSpin");

        check_ort(g_ort->CreateSession(env_, model_path.c_str(), opts_, &sess_), "CreateSession");
        check_ort(g_ort->CreateCpuMemoryInfo(OrtArenaAllocator, OrtMemTypeDefault, &mem_info_), "CreateMemInfo");
        check_ort(g_ort->GetAllocatorWithDefaultOptions(&alloc_), "GetAllocator");

        char* in_name = nullptr;
        check_ort(g_ort->SessionGetInputName(sess_, 0, alloc_, &in_name), "GetInputName");
        input_name_ = in_name;
        check_ort(g_ort->AllocatorFree(alloc_, in_name), "FreeInName");

        char* out_name = nullptr;
        check_ort(g_ort->SessionGetOutputName(sess_, 0, alloc_, &out_name), "GetOutputName");
        output_name_ = out_name;
        check_ort(g_ort->AllocatorFree(alloc_, out_name), "FreeOutName");

        // Inspect input shape [1, 3, H, W]
        OrtTypeInfo* ti = nullptr;
        check_ort(g_ort->SessionGetInputTypeInfo(sess_, 0, &ti), "GetInputTypeInfo");
        const OrtTensorTypeAndShapeInfo* tsi = nullptr;
        check_ort(g_ort->CastTypeInfoToTensorInfo(ti, &tsi), "CastInputTensorInfo");
        size_t ndims = 0;
        check_ort(g_ort->GetDimensionsCount(tsi, &ndims), "GetInDimsCount");
        std::vector<int64_t> dims(ndims, 0);
        check_ort(g_ort->GetDimensions(tsi, dims.data(), ndims), "GetInDims");
        g_ort->ReleaseTypeInfo(ti);

        if (ndims == 4 && dims[2] > 0 && dims[3] > 0) {
            in_h_ = static_cast<int>(dims[2]);
            in_w_ = static_cast<int>(dims[3]);
        }

        // Inspect output shape to infer dynamic class count for [1, 4+C, N] models (always release OrtStatus*)
        OrtTypeInfo* oti = nullptr;
        OrtStatus* st_oti = g_ort->SessionGetOutputTypeInfo(sess_, 0, &oti);
        if (st_oti == nullptr && oti != nullptr) {
            const OrtTensorTypeAndShapeInfo* otsi = nullptr;
            OrtStatus* st_cast = g_ort->CastTypeInfoToTensorInfo(oti, &otsi);
            if (st_cast == nullptr && otsi != nullptr) {
                size_t ondims = 0;
                OrtStatus* st_nd = g_ort->GetDimensionsCount(otsi, &ondims);
                if (st_nd == nullptr && ondims == 3) {
                    std::vector<int64_t> odims(ondims, 0);
                    OrtStatus* st_d = g_ort->GetDimensions(otsi, odims.data(), ondims);
                    if (st_d == nullptr) {
                        if (odims[2] != 6 && odims[1] > 4) {
                            model_num_classes_ = static_cast<int>(odims[1] - 4);
                        }
                    } else {
                        g_ort->ReleaseStatus(st_d);
                    }
                } else if (st_nd != nullptr) {
                    g_ort->ReleaseStatus(st_nd);
                }
            } else if (st_cast != nullptr) {
                g_ort->ReleaseStatus(st_cast);
            }
            g_ort->ReleaseTypeInfo(oti);
        } else if (st_oti != nullptr) {
            g_ort->ReleaseStatus(st_oti);
        }
        if (model_num_classes_ <= 0) {
            model_num_classes_ = static_cast<int>(labels_.size());
        }
        if (labels_source == "builtin:coco80" && model_num_classes_ != 80) {
            throw std::runtime_error(
                "Model has " + std::to_string(model_num_classes_) +
                " classes (non-COCO), but no .labels.txt sidecar or --labels file was found");
        }

        input_buf_.assign(static_cast<size_t>(3) * static_cast<size_t>(in_h_) * static_cast<size_t>(in_w_),
                          114.0f / 255.0f);
    }

    ~YoloOnnxDetector() {
        if (mem_info_) g_ort->ReleaseMemoryInfo(mem_info_);
        if (sess_) g_ort->ReleaseSession(sess_);
        if (opts_) g_ort->ReleaseSessionOptions(opts_);
        if (env_) g_ort->ReleaseEnv(env_);
    }

    int input_w() const { return in_w_; }
    int input_h() const { return in_h_; }
    int num_classes() const { return model_num_classes_; }
    std::string label_name(int cls_id) const {
        if (cls_id >= 0 && static_cast<size_t>(cls_id) < labels_.size()) {
            return labels_[static_cast<size_t>(cls_id)];
        }
        return "class_" + std::to_string(cls_id);
    }

    struct RunResult {
        bool ok = false;
        std::string err;
        int img_w = 0;
        int img_h = 0;
        double mean_luma = 0.0;
        double edge_energy = 0.0;
        double decode_ms = 0.0;
        double infer_ms = 0.0;
        double total_ms = 0.0;
        bool dark_skipped = false;
        bool blur_skipped = false;
        std::vector<Detection> detections;
    };

    RunResult detect_file(const std::string& image_path,
                          float conf_thresh,
                          float iou_thresh,
                          int max_det,
                          double min_luma,
                          double min_edge) {
        RunResult r;
        const double t0 = now_ms();
        std::vector<uint8_t> rgb;
        int w = 0, h = 0;
        std::string derr;
        if (!load_image_rgb(image_path, tj_, std::max(in_w_, in_h_), rgb, w, h, derr)) {
            r.err = derr;
            r.total_ms = now_ms() - t0;
            return r;
        }
        const double t_dec = now_ms();
        r.decode_ms = t_dec - t0;
        r.img_w = w;
        r.img_h = h;

        // Fast letterbox resize (bilinear) + luma estimation in one pass
        const float scale = std::min(static_cast<float>(in_w_) / static_cast<float>(w),
                                     static_cast<float>(in_h_) / static_cast<float>(h));
        const int nw = std::max(1, std::min(in_w_, static_cast<int>(std::lround(w * scale))));
        const int nh = std::max(1, std::min(in_h_, static_cast<int>(std::lround(h * scale))));
        const int pad_x = (in_w_ - nw) / 2;
        const int pad_y = (in_h_ - nh) / 2;

        const size_t plane = static_cast<size_t>(in_w_) * static_cast<size_t>(in_h_);
        const float pad_val = 114.0f / 255.0f;
        std::fill(input_buf_.begin(), input_buf_.end(), pad_val);

        float* dst_r = input_buf_.data();
        float* dst_g = input_buf_.data() + plane;
        float* dst_b = input_buf_.data() + plane * 2;

        const float inv_255 = 1.0f / 255.0f;
        const float rx = static_cast<float>(w) / static_cast<float>(nw);
        const float ry = static_cast<float>(h) / static_cast<float>(nh);

        double luma_sum = 0.0;
        double edge_sum = 0.0;
        int luma_cnt = 0;
        int edge_cnt = 0;

        for (int dy = 0; dy < nh; ++dy) {
            const float sy_f = (static_cast<float>(dy) + 0.5f) * ry - 0.5f;
            const int y0 = std::max(0, std::min(h - 1, static_cast<int>(std::floor(sy_f))));
            const int y1 = std::min(h - 1, y0 + 1);
            const float fy = std::max(0.0f, std::min(1.0f, sy_f - static_cast<float>(y0)));
            const float wy0 = 1.0f - fy;
            const uint8_t* row0 = rgb.data() + static_cast<size_t>(y0) * static_cast<size_t>(w) * 3U;
            const uint8_t* row1 = rgb.data() + static_cast<size_t>(y1) * static_cast<size_t>(w) * 3U;
            const size_t out_row = static_cast<size_t>(pad_y + dy) * static_cast<size_t>(in_w_) + static_cast<size_t>(pad_x);
            float prev_luma_row = -1.0f;

            for (int dx = 0; dx < nw; ++dx) {
                const float sx_f = (static_cast<float>(dx) + 0.5f) * rx - 0.5f;
                const int x0 = std::max(0, std::min(w - 1, static_cast<int>(std::floor(sx_f))));
                const int x1 = std::min(w - 1, x0 + 1);
                const float fx = std::max(0.0f, std::min(1.0f, sx_f - static_cast<float>(x0)));
                const float wx0 = 1.0f - fx;

                const float w00 = wy0 * wx0;
                const float w01 = wy0 * fx;
                const float w10 = fy * wx0;
                const float w11 = fy * fx;

                const uint8_t* p00 = row0 + x0 * 3;
                const uint8_t* p01 = row0 + x1 * 3;
                const uint8_t* p10 = row1 + x0 * 3;
                const uint8_t* p11 = row1 + x1 * 3;

                const float cr = w00 * p00[0] + w01 * p01[0] + w10 * p10[0] + w11 * p11[0];
                const float cg = w00 * p00[1] + w01 * p01[1] + w10 * p10[1] + w11 * p11[1];
                const float cb = w00 * p00[2] + w01 * p01[2] + w10 * p10[2] + w11 * p11[2];

                const size_t idx = out_row + static_cast<size_t>(dx);
                dst_r[idx] = cr * inv_255;
                dst_g[idx] = cg * inv_255;
                dst_b[idx] = cb * inv_255;

                if (((dx | dy) & 3) == 0) {
                    const float yv = 0.299f * cr + 0.587f * cg + 0.114f * cb;
                    luma_sum += static_cast<double>(yv);
                    ++luma_cnt;
                    if (prev_luma_row >= 0.0f) {
                        edge_sum += static_cast<double>(std::fabs(yv - prev_luma_row));
                        ++edge_cnt;
                    }
                    prev_luma_row = yv;
                }
            }
        }
        r.mean_luma = (luma_cnt > 0) ? (luma_sum / static_cast<double>(luma_cnt)) : 0.0;
        r.edge_energy = (edge_cnt > 0) ? (edge_sum / static_cast<double>(edge_cnt)) : 0.0;
        if (min_luma > 0.0 && r.mean_luma < min_luma) {
            r.ok = true;
            r.dark_skipped = true;
            r.total_ms = now_ms() - t0;
            return r;
        }
        if (min_edge > 0.0 && r.edge_energy < min_edge) {
            r.ok = true;
            r.blur_skipped = true;
            r.total_ms = now_ms() - t0;
            return r;
        }

        const double t_inf0 = now_ms();
        const int64_t in_shape[4] = {1, 3, in_h_, in_w_};
        OrtValue* in_tensor = nullptr;
        check_ort(g_ort->CreateTensorWithDataAsOrtValue(
                      mem_info_, input_buf_.data(), input_buf_.size() * sizeof(float),
                      in_shape, 4, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &in_tensor),
                  "CreateInputTensor");

        const char* in_names[1] = {input_name_.c_str()};
        const char* out_names[1] = {output_name_.c_str()};
        OrtValue* out_tensor = nullptr;
        OrtStatus* run_st = g_ort->Run(sess_, nullptr, in_names, &in_tensor, 1, out_names, 1, &out_tensor);
        g_ort->ReleaseValue(in_tensor);
        check_ort(run_st, "OrtRun");

        r.infer_ms = now_ms() - t_inf0;

        // Decode output tensor: supports [1, 4+C, N] (standard YOLO) OR [1, N, 6] (end2end NMS)
        OrtTensorTypeAndShapeInfo* out_info = nullptr;
        check_ort(g_ort->GetTensorTypeAndShape(out_tensor, &out_info), "GetOutShape");
        size_t out_ndims = 0;
        check_ort(g_ort->GetDimensionsCount(out_info, &out_ndims), "GetOutDimsCount");
        std::vector<int64_t> odims(out_ndims, 0);
        check_ort(g_ort->GetDimensions(out_info, odims.data(), out_ndims), "GetOutDims");
        g_ort->ReleaseTensorTypeAndShapeInfo(out_info);

        float* out_data = nullptr;
        check_ort(g_ort->GetTensorMutableData(out_tensor, reinterpret_cast<void**>(&out_data)), "GetOutData");

        std::vector<Detection> cand;
        const float inv_nw = 1.0f / static_cast<float>(nw);
        const float inv_nh = 1.0f / static_cast<float>(nh);

        auto to_norm = [&](float lx1, float ly1, float lx2, float ly2, int cls_id, float conf) {
            float nx1 = (lx1 - static_cast<float>(pad_x)) * inv_nw;
            float ny1 = (ly1 - static_cast<float>(pad_y)) * inv_nh;
            float nx2 = (lx2 - static_cast<float>(pad_x)) * inv_nw;
            float ny2 = (ly2 - static_cast<float>(pad_y)) * inv_nh;
            nx1 = std::max(0.0f, std::min(1.0f, nx1));
            ny1 = std::max(0.0f, std::min(1.0f, ny1));
            nx2 = std::max(0.0f, std::min(1.0f, nx2));
            ny2 = std::max(0.0f, std::min(1.0f, ny2));
            if (nx2 > nx1 + 0.005f && ny2 > ny1 + 0.005f) {
                cand.push_back({cls_id, conf, nx1, ny1, nx2, ny2});
            }
        };

        if (out_ndims == 3 && odims[2] == 6 && odims[1] > 0) {
            const int64_t N = odims[1];
            const int max_cls = std::max(1, model_num_classes_);
            for (int64_t i = 0; i < N; ++i) {
                const float* row = out_data + i * 6;
                const float conf = row[4];
                const int cls_id = static_cast<int>(std::lround(row[5]));
                if (conf >= conf_thresh && cls_id >= 0 && cls_id < max_cls) {
                    to_norm(row[0], row[1], row[2], row[3], cls_id, conf);
                }
            }
        } else if (out_ndims == 3 && odims[1] > 4 && odims[2] > 0) {
            const int num_c = static_cast<int>(odims[1] - 4);
            const int64_t N = odims[2];
            for (int64_t i = 0; i < N; ++i) {
                int best_c = -1;
                float best_s = conf_thresh;
                for (int c = 0; c < num_c; ++c) {
                    const float s = out_data[(4 + c) * N + i];
                    if (s >= best_s) {
                        best_s = s;
                        best_c = c;
                    }
                }
                if (best_c < 0) continue;
                const float cx = out_data[0 * N + i];
                const float cy = out_data[1 * N + i];
                const float bw = out_data[2 * N + i];
                const float bh = out_data[3 * N + i];
                to_norm(cx - bw * 0.5f, cy - bh * 0.5f, cx + bw * 0.5f, cy + bh * 0.5f, best_c, best_s);
            }
        } else {
            g_ort->ReleaseValue(out_tensor);
            r.err = "unsupported_output_shape";
            r.total_ms = now_ms() - t0;
            return r;
        }

        g_ort->ReleaseValue(out_tensor);

        // Sort descending by confidence + per-class greedy NMS
        std::sort(cand.begin(), cand.end(),
                  [](const Detection& a, const Detection& b) { return a.conf > b.conf; });
        std::vector<uint8_t> suppressed(cand.size(), 0);
        for (size_t i = 0; i < cand.size(); ++i) {
            if (suppressed[i]) continue;
            r.detections.push_back(cand[i]);
            if (static_cast<int>(r.detections.size()) >= max_det) break;
            for (size_t j = i + 1; j < cand.size(); ++j) {
                if (suppressed[j] || cand[j].cls_id != cand[i].cls_id) continue;
                if (box_iou(cand[i], cand[j]) > iou_thresh) {
                    suppressed[j] = 1;
                }
            }
        }

        r.ok = true;
        r.total_ms = now_ms() - t0;
        return r;
    }

private:
    TurboJpegLoader tj_;
    OrtEnv* env_ = nullptr;
    OrtSessionOptions* opts_ = nullptr;
    OrtSession* sess_ = nullptr;
    OrtMemoryInfo* mem_info_ = nullptr;
    OrtAllocator* alloc_ = nullptr;
    std::string input_name_;
    std::string output_name_;
    int in_w_ = 320;
    int in_h_ = 320;
    int model_num_classes_ = 0;
    std::vector<std::string> labels_;
    std::vector<float> input_buf_;
};

static std::string format_result_json(int req_id, const YoloOnnxDetector& det, const YoloOnnxDetector::RunResult& r) {
    std::ostringstream os;
    os.setf(std::ios::fixed);
    os.precision(4);
    os << "{";
    if (req_id >= 0) os << "\"id\":" << req_id << ",";
    os << "\"ok\":" << (r.ok ? "true" : "false");
    if (!r.err.empty()) {
        os << ",\"err\":\"" << json_escape(r.err) << "\"";
    }
    os.precision(1);
    os << ",\"total_ms\":" << r.total_ms
       << ",\"decode_ms\":" << r.decode_ms
       << ",\"infer_ms\":" << r.infer_ms
       << ",\"luma\":" << r.mean_luma
       << ",\"edge\":" << r.edge_energy
       << ",\"dark\":" << (r.dark_skipped ? "true" : "false")
       << ",\"blur\":" << (r.blur_skipped ? "true" : "false")
       << ",\"width\":" << r.img_w
       << ",\"height\":" << r.img_h
       << ",\"rss_mb\":" << get_rss_mb()
       << ",\"detections\":[";
    for (size_t i = 0; i < r.detections.size(); ++i) {
        const auto& d = r.detections[i];
        const std::string label = det.label_name(d.cls_id);
        const float cx = 0.5f * (d.x1 + d.x2);
        const float cy = 0.5f * (d.y1 + d.y2);
        const float bw = d.x2 - d.x1;
        const float bh = d.y2 - d.y1;
        if (i > 0) os << ",";
        os.precision(3);
        os << "{\"cls_id\":" << d.cls_id
           << ",\"label\":\"" << json_escape(label) << "\""
           << ",\"conf\":" << d.conf
           << ",\"x1\":" << d.x1
           << ",\"y1\":" << d.y1
           << ",\"x2\":" << d.x2
           << ",\"y2\":" << d.y2
           << ",\"cx\":" << cx
           << ",\"cy\":" << cy
           << ",\"w\":" << bw
           << ",\"h\":" << bh
           << ",\"area\":" << (bw * bh)
           << "}";
    }
    os << "]}";
    return os.str();
}

int main(int argc, char** argv) {
    std::string model_path;
    std::string labels_path;
    std::string image_path;
    int threads = 2;
    float conf = 0.35f;
    float iou = 0.45f;
    int max_det = 15;
    double min_luma = 18.0;
    double min_edge = 3.0;
    int repeat = 1;
    bool serve = false;

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--model" && i + 1 < argc) model_path = argv[++i];
        else if (a == "--labels" && i + 1 < argc) labels_path = argv[++i];
        else if (a == "--image" && i + 1 < argc) image_path = argv[++i];
        else if (a == "--threads" && i + 1 < argc) threads = std::atoi(argv[++i]);
        else if (a == "--conf" && i + 1 < argc) conf = static_cast<float>(std::atof(argv[++i]));
        else if (a == "--iou" && i + 1 < argc) iou = static_cast<float>(std::atof(argv[++i]));
        else if (a == "--max-det" && i + 1 < argc) max_det = std::atoi(argv[++i]);
        else if (a == "--min-luma" && i + 1 < argc) min_luma = std::atof(argv[++i]);
        else if (a == "--min-edge" && i + 1 < argc) min_edge = std::atof(argv[++i]);
        else if (a == "--repeat" && i + 1 < argc) repeat = std::max(1, std::atoi(argv[++i]));
        else if (a == "--serve") serve = true;
        else {
            std::cerr << "Unknown arg: " << a << "\n";
            return 2;
        }
    }

    if (model_path.empty()) {
        std::cerr << "Usage: yolo_worker --model <file.onnx> [--labels <file.labels.txt>] [--image <file.jpg> | --serve] [--threads 2] [--conf 0.35]\n";
        return 2;
    }

    try {
        std::string labels_source;
        auto labels = resolve_labels(model_path, labels_path, labels_source);
        const double t_load0 = now_ms();
        YoloOnnxDetector det(model_path, threads, std::move(labels), labels_source);
        const double load_ms = now_ms() - t_load0;

        if (!serve) {
            if (image_path.empty()) {
                std::cerr << "Missing --image (or pass --serve)\n";
                return 2;
            }
            YoloOnnxDetector::RunResult last;
            double sum_infer = 0.0;
            for (int k = 0; k < repeat; ++k) {
                last = det.detect_file(image_path, conf, iou, max_det, min_luma, min_edge);
                sum_infer += last.infer_ms;
            }
            std::cerr << "[yolo_worker] loaded " << det.input_w() << "x" << det.input_h()
                      << " (" << det.num_classes() << " classes from " << labels_source << ")"
                      << " in " << load_ms << " ms, avg_infer=" << (sum_infer / repeat)
                      << " ms (" << repeat << " runs), rss=" << get_rss_mb() << " MB\n";
            std::cout << format_result_json(-1, det, last) << "\n";
            return last.ok ? 0 : 1;
        }

        // Persistent NDJSON daemon mode
        std::cout << "{\"ready\":true,\"input_w\":" << det.input_w()
                  << ",\"input_h\":" << det.input_h()
                  << ",\"load_ms\":" << load_ms
                  << ",\"rss_mb\":" << get_rss_mb()
                  << ",\"classes\":" << det.num_classes()
                  << ",\"labels_src\":\"" << json_escape(labels_source) << "\"}\n" << std::flush;

        std::string line;
        while (std::getline(std::cin, line)) {
            if (line.empty()) continue;
            double id_d = 0.0;
            int req_id = json_get_double(line, "id", id_d) ? static_cast<int>(id_d) : 0;
            std::string cmd;
            if (json_get_string(line, "cmd", cmd)) {
                if (cmd == "quit" || cmd == "exit") {
                    std::cout << "{\"id\":" << req_id << ",\"ok\":true,\"bye\":true}\n" << std::flush;
                    break;
                }
                if (cmd == "ping") {
                    std::cout << "{\"id\":" << req_id << ",\"ok\":true,\"rss_mb\":" << get_rss_mb()
                              << ",\"input_w\":" << det.input_w()
                              << ",\"input_h\":" << det.input_h()
                              << ",\"classes\":" << det.num_classes() << "}\n" << std::flush;
                    continue;
                }
            }
            std::string img;
            if (!json_get_string(line, "image", img) || img.empty()) {
                std::cout << "{\"id\":" << req_id << ",\"ok\":false,\"err\":\"missing_image\"}\n" << std::flush;
                continue;
            }
            double r_conf = conf;
            double r_iou = iou;
            double r_max = max_det;
            double r_luma = min_luma;
            double r_edge = min_edge;
            json_get_double(line, "conf", r_conf);
            json_get_double(line, "iou", r_iou);
            json_get_double(line, "max_det", r_max);
            json_get_double(line, "min_luma", r_luma);
            json_get_double(line, "min_edge", r_edge);

            auto res = det.detect_file(img,
                                       static_cast<float>(r_conf),
                                       static_cast<float>(r_iou),
                                       std::max(1, std::min(50, static_cast<int>(r_max))),
                                       r_luma,
                                       r_edge);
            std::cout << format_result_json(req_id, det, res) << "\n" << std::flush;
        }
        return 0;
    } catch (const std::exception& e) {
        std::cout << "{\"ok\":false,\"err\":\"" << json_escape(e.what()) << "\"}\n" << std::flush;
        std::cerr << "[yolo_worker] FATAL: " << e.what() << "\n";
        return 1;
    }
}
