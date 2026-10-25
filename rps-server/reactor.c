#include "common.h"
#include "reactor.h"
#include "protocol.h"
#include "backend_pool.h"
#include "config.h"
#include "logger.h"
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

typedef enum {
    ACCEPTED,
    READING_REQUEST,
    CONNECTING_BACKEND,
    WRITING_BACKEND,
    READING_RESPONSE,
    WRITING_CLIENT,
    KEEP_ALIVE,
    TUNNEL,
    CLOSING,
    CLOSED
} state_t;
static const char* g_state_names[] = {"ACCEPTED",        "READING_REQUEST",  "CONNECTING_BACKEND",
                                      "WRITING_BACKEND", "READING_RESPONSE", "WRITING_CLIENT",
                                      "KEEP_ALIVE",      "TUNNEL",           "CLOSING",
                                      "CLOSED"};
typedef struct {
    int fd, registered;
    uint32_t events;
    uint64_t token;
    double read_since, write_since;
} endpoint_t;
typedef struct connection {
    endpoint_t client, backend;
    state_t state;
    buffer_t client_in, backend_in, client_out, backend_out;
    message_t request;
    framing_t request_frame, response_frame;
    int backend_reusable;
    int parsed, count, keep_alive, response_header, response_done, closed, connecting, ws_reserved;
    char client_ip[INET_ADDRSTRLEN], peer[64];
    backend_t route;
    double last_activity, connect_started;
    int client_read_paused, backend_read_paused;
    struct connection* next;
} connection_t;
typedef struct {
    int epfd, listener, count, ws_count;
    uint64_t next_token;
    connection_t* connections;
    const rps_server_config_t* config;
} reactor_t;
static double now_seconds(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + (double)t.tv_nsec / 1e9;
}
/* A modest kernel send queue makes backpressure visible in this teaching version.
   Linux doubles SO_SNDBUF internally; this is not a throughput tuning claim. */
static int bounded_send_queue(int fd) {
    int size = 16 * 1024;
    return setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &size, sizeof(size));
}

static void connection_log(connection_t* connection, const char* reason, int error) {
    LOG_INFO("CONNECTION",
             "client_fd=%d backend_fd=%d client=%s backend=%s:%d state=%s errno=%d reason=%s",
             connection->client.fd, connection->backend.fd, connection->peer, connection->route.ip,
             connection->route.port, g_state_names[connection->state], error, reason);
}

static void endpoint_close(reactor_t* reactor, connection_t* connection, endpoint_t* endpoint,
                           const char* reason) {
    if (endpoint->fd < 0) {
        return;
    }
    connection_log(connection, reason, 0);
    if (endpoint->registered && epoll_ctl(reactor->epfd, EPOLL_CTL_DEL, endpoint->fd, NULL) < 0) {
        connection_log(connection, "epoll DEL failed", errno);
    }
    endpoint->registered = 0;
    endpoint->events = 0;
    endpoint->token = 0;
    if (endpoint == &connection->backend) {
        backend_pool_forget(endpoint->fd);
    }
    close(endpoint->fd);
    endpoint->fd = -1;
}

