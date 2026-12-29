#include "loona_hal/ipc_server.hpp"
#include "loona_hal/rotating_logger.hpp"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

namespace loona_hal {

namespace {

bool set_nonblock(int fd) {
    int flags = ::fcntl(fd, F_GETFL, 0);
    if (flags < 0) return false;
    return ::fcntl(fd, F_SETFL, flags | O_NONBLOCK) == 0;
}

void set_cloexec(int fd) {
    int flags = ::fcntl(fd, F_GETFD, 0);
    if (flags >= 0) {
        ::fcntl(fd, F_SETFD, flags | FD_CLOEXEC);
    }
}

void set_nosigpipe(int fd) {
#ifdef SO_NOSIGPIPE
    int one = 1;
    ::setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
#else
    (void)fd;
#endif
}

inline bool is_json_delim(char c) {
    return c == ',' || c == '}' || c == ']' ||
           std::isspace(static_cast<unsigned char>(c));
}

} // namespace

// ============================================================================
// json_mini helpers
// ============================================================================
namespace json_mini {

namespace {
// Token- and nesting-aware JSON key finder: skips quoted string values (handling \") and
// tracks { } / [ ] depth so top_level_only=true matches ONLY depth-1 object keys.
bool find_key_value_pos(const std::string& json,
                        const char* key,
                        size_t& val_pos,
                        bool top_level_only) {
    if (!key) return false;
    const size_t klen = std::strlen(key);
    const size_t n = json.size();
    size_t i = 0;
    int depth = 0;
    while (i < n) {
        const char ch = json[i];
        if (ch == '{' || ch == '[') {
            ++depth;
            ++i;
            continue;
        }
        if (ch == '}' || ch == ']') {
            if (depth > 0) --depth;
            ++i;
            continue;
        }
        if (ch != '"') {
            ++i;
            continue;
        }
        // Parse quoted string starting at i
        const size_t start = i + 1;
        ++i;
        bool has_escape = false;
        while (i < n) {
            if (json[i] == '\\') {
                has_escape = true;
                i += 2;
                continue;
            }
            if (json[i] == '"') break;
            ++i;
        }
        if (i >= n) return false;
        const size_t end = i;
        ++i; // consume closing '"'

        // Check if followed by optional whitespace and ':' (meaning this string is an object key)
        size_t p = i;
        while (p < n && std::isspace(static_cast<unsigned char>(json[p]))) ++p;
        if (p < n && json[p] == ':') {
            const bool depth_ok = !top_level_only || (depth == 1);
            if (depth_ok && !has_escape && (end - start) == klen &&
                json.compare(start, klen, key) == 0) {
                ++p;
                while (p < n && std::isspace(static_cast<unsigned char>(json[p]))) ++p;
                val_pos = p;
                return true;
            }
            i = p + 1;
        }
    }
    return false;
}

int hex_nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}
} // namespace

bool get_string(const std::string& json, const char* key, std::string& out, bool top_level_only) {
    size_t p = 0;
    if (!find_key_value_pos(json, key, p, top_level_only) || p >= json.size() || json[p] != '"') {
        return false;
    }
    ++p;
    out.clear();
    while (p < json.size()) {
        char c = json[p++];
        if (c == '\\' && p < json.size()) {
            char e = json[p++];
            if (e == 'n') out.push_back('\n');
            else if (e == 'r') out.push_back('\r');
            else if (e == 't') out.push_back('\t');
            else if (e == 'b') out.push_back('\b');
            else if (e == 'f') out.push_back('\f');
            else if (e == 'u' && p + 4 <= json.size()) {
                int h0 = hex_nibble(json[p]);
                int h1 = hex_nibble(json[p + 1]);
                int h2 = hex_nibble(json[p + 2]);
                int h3 = hex_nibble(json[p + 3]);
                if (h0 >= 0 && h1 >= 0 && h2 >= 0 && h3 >= 0) {
                    uint32_t cp = static_cast<uint32_t>((h0 << 12) | (h1 << 8) | (h2 << 4) | h3);
                    if (cp < 0x80U) {
                        out.push_back(static_cast<char>(cp));
                    } else if (cp < 0x800U) {
                        out.push_back(static_cast<char>(0xC0U | (cp >> 6)));
                        out.push_back(static_cast<char>(0x80U | (cp & 0x3FU)));
                    } else {
                        out.push_back(static_cast<char>(0xE0U | (cp >> 12)));
                        out.push_back(static_cast<char>(0x80U | ((cp >> 6) & 0x3FU)));
                        out.push_back(static_cast<char>(0x80U | (cp & 0x3FU)));
                    }
                    p += 4;
                } else {
                    out.push_back('u');
                }
            } else {
                out.push_back(e);
            }
        } else if (c == '"') {
            return true;
        } else {
            out.push_back(c);
        }
    }
    return false;
}

bool get_int64(const std::string& json, const char* key, int64_t& out, bool top_level_only) {
    size_t p = 0;
    if (!find_key_value_pos(json, key, p, top_level_only) || p >= json.size()) return false;
    const char first = json[p];
    if (first != '-' && (first < '0' || first > '9')) return false;
    char* end = nullptr;
    errno = 0;
    long long v = std::strtoll(json.c_str() + p, &end, 10);
    if (end == json.c_str() + p || errno == ERANGE) return false;
    const size_t consumed = static_cast<size_t>(end - json.c_str());
    if (consumed < json.size() && !is_json_delim(json[consumed])) return false;
    out = static_cast<int64_t>(v);
    return true;
}

bool get_double(const std::string& json, const char* key, double& out, bool top_level_only) {
    size_t p = 0;
    if (!find_key_value_pos(json, key, p, top_level_only) || p >= json.size()) return false;
    const char first = json[p];
    if (first != '-' && (first < '0' || first > '9')) return false;
    // Reject hex floats (0x...) that strtod accepts but JSON forbids
    const size_t dpos = (first == '-') ? (p + 1) : p;
    if (dpos + 1 < json.size() && json[dpos] == '0' &&
        (json[dpos + 1] == 'x' || json[dpos + 1] == 'X')) {
        return false;
    }
    char* end = nullptr;
    errno = 0;
    double v = std::strtod(json.c_str() + p, &end);
    if (end == json.c_str() + p || errno == ERANGE || !std::isfinite(v)) {
        return false;
    }
    const size_t consumed = static_cast<size_t>(end - json.c_str());
    if (consumed < json.size() && !is_json_delim(json[consumed])) return false;
    out = v;
    return true;
}

bool get_bool(const std::string& json, const char* key, bool& out, bool top_level_only) {
    size_t p = 0;
    if (!find_key_value_pos(json, key, p, top_level_only) || p >= json.size()) return false;
    if (json.compare(p, 4, "true") == 0 && (p + 4 == json.size() || is_json_delim(json[p + 4]))) {
        out = true;
        return true;
    }
    if (json.compare(p, 5, "false") == 0 && (p + 5 == json.size() || is_json_delim(json[p + 5]))) {
        out = false;
        return true;
    }
    // Single-pass JSON integer fallback (0 -> false, non-zero integer -> true; reject leading '+')
    const char first = json[p];
    if (first != '-' && (first < '0' || first > '9')) return false;
    char* endp = nullptr;
    errno = 0;
    const long long iv = std::strtoll(json.c_str() + p, &endp, 10);
    if (endp == json.c_str() + p || errno == ERANGE) return false;
    const size_t consumed = static_cast<size_t>(endp - json.c_str());
    if (consumed < json.size() && !is_json_delim(json[consumed])) return false;
    out = (iv != 0);
    return true;
}

std::string escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (char ch : s) {
        const unsigned char c = static_cast<unsigned char>(ch);
        if (c == '"') out += "\\\"";
        else if (c == '\\') out += "\\\\";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else if (c == '\t') out += "\\t";
        else if (c == '\b') out += "\\b";
        else if (c == '\f') out += "\\f";
        else if (c < 0x20) {
            char buf[8];
            std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(c));
            out += buf;
        } else {
            out.push_back(static_cast<char>(c));
        }
    }
    return out;
}

