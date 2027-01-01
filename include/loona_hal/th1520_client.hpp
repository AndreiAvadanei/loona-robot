#pragma once

#include <atomic>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace loona_hal {

// Verified T-Head TH1520 Audio DSP UART protocol (/dev/ttyS3 @ 115200 8N1)
enum class Th1520Cmd : uint16_t {
    Reboot             = 0x0101,
    Sleep              = 0x0103,
    Oneway             = 0x0104, // flags=1: low-power single-mic KWS (sleep/charge)
    Fullspeed          = 0x0105, // flags=1: full 6-mic KWS + DOA
    MicSwitch12        = 0x0106,
    MicSwitch34        = 0x0107,
    MicSwitch56        = 0x0108,
    ExitFactoryTest    = 0x0109,
    GetVolume          = 0x0111,
    SetVolume          = 0x0112, // payload: [0x01/0x02/0x03, val]
    GetVersion         = 0x0114,
    SwitchStaticScene  = 0x0130, // flags=1
    SwitchDynamicScene = 0x0131, // flags=1
    SetAsr             = 0x0132, // flags=1
    SetBf1             = 0x0133, // flags=1
    SetWorkParam       = 0x0134, // flags=1, ASCII "words=%s;thresh=%f;major=%d;\n"
    GetWorkParam       = 0x0135, // flags=1 -> float LE
    Connect            = 0x0190,

    // Unsolicited DSP -> Linux RX frames (th1520::process_rsp @ 0x1097440)
    UnsolWakeup        = 0x0220, // arms VOA/DOA semaphore
    UnsolDoa           = 0x0221, // uint16 LE raw angle 0..359 deg
    UnsolKwsScore      = 0x0222, // IEEE-754 float LE KWS confidence -> InnerEvent(400110)
    UnsolFactoryStep1  = 0x0393,
    UnsolFactoryStep2  = 0x0394,
    UnsolFactoryStep3  = 0x0395,
    UnsolFactoryStep4  = 0x0396,
};

constexpr const char* kDefaultKwsPhonemes = "hh ah l ow l uw n ah"; // "Hello Loona" (stock single phrase)
constexpr float kTh1520ThreshFullspeed    = 0.60f;
constexpr float kTh1520ThreshOneway       = 0.78f;
constexpr float kTh1520ThreshRecord       = 0.945f;

struct Th1520WakePhrase {
    std::string phonemes;       // ARPAbet phonemes from TH1520 41-phoneme model
    float thresh_offset = 0.0f; // delta relative to base fullspeed/oneway threshold
    int major           = 1;
};

// Default multilingual EN + RO wake phrases pushed via SetWorkParam (0x0134):
//   - "Hello Loona" (EN schwa + RO/EU clear 'e', both in stock .res_ xcheck)
//   - "Hey Loona" / "Hei Loona"
//   - "Bună Loona" (RO)
//   - "Salut Loona" (RO open/reduced 'a')
// Sending the full list over UART works on BOTH stock 1.1.26.MII.th1520 and
// patched 1.1.26.RO4.th1520 (and stops loona-hald from wiping RO4's baked-in phrases).
std::vector<Th1520WakePhrase> th1520_default_wake_phrases();
std::vector<Th1520WakePhrase> th1520_ro4_wake_phrases();

// Custom CRC-32 matching th1520::crc32 @ 0x1092360 (IEEE table + abs((int32_t)(~acc)))
uint32_t th1520_crc32(const uint8_t* data, size_t len);

// Build 14-byte header (magic + cmd + flags + len + field[10..13]) + payload.
// Verified on live TH1520 silicon (1.1.26.MII.th1520):
//   - TX (Linux -> DSP, include_crc=false): magic "IMIZ", field[10..13] == 0x00000000.
//   - RX (DSP -> Linux, include_crc=true) : magic "ZIMI", field[10..13] == th1520_crc32(hdr[0..9]).
std::vector<uint8_t> th1520_build_frame(uint16_t cmd,
                                        uint16_t flags,
                                        const std::vector<uint8_t>& payload = {},
                                        bool include_crc = false);

struct Th1520Frame {
    uint16_t cmd   = 0;
    uint16_t flags = 0;
    std::vector<uint8_t> payload;
};

// Parse one DSP->Linux RX frame from a byte stream buffer (validates "ZIMI" + th1520_crc32)
bool th1520_try_parse_frame(std::vector<uint8_t>& rx_buf, Th1520Frame& out);

// Exact DOA angle conversion from 0xf27b44:
// Subtracts 45 deg mic-array mounting offset and wraps into signed (-180, +180] deg.
int16_t th1520_doa_raw_to_body_deg(uint16_t raw_angle_0_359);

// Exact stage-2 KWS threshold check from ControllerRoleBase::process_INNER_WAKEUP_CON @ 0xc79810:
// Quantizes both score and threshold to 4 decimals before comparison.
bool th1520_kws_passes_threshold(float score, double rsp_wake_up_threshold);

// Format exact ASCII payload for SetWorkParam (0x0134)
std::vector<uint8_t> th1520_build_work_param_payload(float thresh,
                                                     const std::string& words = kDefaultKwsPhonemes,
                                                     int major = 1);