static void connection_close(reactor_t* reactor, connection_t* connection, const char* reason,
                             int error) {
    if (connection->closed) {
        return;
    }
    connection->state = CLOSING;
    connection_log(connection, reason, error);
    if (connection->ws_reserved) {
        connection_log(connection, "WebSocket tunnel closed", 0);
    }
    endpoint_close(reactor, connection, &connection->client, "client close");
    endpoint_close(reactor, connection, &connection->backend, "backend close");
    if (connection->ws_reserved) {
        reactor->ws_count--;
        connection->ws_reserved = 0;
    }
    connection->connecting = 0;
    connection->closed = 1;
    connection->state = CLOSED;
}
/* No epoll event contains a heap pointer. Tokens never repeat, even when fd numbers do. */
static int set_interest(reactor_t* reactor, connection_t* connection, endpoint_t* endpoint,
                        uint32_t events) {
    if (endpoint->fd < 0 || connection->closed) {
        return 0;
    }
    /* While HTTP owns a backend, keep watching client disconnects. For a paused
       streaming source, remove all interests so LT HUP cannot busy-loop. */
    if (!events && (endpoint == &connection->backend || connection->state == TUNNEL)) {
        if (endpoint->registered &&
            epoll_ctl(reactor->epfd, EPOLL_CTL_DEL, endpoint->fd, NULL) < 0) {
            connection_close(reactor, connection, "pause epoll DEL failed", errno);
            return -1;
        }
        endpoint->registered = 0;
        endpoint->events = 0;
        endpoint->token = 0;
        return 0;
    }
    double now = now_seconds();
    if (!(endpoint->events & EPOLLIN) || !(events & EPOLLIN)) {
        endpoint->read_since = now;
    }
    if (!(endpoint->events & EPOLLOUT) || !(events & EPOLLOUT)) {
        endpoint->write_since = now;
    }
    events |= EPOLLRDHUP;
    if (endpoint->registered && endpoint->events == events) {
        return 0;
    }
    if (!endpoint->registered) {
        endpoint->token = ++reactor->next_token;
    }
    struct epoll_event ev = {.events = events, .data.u64 = endpoint->token};
    if (epoll_ctl(reactor->epfd, endpoint->registered ? EPOLL_CTL_MOD : EPOLL_CTL_ADD, endpoint->fd,
                  &ev) < 0) {
        connection_close(reactor, connection, "epoll ADD/MOD failed", errno);
        return -1;
    }
    endpoint->registered = 1;
    endpoint->events = events;
    return 0;
}
/* Hysteresis avoids toggling epoll interests on every small write. */
static void update_read_pause(int* paused, size_t queued) {
    if (queued >= QUEUE_LIMIT - 8192) {
        *paused = 1;
    } else if (queued <= QUEUE_LIMIT / 2) {
        *paused = 0;
    }
}

static void refresh_interests(reactor_t* reactor, connection_t* connection) {
    if (connection->closed) {
        return;
    }
    update_read_pause(&connection->client_read_paused,
                      buffer_size(&connection->backend_out) + buffer_size(&connection->client_in));
    update_read_pause(&connection->backend_read_paused,
                      buffer_size(&connection->client_out) + buffer_size(&connection->backend_in));
    uint32_t client_events = 0, backend_events = 0;
    if (connection->state == READING_REQUEST || connection->state == ACCEPTED ||
        connection->state == KEEP_ALIVE) {
        client_events |= EPOLLIN;
    }
    if ((connection->state == CONNECTING_BACKEND || connection->state == WRITING_BACKEND) &&
        !connection->request.websocket && !connection->request_frame.done &&
        buffer_size(&connection->client_in) < QUEUE_LIMIT && !connection->client_read_paused) {
        client_events |= EPOLLIN;
    }
    if (connection->state == TUNNEL && !connection->client_read_paused) {
        client_events |= EPOLLIN;
    }
    if (buffer_size(&connection->client_out)) {
        client_events |= EPOLLOUT;
    }
    if (connection->connecting) {
        backend_events |= EPOLLOUT; /* connect completion is the sole no-data exception */
    } else {
        if (buffer_size(&connection->backend_out)) {
            backend_events |= EPOLLOUT;
        }
        if ((connection->state == READING_RESPONSE || connection->state == TUNNEL) &&
            !connection->backend_read_paused && !connection->response_done) {
            backend_events |= EPOLLIN;
        }
    }
    set_interest(reactor, connection, &connection->client, client_events);
    set_interest(reactor, connection, &connection->backend, backend_events);
}

static void error_response(reactor_t* reactor, connection_t* connection, int status,
                           const char* reason) {
    if (connection->closed) {
        return;
    }
    connection_log(connection, reason, 0);
    endpoint_close(reactor, connection, &connection->backend, "error backend close");
    connection->connecting = 0;
    buffer_free(&connection->backend_out);
    buffer_free(&connection->backend_in);
    /* Once a final response began, appending an error would corrupt HTTP framing. */
    if (connection->response_header) {
        connection_close(reactor, connection, reason, 0);
        return;
    }
    buffer_free(&connection->client_out);
    char wire[512];
    int n = snprintf(wire, sizeof(wire),
                     "HTTP/1.1 %d %s\r\nContent-Length: %zu\r\nConnection: "
                     "close\r\n\r\n%s",
                     status, reason, strlen(reason), reason);
    if (n < 0 || (size_t)n >= sizeof(wire) ||
        buffer_append(&connection->client_out, wire, (size_t)n) < 0) {
        connection_close(reactor, connection, "error response allocation", ENOMEM);
        return;
    }
    connection->keep_alive = 0;
    connection->response_done = 1;
    connection->state = WRITING_CLIENT;
}