std::string to_hex(const uint8_t* data, size_t len) {
    if (!data || len == 0) return {};
    static constexpr char kHex[] = "0123456789abcdef";
    std::string out;
    out.resize(len * 2);
    for (size_t i = 0; i < len; ++i) {
        out[i * 2 + 0] = kHex[(data[i] >> 4) & 0xF];
        out[i * 2 + 1] = kHex[data[i] & 0xF];
    }
    return out;
}

std::vector<uint8_t> from_hex(const std::string& hex) {
    auto nib = [](char c) -> int {
        if (c >= '0' && c <= '9') return c - '0';
        if (c >= 'a' && c <= 'f') return c - 'a' + 10;
        if (c >= 'A' && c <= 'F') return c - 'A' + 10;
        return -1;
    };
    std::vector<uint8_t> out;
    out.reserve(hex.size() / 2);
    for (size_t i = 0; i + 1 < hex.size(); i += 2) {
        int hi = nib(hex[i]);
        int lo = nib(hex[i + 1]);
        if (hi < 0 || lo < 0) break;
        out.push_back(static_cast<uint8_t>((hi << 4) | lo));
    }
    return out;
}

} // namespace json_mini

// ============================================================================
// IpcServer
// ============================================================================
IpcServer::~IpcServer() {
    stop();
}

