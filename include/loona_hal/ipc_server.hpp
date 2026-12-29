#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace loona_hal {

// Lightweight non-blocking poll() Unix Domain Socket NDJSON IPC server.
// Zero network sockets (AF_UNIX only), multi-client request/response + pub/sub broadcast.
class IpcServer {
public:
    static constexpr uint8_t kSubNone   = 0x00;
    static constexpr uint8_t kSubEvents = 0x01;
    static constexpr uint8_t kSubMic    = 0x02;

    // Callback receives one JSON line (without '\n') and returns one JSON response line.
    // Setting *subscribe_out = true marks this client as a live event subscriber.
    using RequestHandler = std::function<std::string(const std::string& line, bool& subscribe_out)>;
    // Extended callback supporting channel bitmask (kSubEvents | kSubMic) so high-rate mic PCM
    // streams ONLY to opted-in clients without flooding normal event subscribers.
    using RequestHandlerEx = std::function<std::string(const std::string& line, uint8_t& sub_mask_out)>;

    IpcServer() = default;
    ~IpcServer();

    IpcServer(const IpcServer&) = delete;
    IpcServer& operator=(const IpcServer&) = delete;

    bool start(const std::string& socket_path, RequestHandler handler);
    bool start_ex(const std::string& socket_path, RequestHandlerEx handler);
    void stop();

    // Called on the server thread when a client goes away (not when the server itself stops). Set before start.
    void set_client_closed_handler(std::function<void(uint64_t client_id)> cb) { on_client_closed_ = std::move(cb); }
    // The client whose request is being handled. Only meaningful inside a request handler.
    uint64_t current_client() const { return current_client_; }

    bool is_running() const { return running_.load(std::memory_order_acquire); }
    const std::string& socket_path() const { return socket_path_; }

    // Non-blocking broadcast of an NDJSON event line to all event-subscribed clients (kSubEvents)
    void broadcast(const std::string& json_line);
    // Non-blocking broadcast of a mic PCM frame strictly to mic-subscribed clients (kSubMic)
    void broadcast_mic(const std::string& json_line);

    size_t client_count() const;
    size_t mic_subscriber_count() const;

private:
    struct Client {
        int fd = -1;
        uint64_t id = 0;
        uint8_t sub_mask = 0;
        bool read_eof = false;
        bool tx_overflow = false;
        std::string rx_buf;
        size_t rx_off = 0;
        std::string tx_buf;
        size_t tx_off = 0;
    };

    struct PendingBcast {
        uint8_t channel = kSubEvents;
        std::string line;
    };

    void stop_locked();
    void serve_loop();
    void wake_loop_locked(); // caller MUST hold bcast_mtx_
    void enqueue_client_tx(Client& c, const std::string& line, bool is_broadcast);

    std::mutex lifecycle_mtx_;
    std::string socket_path_;
    uint64_t socket_dev_ = 0;
    uint64_t socket_ino_ = 0;
    RequestHandlerEx handler_;
    std::function<void(uint64_t)> on_client_closed_;
    uint64_t current_client_ = 0; // server thread only
    int listen_fd_ = -1;
    int wake_pipe_[2] = {-1, -1};
    std::atomic<bool> running_{false};
    std::thread thr_;

    mutable std::mutex bcast_mtx_;
    std::vector<PendingBcast> pending_bcasts_;
    std::atomic<size_t> client_count_{0};
    std::atomic<size_t> mic_sub_count_{0};
};

// Blocking Unix Domain Socket NDJSON client (used by loona-perceptiond & tests)
class IpcClient {
public:
    IpcClient() = default;
    ~IpcClient();
    IpcClient(const IpcClient&) = delete;
    IpcClient& operator=(const IpcClient&) = delete;

    bool connect(const std::string& socket_path, int timeout_ms = 2000);
    void close();
    bool is_connected() const { return fd_ >= 0; }

    bool send_line(const std::string& json_line, int timeout_ms = 1000);
    bool recv_line(std::string& out_line, int timeout_ms = 1000);
    // Sends a request and waits for the matching reply ("id" matched when present).
    // On timeout, closes the socket so a late reply can NEVER desynchronize subsequent RPCs.
    bool request(const std::string& json_line, std::string& out_reply, int timeout_ms = 1000);

private:
    int fd_ = -1;
    std::string rx_buf_;
    size_t rx_off_ = 0;
};

// Minimal zero-dependency JSON field extractors & hex helpers for NDJSON IPC
namespace json_mini {
bool get_string(const std::string& json, const char* key, std::string& out, bool top_level_only = true);
bool get_int64(const std::string& json, const char* key, int64_t& out, bool top_level_only = true);
bool get_double(const std::string& json, const char* key, double& out, bool top_level_only = true);
bool get_bool(const std::string& json, const char* key, bool& out, bool top_level_only = true);
std::string escape(const std::string& s);
std::string to_hex(const uint8_t* data, size_t len);
std::vector<uint8_t> from_hex(const std::string& hex);
} // namespace json_mini

} // namespace loona_hal