static void backend_connected(connection_t* connection) {
    connection->connecting = 0;
    connection->state = WRITING_BACKEND;
    connection_log(connection, "backend connect complete", 0);
}

static void start_backend(reactor_t* reactor, connection_t* connection) {
    connection->route = route_match(connection->request.path);
    if (!connection->route.ip[0]) {
        error_response(reactor, connection, 404, "Not Found");
        return;
    }
    if (connection->request.websocket) {
        if (reactor->ws_count >= reactor->config->max_websocket_connections) {
            error_response(reactor, connection, 503, "Service Unavailable");
            return;
        }
        reactor->ws_count++;
        connection->ws_reserved = 1;
    }
    if (http_request_wire(&connection->request, &connection->route, connection->client_ip,
                          &connection->backend_out) < 0) {
        error_response(reactor, connection, 502, "Bad Gateway");
        return;
    }
    if (!connection->request.websocket) {
        connection->backend.fd = backend_pool_take(&connection->route, now_seconds());
        if (connection->backend.fd >= 0) {
            backend_connected(connection);
            return;
        }
    }
    connection->backend.fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (connection->backend.fd < 0) {
        connection_log(connection, "backend socket failed", errno);
        error_response(reactor, connection, 502, "Bad Gateway");
        return;
    }
    if (!connection->request.websocket) {
        backend_pool_track(&connection->route, connection->backend.fd);
    }
    if (bounded_send_queue(connection->backend.fd) < 0) {
        connection_log(connection, "backend SO_SNDBUF failed", errno);
        error_response(reactor, connection, 502, "Bad Gateway");
        return;
    }
    struct sockaddr_in addr = {.sin_family = AF_INET,
                               .sin_port = htons((uint16_t)connection->route.port)};
    if (inet_pton(AF_INET, connection->route.ip, &addr.sin_addr) != 1) {
        error_response(reactor, connection, 502, "Bad Gateway");
        return;
    }
    connection->connect_started = now_seconds();
    connection->state = CONNECTING_BACKEND;
    connection_log(connection, "backend connect start", 0);
    int rc = connect(connection->backend.fd, (struct sockaddr*)&addr, sizeof(addr));
    if (rc == 0) {
        backend_connected(connection);
    } else if (errno == EINPROGRESS || errno == EINTR) {
        connection->connecting = 1;
    } else {
        connection_log(connection, "backend connect failed", errno);
        error_response(reactor, connection, 502, "Bad Gateway");
    }
}
/* Move only the current request body; leave pipelined bytes for the next request. */
static void pump_request(reactor_t* reactor, connection_t* connection) {
    size_t available = buffer_size(&connection->client_in);
    size_t room = QUEUE_LIMIT - buffer_size(&connection->backend_out);
    if (available > room) {
        available = room;
    }
    size_t used = available;
    if (!connection->request.websocket &&
        framing_feed(&connection->request_frame,
                     connection->client_in.data
                         ? connection->client_in.data + connection->client_in.off
                         : NULL,
                     available, &used, UINT64_MAX) < 0) {
        error_response(reactor, connection, 400, "Bad Request");
        return;
    }
    if (used && buffer_append(&connection->backend_out,
                              connection->client_in.data + connection->client_in.off, used) < 0) {
        connection_close(reactor, connection, "request buffer allocation", ENOMEM);
        return;
    }
    buffer_consume(&connection->client_in, used);
}