bool IpcServer::start(const std::string& socket_path, RequestHandler handler) {
    RequestHandlerEx wrapped;
    if (handler) {
        wrapped = [h = std::move(handler)](const std::string& line, uint8_t& sub_mask_out) -> std::string {
            bool sub = (sub_mask_out & kSubEvents) != 0;
            std::string rep = h(line, sub);
            if (sub) sub_mask_out |= kSubEvents;
            else sub_mask_out &= static_cast<uint8_t>(~kSubEvents);
            return rep;
        };
    }
    return start_ex(socket_path, std::move(wrapped));
}

bool IpcServer::start_ex(const std::string& socket_path, RequestHandlerEx handler) {
    std::lock_guard<std::mutex> life_lk(lifecycle_mtx_);
    stop_locked();
    if (socket_path.empty() || socket_path.size() >= sizeof(sockaddr_un::sun_path)) {
        return false;
    }

    if (::pipe(wake_pipe_) != 0) {
        return false;
    }
    set_nonblock(wake_pipe_[0]);
    set_nonblock(wake_pipe_[1]);
    set_cloexec(wake_pipe_[0]);
    set_cloexec(wake_pipe_[1]);

    listen_fd_ = ::socket(AF_UNIX, SOCK_STREAM, 0);
    if (listen_fd_ < 0) {
        stop_locked();
        return false;
    }
    set_nonblock(listen_fd_);
    set_cloexec(listen_fd_);

    struct sockaddr_un addr {};
    addr.sun_family = AF_UNIX;
    std::strncpy(addr.sun_path, socket_path.c_str(), sizeof(addr.sun_path) - 1);

    // Prevent hijacking a live running daemon: only unlink confirmed stale sockets!
    struct stat existing_st {};
    if (::lstat(socket_path.c_str(), &existing_st) == 0) {
        if (!S_ISSOCK(existing_st.st_mode)) {
            stop_locked();
            return false;
        }
        int probe = ::socket(AF_UNIX, SOCK_STREAM, 0);
        if (probe < 0) {
            // Do not blindly unlink an unprobed socket on EMFILE/ENFILE
            stop_locked();
            return false;
        }
        set_nonblock(probe);
        set_cloexec(probe);
        int rc = ::connect(probe, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr));
        int err = errno;
        ::close(probe);
        // Only unlink confirmed stale sockets (ECONNREFUSED / ENOENT); refuse on live or permission errors!
        if (rc == 0 || (err != ECONNREFUSED && err != ENOENT)) {
            std::fprintf(stderr, "[ipc] Refusing to unlink live/unverified socket %s (rc=%d errno=%d)\n",
                         socket_path.c_str(), rc, err);
            stop_locked();
            return false;
        }
        ::unlink(socket_path.c_str());
    }

    // Bind without mutating process-wide umask (unsafe with concurrent threads!), then lock to 0660
    const int bind_rc = ::bind(listen_fd_, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr));
    if (bind_rc != 0) {
        LOONA_LOGE("hald.ipc", "bind(%s) failed errno=%d (%s)", socket_path.c_str(), errno, std::strerror(errno));
        stop_locked();
        return false;
    }
    socket_path_ = socket_path; // set immediately after bind() so stop_locked() unlinks on listen() error
    ::chmod(socket_path.c_str(), 0660);
    struct stat bst {};
    if (::stat(socket_path.c_str(), &bst) == 0) {
        socket_dev_ = bst.st_dev;
        socket_ino_ = bst.st_ino;
    } else {
        socket_dev_ = 0;
        socket_ino_ = 0;
    }

    if (::listen(listen_fd_, 16) != 0) {
        stop_locked();
        return false;
    }

    handler_ = std::move(handler);
    running_.store(true, std::memory_order_release);
    try {
        thr_ = std::thread(&IpcServer::serve_loop, this);
    } catch (...) {
        running_.store(false, std::memory_order_release);
        stop_locked();
        return false;
    }
    return true;
}