// Format multi-phrase ASCII payload for SetWorkParam (0x0134):
// "words=w1,w2,...;thresh=t1,t2,...;major=m1,m2,...;\n" (<= 480 B for 512 B g_scMajorWkpEnv)
std::vector<uint8_t> th1520_build_multi_work_param_payload(
    float base_thresh,
    const std::vector<Th1520WakePhrase>& phrases);

struct Th1520KwsEvent {
    float confidence     = 0.0f; // from 0x0222
    bool has_doa         = false;
    uint16_t doa_raw_deg = 0;    // from 0x0221 (0..359)
    int16_t doa_body_deg = 0;    // converted (-180..+180]
};

class Th1520Client {
public:
    using KwsCallback        = std::function<void(const Th1520KwsEvent&)>;
    using DoaCallback        = std::function<void(uint16_t raw_deg, int16_t body_deg)>;
    using SoundEventCallback = std::function<void(int32_t event_code)>;
    using WakeStartCallback  = std::function<void()>;

    Th1520Client() = default;
    ~Th1520Client();

    Th1520Client(const Th1520Client&) = delete;
    Th1520Client& operator=(const Th1520Client&) = delete;

    bool open(const std::string& uart_dev = "/dev/ttyS3", int baud = 115200);
    void close();
    bool is_open() const { return fd_.load(std::memory_order_acquire) >= 0; }

    // Starts background async RX reader for unsolicited KWS (0x0220/0x0221/0x0222) and
    // sound events (0x0393..0x0396) while multiplexing synchronous command responses.
    bool start_async_rx(KwsCallback on_kws,
                        DoaCallback on_doa = nullptr,
                        SoundEventCallback on_sound = nullptr,
                        WakeStartCallback on_wake_start = nullptr);
    void stop_async_rx();
    bool is_async_running() const { return rx_running_.load(std::memory_order_acquire); }

    // Wait up to timeout_ms (default 120 ms, matching th1520::voa_get @ 0x10922c0) for DOA
    bool wait_voa(uint16_t& out_raw_deg, int timeout_ms = 120);

    // Synchronous commands (safe both with and without async RX thread)
    bool connect(int timeout_ms = 250);
    bool reboot(int timeout_ms = 250);
    bool sleep(int timeout_ms = 250);
    bool set_oneway(int timeout_ms = 250);
    bool set_fullspeed(int timeout_ms = 250);
    bool set_asr(int timeout_ms = 250);
    bool set_bf1(int timeout_ms = 250);
    bool set_work_param(float thresh,
                        const std::string& words = kDefaultKwsPhonemes,
                        int major = 1,
                        int timeout_ms = 250);
    // Push multi-phrase EN/RO wake list via SetWorkParam (0x0134), falling back
    // automatically to RO4 (4 phrases) -> stock single phrase if rejected.
    bool set_work_param_phrases(float base_thresh,
                                const std::vector<Th1520WakePhrase>& phrases,
                                size_t* out_applied_count = nullptr,
                                int timeout_ms = 250);
    bool get_work_param(float& out_thresh, int timeout_ms = 250);
    bool get_version(std::string& out_ver, int timeout_ms = 250);
    bool get_volume(uint8_t& out_vol, int timeout_ms = 250);
    bool set_volume(uint8_t vol, int timeout_ms = 250);
    bool switch_static_scene(int timeout_ms = 250);
    bool switch_dynamic_scene(int timeout_ms = 250);

    // Full boot initialization sequence matching main() @ 0x5f63f8:
    // connect -> set_ASR -> fullspeed -> set_work_param_phrases(EN + RO wake phrases)
    bool init_kws_fullspeed(float thresh = kTh1520ThreshFullspeed,
                            int timeout_ms = 250,
                            size_t* out_applied_phrases = nullptr);

    // Feed raw bytes into the frame parser (used by unit tests & mock harnesses)
    void process_unsolicited_frame(const Th1520Frame& f);

private:
    struct PendingRsp {
        std::mutex mtx;
        std::condition_variable cv;
        bool ready = false;
        Th1520Frame frame;
    };

    void close_locked();
    void stop_async_rx_locked();
    void rx_loop();
    void dispatch_rx_frame(const Th1520Frame& f);
    bool write_all(const uint8_t* data, size_t len, int timeout_ms);
    bool send_and_wait(uint16_t cmd,
                       uint16_t flags,
                       const std::vector<uint8_t>& payload,
                       Th1520Frame& rsp,
                       int timeout_ms);

    std::mutex lifecycle_mtx_;
    std::atomic<int> fd_{-1};
    std::mutex cmd_mtx_; // serializes open/close/start_async_rx/send_and_wait callers
    std::mutex tx_mtx_;
    std::vector<uint8_t> rx_buf_;

    std::atomic<bool> rx_running_{false};
    std::atomic<bool> rx_thread_alive_{false};
    std::thread rx_thread_;

    std::mutex wait_mtx_;
    std::map<uint16_t, std::shared_ptr<PendingRsp>> waiting_;

    std::mutex voa_mtx_;
    std::condition_variable voa_cv_;
    bool voa_ready_ = false;
    uint16_t voa_raw_deg_ = 0;

    std::mutex cb_mtx_;
    KwsCallback on_kws_;
    DoaCallback on_doa_;
    SoundEventCallback on_sound_;
    WakeStartCallback on_wake_start_;
};

} // namespace loona_hal