static void process_request(reactor_t* reactor, connection_t* connection) {
    if (connection->closed) {
        return;
    }
    if (connection->parsed) {
        if (connection->state == CONNECTING_BACKEND || connection->state == WRITING_BACKEND) {
            pump_request(reactor, connection);
        }
        return;
    }
    if (connection->state != READING_REQUEST && connection->state != KEEP_ALIVE &&
        connection->state != ACCEPTED) {
        return;
    }
    if (!buffer_size(&connection->client_in)) {
        return;
    }
    connection->state = READING_REQUEST;
    size_t header = http_header_size(&connection->client_in);
    if (!header) {
        if (buffer_size(&connection->client_in) >= MAX_HEADER_SIZE) {
            error_response(reactor, connection, 431, "Request Header Fields Too Large");
        }
        return;
    }
    if (header > MAX_HEADER_SIZE) {
        error_response(reactor, connection, 431, "Request Header Fields Too Large");
        return;
    }
    if (http_parse(connection->client_in.data + connection->client_in.off, header, 0,
                   &connection->request) < 0) {
        error_response(reactor, connection, 400, "Bad Request");
        return;
    }
    connection->parsed = 1;
    connection->count++;
    connection->keep_alive =
        connection->request.keep_alive && connection->count < MAX_KEEP_ALIVE_REQUESTS;
    framing_init(&connection->request_frame, &connection->request,
                 !connection->request.has_length && !connection->request.chunked);
    const char* expect = http_header(&connection->request, "Expect");
    if (expect && strcasecmp(expect, "100-continue")) {
        error_response(reactor, connection, 417, "Expectation Failed");
        return;
    }
    buffer_consume(&connection->client_in, header);
    start_backend(reactor, connection);
    if (connection->closed || connection->response_done) {
        return;
    }
    if (expect) {
        const char* wire = "HTTP/1.1 100 Continue\r\n\r\n";
        if (buffer_append(&connection->client_out, wire, strlen(wire)) < 0) {
            connection_close(reactor, connection, "continue allocation", ENOMEM);
            return;
        }
    }
    pump_request(reactor, connection);
}

static void complete_response(reactor_t* reactor, connection_t* connection) {
    connection->response_done = 1;
    connection->state = WRITING_CLIENT;
    if (connection->backend_reusable && !buffer_size(&connection->backend_in) &&
        connection->backend.fd >= 0) {
        int fd = connection->backend.fd;
        if (connection->backend.registered &&
            epoll_ctl(reactor->epfd, EPOLL_CTL_DEL, fd, NULL) < 0) {
            endpoint_close(reactor, connection, &connection->backend, "pool detach failed");
            return;
        }
        connection->backend = (endpoint_t){.fd = -1};
        backend_pool_release(fd, now_seconds());
    } else {
        endpoint_close(reactor, connection, &connection->backend, "response boundary reached");
    }
}

static void process_backend(reactor_t* reactor, connection_t* connection) {
    if (connection->closed) {
        return;
    }
    if (connection->state == TUNNEL) {
        size_t n = buffer_size(&connection->backend_in);
        if (buffer_append(&connection->client_out,
                          connection->backend_in.data + connection->backend_in.off, n) < 0) {
            connection_close(reactor, connection, "tunnel buffer limit", ENOBUFS);
            return;
        }
        buffer_consume(&connection->backend_in, n);
        return;
    }
    while (!connection->response_header) {
        size_t h = http_header_size(&connection->backend_in);
        if (!h) {
            if (buffer_size(&connection->backend_in) >= MAX_HEADER_SIZE) {
                error_response(reactor, connection, 502, "Bad Gateway");
            }
            return;
        }
        if (QUEUE_LIMIT - buffer_size(&connection->client_out) < h + 1024) {
            return;
        }
        message_t m;
        char* raw = connection->backend_in.data + connection->backend_in.off;
        if (http_parse(raw, h, 1, &m) < 0) {
            error_response(reactor, connection, 502, "Bad Gateway");
            return;
        }
        if (m.status >= 100 && m.status < 200 && m.status != 101) {
            if (buffer_append(&connection->client_out, raw, h) < 0) {
                connection_close(reactor, connection, "interim buffer limit", ENOBUFS);
                return;
            }
            buffer_consume(&connection->backend_in, h);
            continue;
        }
        if (m.status == 101 && (!connection->request.websocket || !m.websocket)) {
            error_response(reactor, connection, 502, "Bad Gateway");
            return;
        }
        if (connection->request.websocket && m.status != 101) {
            error_response(reactor, connection, 502, "Bad Gateway");
            return;
        }
        int no_body =
            !strcasecmp(connection->request.method, "HEAD") || m.status == 204 || m.status == 304;
        connection->backend_reusable =
            m.status != 101 && m.keep_alive && (no_body || m.has_length || m.chunked);
        framing_init(&connection->response_frame, &m, no_body);
        if (connection->response_frame.eof_body && !no_body) {
            connection->keep_alive = 0;
        }
        char* line = memmem(raw, h, "\r\n", 2);
        if (!line || buffer_append(&connection->client_out, raw, (size_t)(line - raw) + 2) < 0 ||
            http_response_wire(&m, connection->keep_alive, &connection->client_out) < 0) {
            error_response(reactor, connection, 502, "Bad Gateway");
            return;
        }
        buffer_consume(&connection->backend_in, h);
        connection->response_header = 1;
        if (m.status == 101) {
            connection->state = TUNNEL;
            connection->backend_out.limit = QUEUE_LIMIT;
            connection_log(connection, "WebSocket tunnel established", 0);
            process_backend(reactor, connection);
            return;
        }
    }
    size_t available = buffer_size(&connection->backend_in),
           space = QUEUE_LIMIT - buffer_size(&connection->client_out), used = 0;
    if (available > space) {
        available = space;
    }
    int rc = framing_feed(&connection->response_frame,
                          connection->backend_in.data + connection->backend_in.off, available,
                          &used, UINT64_MAX);
    if (rc < 0) {
        connection_close(reactor, connection,
                         rc == -2 ? "response buffer/total limit" : "malformed chunked response",
                         0);
        return;
    }
    if (buffer_append(&connection->client_out,
                      connection->backend_in.data + connection->backend_in.off, used) < 0) {
        connection_close(reactor, connection, "response buffer limit", ENOBUFS);
        return;
    }
    buffer_consume(&connection->backend_in, used);
    if (connection->response_frame.done) {
        complete_response(reactor, connection);
    }
}