void IpcServer::stop() {
    std::lock_guard<std::mutex> life_lk(lifecycle_mtx_);
    stop_locked();
}

void IpcServer::stop_locked() {
    if (running_.exchange(false, std::memory_order_acq_rel)) {
        {
            std::lock_guard<std::mutex> lk(bcast_mtx_);
            wake_loop_locked();
        }
    }
    if (thr_.joinable() && thr_.get_id() != std::this_thread::get_id()) {
        thr_.join();
    }
    if (listen_fd_ >= 0) {
        ::close(listen_fd_);
        listen_fd_ = -1;
    }
    {
        std::lock_guard<std::mutex> lk(bcast_mtx_);
        if (wake_pipe_[1] >= 0) { ::close(wake_pipe_[1]); wake_pipe_[1] = -1; }
        pending_bcasts_.clear();
    }
    if (wake_pipe_[0] >= 0) { ::close(wake_pipe_[0]); wake_pipe_[0] = -1; }
    if (!socket_path_.empty()) {
        struct stat cst {};
        if (socket_ino_ == 0 ||
            (::stat(socket_path_.c_str(), &cst) == 0 &&
             static_cast<uint64_t>(cst.st_dev) == socket_dev_ &&
             static_cast<uint64_t>(cst.st_ino) == socket_ino_)) {
            ::unlink(socket_path_.c_str());
        }
        socket_path_.clear();
        socket_dev_ = 0;
        socket_ino_ = 0;
    }
    client_count_.store(0, std::memory_order_relaxed);
    mic_sub_count_.store(0, std::memory_order_relaxed);
}

void IpcServer::wake_loop_locked() {
    if (wake_pipe_[1] >= 0) {
        char b = 1;
        ssize_t r = ::write(wake_pipe_[1], &b, 1);
        (void)r;
    }
}

void IpcServer::broadcast(const std::string& json_line) {
    if (!running_.load(std::memory_order_acquire)) return;
    std::lock_guard<std::mutex> lk(bcast_mtx_);
    if (!running_.load(std::memory_order_acquire)) return;
    if (pending_bcasts_.size() < 1024) {
        pending_bcasts_.push_back({kSubEvents, json_line});
    } else {
        static std::atomic<uint64_t> s_drop_bcast{0};
        const uint64_t c = s_drop_bcast.fetch_add(1, std::memory_order_relaxed) + 1;
        if (c <= 5 || (c % 100) == 0) {
            LOONA_LOGW("hald.ipc", "pending_bcasts overflow (>1024), dropped total=%llu",
                       static_cast<unsigned long long>(c));
        }
    }
    wake_loop_locked();
}

void IpcServer::broadcast_mic(const std::string& json_line) {
    if (!running_.load(std::memory_order_acquire)) return;
    if (mic_sub_count_.load(std::memory_order_acquire) == 0) return;
    std::lock_guard<std::mutex> lk(bcast_mtx_);
    if (!running_.load(std::memory_order_acquire)) return;
    if (pending_bcasts_.size() < 1024) {
        pending_bcasts_.push_back({kSubMic, json_line});
        wake_loop_locked();
    }
}

size_t IpcServer::client_count() const {
    return client_count_.load(std::memory_order_relaxed);
}

size_t IpcServer::mic_subscriber_count() const {
    return mic_sub_count_.load(std::memory_order_acquire);
}

void IpcServer::enqueue_client_tx(Client& c, const std::string& line, bool is_broadcast) {
    // Never drop synchronous RPC replies! Only shed/disconnect slow subscribers exceeding 512 KiB.
    if (is_broadcast && (c.tx_buf.size() - c.tx_off > 524288U)) {
        LOONA_LOGW("hald.ipc", "Slow subscriber fd=%d TX backlog >512KiB; disconnecting to force clean resync", c.fd);
        c.tx_overflow = true;
        return;
    }
    c.tx_buf.append(line);
    if (line.empty() || line.back() != '\n') {
        c.tx_buf.push_back('\n');
    }
}