static void finished_write(reactor_t* reactor, connection_t* connection) {
    if (connection->closed || !connection->response_done || buffer_size(&connection->client_out)) {
        return;
    }
    if (connection->ws_reserved) {
        connection_log(connection, "WebSocket tunnel closed", 0);
    } else {
        connection_log(connection, "HTTP request complete", 0);
        LOG_INFO("HTTP",
                 "client_fd=%d client=%s request=%d method=%s path=%s request_bytes=%llu "
                 "response_bytes=%llu",
                 connection->client.fd, connection->peer, connection->count,
                 connection->request.method, connection->request.path,
                 (unsigned long long)connection->request_frame.total,
                 (unsigned long long)connection->response_frame.total);
    }
    if (!connection->keep_alive) {
        connection_close(reactor, connection, "HTTP connection close", 0);
        return;
    }
    connection->state = KEEP_ALIVE;
    connection->parsed = 0;
    connection->response_header = connection->response_done = connection->backend_reusable = 0;
    memset(&connection->request_frame, 0, sizeof(connection->request_frame));
    memset(&connection->response_frame, 0, sizeof(connection->response_frame));
    buffer_free(&connection->backend_in);
    buffer_free(&connection->backend_out);
    connection->last_activity = now_seconds();
    /* A pipelined request may already be buffered, without a new EPOLLIN. */
    process_request(reactor, connection);
}

static void write_ready(reactor_t* reactor, connection_t* connection, int backend) {
    endpoint_t* endpoint = backend ? &connection->backend : &connection->client;
    buffer_t* buffer = backend ? &connection->backend_out : &connection->client_out;
    size_t budget = QUEUE_LIMIT;
    while (buffer_size(buffer) && budget && !connection->closed) {
        size_t n = buffer_size(buffer);
        if (n > budget) {
            n = budget;
        }
        ssize_t sent = send(endpoint->fd, buffer->data + buffer->off, n, MSG_NOSIGNAL);
        if (sent > 0) {
            buffer_consume(buffer, (size_t)sent);
            budget -= (size_t)sent;
            connection->last_activity = now_seconds();
            endpoint->write_since = connection->last_activity;
            continue;
        }
        if (sent < 0 && errno == EINTR) {
            continue;
        }
        if (sent < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            connection_log(connection, "send would block; wait EPOLLOUT", errno);
            return;
        }
        connection_close(reactor, connection, "send failed", sent < 0 ? errno : 0);
        return;
    }
    if (backend && connection->state == WRITING_BACKEND) {
        pump_request(reactor, connection);
        if (!connection->closed && !buffer_size(buffer) &&
            (connection->request.websocket || connection->request_frame.done)) {
            connection->state = READING_RESPONSE;
        }
    }
    if (!backend) {
        if (connection->state == READING_RESPONSE && buffer_size(&connection->backend_in)) {
            process_backend(reactor, connection);
        }
        finished_write(reactor, connection);
    }
}