void IpcServer::serve_loop() {
    constexpr size_t kMaxClients = 64;
    std::vector<Client> clients;
    std::vector<struct pollfd> pfds;
    std::vector<PendingBcast> local_bcasts;
    char rbuf[4096];
    bool pause_accept = false;
    uint64_t next_client_id = 1;

    auto update_sub_counts = [&]() {
        size_t mcnt = 0;
        for (const auto& c : clients) {
            if (c.sub_mask & kSubMic) ++mcnt;
        }
        mic_sub_count_.store(mcnt, std::memory_order_release);
    };

    auto drain_bcasts = [&]() {
        local_bcasts.clear();
        {
            std::lock_guard<std::mutex> lk(bcast_mtx_);
            local_bcasts.swap(pending_bcasts_);
        }
        if (!local_bcasts.empty()) {
            for (auto& c : clients) {
                if (c.sub_mask == 0) continue;
                for (const auto& msg : local_bcasts) {
                    if ((c.sub_mask & msg.channel) == 0) continue;
                    enqueue_client_tx(c, msg.line, /*is_broadcast=*/true);
                }
            }
        }
    };

    while (running_.load(std::memory_order_acquire)) {
        drain_bcasts();

        pfds.clear();
        pfds.push_back({listen_fd_, pause_accept ? static_cast<short>(0) : static_cast<short>(POLLIN), 0});
        pfds.push_back({wake_pipe_[0], POLLIN, 0});
        for (const auto& c : clients) {
            short ev = 0;
            if (!c.read_eof) ev |= POLLIN;
            if (c.tx_off < c.tx_buf.size()) ev |= POLLOUT;
            pfds.push_back({c.fd, ev, 0});
        }
        pause_accept = false;

        int pr = ::poll(pfds.data(), static_cast<nfds_t>(pfds.size()), 100);
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (pr == 0) continue;

        // Drain wake pipe AND immediately enqueue pending broadcasts on the SAME poll wakeup
        // (eliminates double-poll syscall latency on every broadcast!)
        if (pfds[1].revents & POLLIN) {
            while (::read(wake_pipe_[0], rbuf, sizeof(rbuf)) > 0) {}
            drain_bcasts();
        }

        // Accept new clients (bounded by kMaxClients; handles EMFILE/ENFILE without 100% CPU spin)
        if (pfds[0].revents & POLLIN) {
            while (true) {
                int cfd = ::accept(listen_fd_, nullptr, nullptr);
                if (cfd < 0) {
                    if (errno == EMFILE || errno == ENFILE) {
                        pause_accept = true;
                    }
                    break;
                }
                if (clients.size() >= kMaxClients) {
                    ::close(cfd);
                    continue;
                }
                set_nonblock(cfd);
                set_cloexec(cfd);
                set_nosigpipe(cfd);
                Client c;
                c.fd = cfd;
                c.id = next_client_id++;
                c.rx_buf.reserve(1024);
                c.tx_buf.reserve(1024);
                clients.push_back(std::move(c));
            }
        }

        // Handle client I/O (keep pfd_idx strictly aligned with pre-accept pfds entries!)
        const size_t polled_end = pfds.size();
        size_t pfd_idx = 2;
        for (size_t i = 0; i < clients.size();) {
            const short rev = (pfd_idx < polled_end) ? pfds[pfd_idx].revents : 0;
            if (pfd_idx < polled_end) ++pfd_idx;

            bool dead = (rev & (POLLERR | POLLNVAL)) != 0 || clients[i].tx_overflow;
            if ((rev & POLLHUP) && !(rev & POLLIN)) {
                clients[i].read_eof = true;
            }

            if (!dead && !clients[i].read_eof && (rev & POLLIN)) {
                constexpr size_t kMaxRxLine = 2U * 1024U * 1024U; // 2 MiB max single line (fits large play_audio PCM)
                while (!dead) {
                    ssize_t n = ::read(clients[i].fd, rbuf, sizeof(rbuf));
                    if (n > 0) {
                        clients[i].rx_buf.append(rbuf, static_cast<size_t>(n));
                        // Drain complete lines immediately inside read loop so pipelined frames never trip RX cap
                        size_t nl = 0;
                        while (!dead && (nl = clients[i].rx_buf.find('\n', clients[i].rx_off)) != std::string::npos) {
                            std::string line = clients[i].rx_buf.substr(clients[i].rx_off, nl - clients[i].rx_off);
                            clients[i].rx_off = nl + 1;
                            if (!line.empty() && line.back() == '\r') line.pop_back();
                            if (line.empty()) continue;
                            uint8_t want_mask = clients[i].sub_mask;
                            std::string reply;
                            if (handler_) {
                                current_client_ = clients[i].id;
                                try {
                                    reply = handler_(line, want_mask);
                                } catch (...) {
                                    reply = "{\"ok\":false,\"err\":\"internal\"}";
                                }
                            } else {
                                reply = "{\"ok\":false}";
                            }
                            if (want_mask != clients[i].sub_mask) {
                                clients[i].sub_mask = want_mask;
                                update_sub_counts();
                            }
                            if (!reply.empty()) {
                                enqueue_client_tx(clients[i], reply, /*is_broadcast=*/false);
                            }
                        }
                        if (clients[i].rx_off == clients[i].rx_buf.size()) {
                            if (clients[i].rx_buf.capacity() > 65536U) {
                                std::string().swap(clients[i].rx_buf);
                                clients[i].rx_buf.reserve(1024);
                            } else {
                                clients[i].rx_buf.clear();
                            }
                            clients[i].rx_off = 0;
                        } else if (clients[i].rx_off >= 4096U) {
                            clients[i].rx_buf.erase(0, clients[i].rx_off);
                            clients[i].rx_off = 0;
                        }
                        if (clients[i].rx_buf.size() - clients[i].rx_off > kMaxRxLine) {
                            LOONA_LOGW("hald.ipc", "Client fd=%d exceeded %zu-byte single-line RX limit; dropping",
                                       clients[i].fd, kMaxRxLine);
                            dead = true;
                            break;
                        }
                    } else if (n == 0) {
                        clients[i].read_eof = true;
                        break;
                    } else {
                        if (errno == EAGAIN || errno == EWOULDBLOCK) break;
                        if (errno == EINTR) continue;
                        dead = true;
                        break;
                    }
                }
            }

            // Flush outgoing bytes using write cursor (avoids O(N) memmove on partial sends)
            if (!dead && clients[i].tx_off < clients[i].tx_buf.size()) {
                while (clients[i].tx_off < clients[i].tx_buf.size()) {
                    ssize_t w = ::send(clients[i].fd,
                                       clients[i].tx_buf.data() + clients[i].tx_off,
                                       clients[i].tx_buf.size() - clients[i].tx_off,
#ifdef MSG_NOSIGNAL
                                       MSG_NOSIGNAL
#else
                                       0
#endif
                    );
                    if (w > 0) {
                        clients[i].tx_off += static_cast<size_t>(w);
                    } else if (w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
                        break;
                    } else if (w < 0 && errno == EINTR) {
                        continue;
                    } else {
                        dead = true;
                        break;
                    }
                }
                if (clients[i].tx_off == clients[i].tx_buf.size()) {
                    if (clients[i].tx_buf.capacity() > 65536U) {
                        std::string().swap(clients[i].tx_buf);
                        clients[i].tx_buf.reserve(1024);
                    } else {
                        clients[i].tx_buf.clear();
                    }
                    clients[i].tx_off = 0;
                } else if (clients[i].tx_off >= 4096U) {
                    clients[i].tx_buf.erase(0, clients[i].tx_off);
                    clients[i].tx_off = 0;
                }
            }

            if (dead || (clients[i].read_eof && clients[i].tx_off >= clients[i].tx_buf.size())) {
                const bool was_mic = (clients[i].sub_mask & kSubMic) != 0;
                const uint64_t gone_id = clients[i].id;
                ::close(clients[i].fd);
                clients.erase(clients.begin() + static_cast<ptrdiff_t>(i));
                if (was_mic) update_sub_counts();
                if (on_client_closed_) {
                    try { on_client_closed_(gone_id); } catch (...) {}
                }
            } else {
                ++i;
            }
        }
        client_count_.store(clients.size(), std::memory_order_relaxed);
    }

    for (auto& c : clients) {
        if (c.fd >= 0) ::close(c.fd);
    }
    client_count_.store(0, std::memory_order_relaxed);
    mic_sub_count_.store(0, std::memory_order_release);
}