static void read_ready(reactor_t* reactor, connection_t* connection, int backend) {
    endpoint_t* endpoint = backend ? &connection->backend : &connection->client;
    char bytes[8192];
    size_t budget = QUEUE_LIMIT;
    while (budget && !connection->closed && endpoint->fd >= 0) {
        buffer_t* buffer = backend                       ? &connection->backend_in
                           : connection->state == TUNNEL ? &connection->backend_out
                                                         : &connection->client_in;
        size_t capacity = buffer->limit - buffer_size(buffer);
        if (backend || connection->state == TUNNEL) {
            buffer_t* destination = backend ? &connection->client_out : &connection->backend_out;
            size_t room = QUEUE_LIMIT - buffer_size(destination);
            if (backend && room > buffer_size(&connection->backend_in)) {
                room -= buffer_size(&connection->backend_in);
            } else if (backend) {
                room = 0;
            }
            if (capacity > room) {
                capacity = room;
            }
        }
        if (!capacity) {
            return; /* Backpressure: refresh removes this source's EPOLLIN. */
        }
        size_t want = sizeof(bytes);
        if (want > capacity) {
            want = capacity;
        }
        if (want > budget) {
            want = budget;
        }
        ssize_t n = recv(endpoint->fd, bytes, want, 0);
        if (n > 0) {
            connection->last_activity = now_seconds();
            endpoint->read_since = connection->last_activity;
            budget -= (size_t)n;
            if (buffer_append(buffer, bytes, (size_t)n) < 0) {
                connection_close(reactor, connection, "receive buffer allocation/limit", ENOMEM);
                return;
            }
            if (backend) {
                process_backend(reactor, connection);
            } else if (connection->state != TUNNEL) {
                process_request(reactor, connection);
            }
            if (connection->closed ||
                (backend && connection->state != READING_RESPONSE && connection->state != TUNNEL) ||
                (!backend && connection->state != READING_REQUEST && connection->state != TUNNEL &&
                 !((connection->state == CONNECTING_BACKEND ||
                    connection->state == WRITING_BACKEND) &&
                   !connection->request.websocket && !connection->request_frame.done))) {
                return;
            }
            continue;
        }
        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            return;
        }
        if (n == 0 && backend && connection->state == READING_RESPONSE &&
            connection->response_header && connection->response_frame.eof_body) {
            complete_response(reactor, connection);
            return;
        }
        if (n == 0 && backend && connection->state == TUNNEL) {
            /* Preserve already received final tunnel bytes while closing the backend. */
            connection_log(connection, "WebSocket backend EOF; draining client queue", 0);
            connection->keep_alive = 0;
            complete_response(reactor, connection);
            return;
        }
        if (backend && !connection->response_header) {
            error_response(reactor, connection, 502, "Bad Gateway");
        } else {
            connection_close(reactor, connection,
                             n == 0 ? (backend ? "backend EOF" : "client EOF") : "recv failed",
                             n < 0 ? errno : 0);
        }
        return;
    }
}

static void handle_event(reactor_t* reactor, connection_t* connection, int backend, uint32_t ev) {
    endpoint_t* endpoint = backend ? &connection->backend : &connection->client;
    if (connection->closed || endpoint->fd < 0) {
        return;
    }
    if (backend && connection->connecting && (ev & (EPOLLOUT | EPOLLERR | EPOLLHUP | EPOLLRDHUP))) {
        int error = 0;
        socklen_t len = sizeof(error);
        if (getsockopt(endpoint->fd, SOL_SOCKET, SO_ERROR, &error, &len) < 0) {
            error = errno;
        }
        if (error) {
            connection_log(connection, "backend connect failed", error);
            error_response(reactor, connection, 502, "Bad Gateway");
            refresh_interests(reactor, connection);
            return;
        }
        backend_connected(connection);
    }
    if (ev & EPOLLERR) {
        int error = 0;
        socklen_t len = sizeof(error);
        if (getsockopt(endpoint->fd, SOL_SOCKET, SO_ERROR, &error, &len) < 0) {
            error = errno;
        }
        connection_log(connection, "socket EPOLLERR", error);
        if (backend && !connection->response_header) {
            error_response(reactor, connection, 502, "Bad Gateway");
        } else {
            connection_close(reactor, connection, "socket EPOLLERR", error);
        }
        refresh_interests(reactor, connection);
        return;
    }
    if ((ev & EPOLLOUT) && !connection->connecting) {
        write_ready(reactor, connection, backend);
    }
    if (!connection->closed && endpoint->fd >= 0 && (ev & EPOLLIN)) {
        read_ready(reactor, connection, backend);
    }
    /* HUP can arrive with unread final bytes. Drain only when buffer capacity permits.
       A paused source is detached from epoll below until its destination drains. */
    if (!connection->closed && endpoint->fd >= 0 && (ev & (EPOLLHUP | EPOLLRDHUP))) {
        if (!backend) {
            connection_close(reactor, connection, "client hangup", 0);
        } else if (connection->state == TUNNEL &&
                   buffer_size(&connection->client_out) < QUEUE_LIMIT - 8192) {
            read_ready(reactor, connection, 1);
        } else if (connection->state == READING_RESPONSE &&
                   buffer_size(&connection->client_out) < QUEUE_LIMIT - 8192) {
            read_ready(reactor, connection, 1);
        } else if (connection->state == WRITING_BACKEND) {
            error_response(reactor, connection, 502, "Bad Gateway");
        }
    }
    refresh_interests(reactor, connection);
}