// ============================================================================
// IpcClient
// ============================================================================
IpcClient::~IpcClient() {
    close();
}

bool IpcClient::connect(const std::string& socket_path, int timeout_ms) {
    close();
    if (socket_path.empty() || socket_path.size() >= sizeof(sockaddr_un::sun_path)) return false;
    if (timeout_ms < 1) timeout_ms = 1;

    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    struct sockaddr_un addr {};
    addr.sun_family = AF_UNIX;
    std::strncpy(addr.sun_path, socket_path.c_str(), sizeof(addr.sun_path) - 1);

    while (true) {
        int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
        if (fd < 0) return false;
        set_nonblock(fd);
        set_cloexec(fd);
        set_nosigpipe(fd);

        int rc = ::connect(fd, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr));
        if (rc == 0) {
            fd_ = fd;
            rx_buf_.clear();
            rx_off_ = 0;
            return true;
        }
        if (errno == EINPROGRESS) {
            while (true) {
                auto rem = std::chrono::duration_cast<std::chrono::milliseconds>(
                               deadline - std::chrono::steady_clock::now())
                               .count();
                if (rem <= 0) break;
                struct pollfd pfd { fd, POLLOUT, 0 };
                int pr = ::poll(&pfd, 1, static_cast<int>(rem));
                if (pr < 0 && errno == EINTR) continue;
                if (pr > 0) {
                    int so_err = 0;
                    socklen_t slen = sizeof(so_err);
                    if (::getsockopt(fd, SOL_SOCKET, SO_ERROR, &so_err, &slen) == 0 && so_err == 0) {
                        fd_ = fd;
                        rx_buf_.clear();
                        rx_off_ = 0;
                        return true;
                    }
                }
                break;
            }
        }
        ::close(fd);
        if (std::chrono::steady_clock::now() >= deadline) return false;
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }
}

void IpcClient::close() {
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
    rx_buf_.clear();
    rx_off_ = 0;
}

bool IpcClient::send_line(const std::string& json_line, int timeout_ms) {
    if (fd_ < 0) return false;
    if (timeout_ms < 1) timeout_ms = 1;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    std::string wire = json_line;
    if (wire.empty() || wire.back() != '\n') wire.push_back('\n');
    size_t sent = 0;
    while (sent < wire.size()) {
        ssize_t n = ::send(fd_, wire.data() + sent, wire.size() - sent,
#ifdef MSG_NOSIGNAL
                           MSG_NOSIGNAL
#else
                           0
#endif
        );
        if (n > 0) {
            sent += static_cast<size_t>(n);
        } else if (n < 0 && errno == EINTR) {
            continue;
        } else if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            auto rem = std::chrono::duration_cast<std::chrono::milliseconds>(
                           deadline - std::chrono::steady_clock::now())
                           .count();
            if (rem <= 0) {
                close();
                return false;
            }
            struct pollfd pfd { fd_, POLLOUT, 0 };
            int pr = ::poll(&pfd, 1, static_cast<int>(rem));
            if (pr < 0 && errno == EINTR) continue;
            if (pr <= 0 || (pfd.revents & (POLLERR | POLLHUP | POLLNVAL))) {
                close();
                return false;
            }
        } else {
            close();
            return false;
        }
    }
    return true;
}

bool IpcClient::recv_line(std::string& out_line, int timeout_ms) {
    if (fd_ < 0) return false;
    if (timeout_ms < 1) timeout_ms = 1;
    constexpr size_t kMaxClientRxBytes = 524288U; // 512 KiB cap (prevents OOM DoS)
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    char tmp[2048];
    size_t scan_from = rx_off_;
    while (true) {
        size_t nl = rx_buf_.find('\n', scan_from);
        if (nl != std::string::npos) {
            out_line = rx_buf_.substr(rx_off_, nl - rx_off_);
            rx_off_ = nl + 1;
            if (rx_off_ == rx_buf_.size()) {
                rx_buf_.clear();
                rx_off_ = 0;
            } else if (rx_off_ >= 4096U) {
                rx_buf_.erase(0, rx_off_);
                rx_off_ = 0;
            }
            if (!out_line.empty() && out_line.back() == '\r') out_line.pop_back();
            return true;
        }
        scan_from = rx_buf_.size();
        auto rem = std::chrono::duration_cast<std::chrono::milliseconds>(
                       deadline - std::chrono::steady_clock::now())
                       .count();
        if (rem <= 0) return false;
        struct pollfd pfd { fd_, POLLIN, 0 };
        int pr = ::poll(&pfd, 1, static_cast<int>(rem));
        if (pr < 0) {
            if (errno == EINTR) continue;
            close();
            return false;
        }
        if (pr == 0) continue;
        if (pfd.revents & POLLIN) {
            ssize_t n = ::read(fd_, tmp, sizeof(tmp));
            if (n > 0) {
                if ((rx_buf_.size() - rx_off_) + static_cast<size_t>(n) > kMaxClientRxBytes) {
                    close();
                    return false;
                }
                rx_buf_.append(tmp, static_cast<size_t>(n));
            } else if (n == 0) {
                close();
                return false;
            } else if (errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK) {
                close();
                return false;
            }
        } else if (pfd.revents & (POLLERR | POLLHUP | POLLNVAL)) {
            close();
            return false;
        }
    }
}

bool IpcClient::request(const std::string& json_line, std::string& out_reply, int timeout_ms) {
    if (timeout_ms < 1) timeout_ms = 1;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    if (!send_line(json_line, timeout_ms)) return false;

    int64_t req_id = 0;
    const bool has_req_id = json_mini::get_int64(json_line, "id", req_id);
    while (true) {
        auto rem = std::chrono::duration_cast<std::chrono::milliseconds>(
                       deadline - std::chrono::steady_clock::now())
                       .count();
        if (rem <= 0) {
            // Close on timeout so any late reply can NEVER permanently desync subsequent RPCs!
            close();
            return false;
        }
        std::string line;
        if (!recv_line(line, static_cast<int>(rem))) {
            // recv_line timed out or disconnected -> ensure closed so stream stays clean
            close();
            return false;
        }
        if (!has_req_id) {
            out_reply = std::move(line);
            return true;
        }
        int64_t rep_id = 0;
        if (json_mini::get_int64(line, "id", rep_id) && rep_id == req_id) {
            out_reply = std::move(line);
            return true;
        }
        // Discard stale reply / interleaved event line and keep reading until deadline
    }
}

} // namespace loona_hal