static void accept_ready(reactor_t* reactor) {
    for (int budget = 0; budget < 64 && running; budget++) {
        struct sockaddr_in peer;
        socklen_t len = sizeof(peer);
        int fd =
            accept4(reactor->listener, (struct sockaddr*)&peer, &len, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (fd < 0) {
            if (errno == EINTR) {
                budget--;
                continue;
            }
            if (errno != EAGAIN && errno != EWOULDBLOCK) {
                LOG_ERROR("ACCEPT", "fd=%d errno=%d", reactor->listener, errno);
            }
            return;
        }
        /* queue_capacity is reused as a total active-client cap, not a work queue. */
        if (reactor->count >= reactor->config->queue_capacity) {
            LOG_WARN("ACCEPT", "fd=%d connection limit", fd);
            close(fd);
            continue;
        }
        if (bounded_send_queue(fd) < 0) {
            LOG_ERROR("ACCEPT", "fd=%d SO_SNDBUF errno=%d", fd, errno);
            close(fd);
            continue;
        }
        connection_t* connection = calloc(1, sizeof(*connection));
        if (!connection) {
            LOG_ERROR("ACCEPT", "fd=%d allocation failed", fd);
            close(fd);
            continue;
        }
        connection->client.fd = fd;
        connection->backend.fd = -1;
        connection->state = ACCEPTED;
        connection->client_in.limit = connection->backend_out.limit = QUEUE_LIMIT;
        connection->backend_in.limit = connection->client_out.limit = QUEUE_LIMIT;
        connection->last_activity = now_seconds();
        inet_ntop(AF_INET, &peer.sin_addr, connection->client_ip, sizeof(connection->client_ip));
        snprintf(connection->peer, sizeof(connection->peer), "%s:%d", connection->client_ip,
                 ntohs(peer.sin_port));
        connection->next = reactor->connections;
        reactor->connections = connection;
        reactor->count++;
        connection_log(connection, "new client", 0);
        refresh_interests(reactor, connection);
    }
}

static void collect_closed(reactor_t* reactor) {
    connection_t** p = &reactor->connections;
    while (*p) {
        connection_t* connection = *p;
        if (!connection->closed) {
            p = &connection->next;
            continue;
        }
        *p = connection->next;
        buffer_free(&connection->client_in);
        buffer_free(&connection->backend_in);
        buffer_free(&connection->client_out);
        buffer_free(&connection->backend_out);
        free(connection);
        reactor->count--;
    }
}

static void timeout_check(reactor_t* reactor) {
    double now = now_seconds();
    backend_pool_expire(now);
    for (connection_t* connection = reactor->connections; connection;
         connection = connection->next) {
        if (connection->closed) {
            continue;
        }
        if (connection->connecting &&
            now - connection->connect_started >= reactor->config->connect_timeout) {
            error_response(reactor, connection, 504, "Gateway Timeout");
        } else if (connection->state != TUNNEL) {
            endpoint_t* client = &connection->client;
            endpoint_t* backend = &connection->backend;
            int client_read_timeout =
                (client->events & EPOLLIN) && now - client->read_since >= KEEP_ALIVE_TIMEOUT;
            int backend_read_timeout =
                (backend->events & EPOLLIN) &&
                now - backend->read_since >=
                    (connection->request.websocket ? KEEP_ALIVE_TIMEOUT : BACKEND_READ_TIMEOUT);
            int write_timeout =
                ((client->events & EPOLLOUT) && now - client->write_since >= SEND_TIMEOUT) ||
                (!connection->connecting && (backend->events & EPOLLOUT) &&
                 now - backend->write_since >= SEND_TIMEOUT);
            if (backend_read_timeout && !connection->response_header) {
                error_response(reactor, connection, 502, "Bad Gateway");
            } else if (client_read_timeout || backend_read_timeout || write_timeout) {
                connection_close(reactor, connection, "I/O timeout", 0);
            }
        }
        refresh_interests(reactor, connection);
    }
}

int reactor_run(const rps_server_config_t* config) {
    reactor_t reactor = {.epfd = -1, .listener = -1, .next_token = 1, .config = config};
    int result = -1, option = 1;
    if (backend_pool_init(config->backend_pool_size) < 0) {
        goto cleanup;
    }
    reactor.epfd = epoll_create1(EPOLL_CLOEXEC);
    reactor.listener = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (reactor.epfd < 0 || reactor.listener < 0) {
        goto cleanup;
    }
    struct sockaddr_in addr = {.sin_family = AF_INET,
                               .sin_port = htons((uint16_t)config->listen_port)};
    if (inet_pton(AF_INET, config->listen_ip, &addr.sin_addr) != 1) {
        goto cleanup;
    }
    if (setsockopt(reactor.listener, SOL_SOCKET, SO_REUSEADDR, &option, sizeof(option)) < 0 ||
        bind(reactor.listener, (struct sockaddr*)&addr, sizeof(addr)) < 0 ||
        listen(reactor.listener, 1024) < 0) {
        goto cleanup;
    }
    struct epoll_event listen_event = {.events = EPOLLIN, .data.u64 = 1};
    if (epoll_ctl(reactor.epfd, EPOLL_CTL_ADD, reactor.listener, &listen_event) < 0) {
        goto cleanup;
    }
    LOG_INFO("RPS",
             "epoll LT listening %s:%d fd=%d; worker_count ignored; backend pool enabled; "
             "queue_capacity=active client cap",
             config->listen_ip, config->listen_port, reactor.listener);
    result = 0;
    while (running) {
        struct epoll_event events[128];
        int n = epoll_wait(reactor.epfd, events, 128, 200);
        if (n < 0) {
            if (errno == EINTR) {
                continue;
            }
            LOG_ERROR("EPOLL", "epoll_wait errno=%d", errno);
            result = -1;
            break;
        }
        for (int i = 0; i < n && running; i++) {
            uint64_t token = events[i].data.u64;
            if (token == 1) {
                accept_ready(&reactor);
                continue;
            }
            for (connection_t* connection = reactor.connections; connection;
                 connection = connection->next) {
                if (connection->closed) {
                    continue;
                }
                if (token == connection->client.token || token == connection->backend.token) {
                    handle_event(&reactor, connection, token == connection->backend.token,
                                 events[i].events);
                    break;
                }
            }
        }
        timeout_check(&reactor);
        collect_closed(&reactor);
    }
cleanup:
    if (result < 0) {
        LOG_ERROR("RPS", "reactor initialization/run failed errno=%d", errno);
    }
    if (reactor.listener >= 0) {
        if (reactor.epfd >= 0) {
            epoll_ctl(reactor.epfd, EPOLL_CTL_DEL, reactor.listener, NULL);
        }
        close(reactor.listener);
        reactor.listener = -1;
    }
    for (connection_t* connection = reactor.connections; connection;
         connection = connection->next) {
        connection_close(&reactor, connection, "server shutdown", 0);
    }
    collect_closed(&reactor);
    backend_pool_destroy();
    if (reactor.epfd >= 0) {
        close(reactor.epfd);
    }
    LOG_INFO("RPS", "Server shutdown complete");
    return result;
}
