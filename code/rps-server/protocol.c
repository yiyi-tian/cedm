#define _POSIX_C_SOURCE 200809L
#define _GNU_SOURCE

#include "protocol.h"

#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

#include "backend_pool.h"
#include "config.h"
#include "logger.h"

typedef struct websocket_tunnel {
    int client_fd;
    int backend_fd;
    pthread_mutex_t state_mutex;
    int stopped;
    struct websocket_tunnel* next;
} websocket_tunnel_t;

typedef struct {
    websocket_tunnel_t* tunnel;
    int source_fd;
    int destination_fd;
    const char* direction;
    long bytes_transferred;
    int failed;
} tunnel_direction_t;

static pthread_mutex_t g_tunnel_mutex = PTHREAD_MUTEX_INITIALIZER;
static websocket_tunnel_t* g_active_tunnels = NULL;
static pthread_mutex_t g_ws_capacity_mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_ws_capacity_cond = PTHREAD_COND_INITIALIZER;
static int g_ws_active_sessions = 0;
static int g_ws_max_sessions = DEFAULT_MAX_WEBSOCKET_CONNECTIONS;

typedef struct {
    int client_fd;
    int backend_fd;
    pthread_mutex_t mutex;
    pthread_cond_t cond;
    int start;
    int abort;
} websocket_session_t;

typedef struct active_socket {
    int fd;
    struct active_socket* next;
} active_socket_t;

static pthread_mutex_t g_active_socket_mutex = PTHREAD_MUTEX_INITIALIZER;
static active_socket_t* g_active_sockets = NULL;

static int register_active_socket(active_socket_t* entry, int fd) {
    pthread_mutex_lock(&g_active_socket_mutex);
    if (!running) {
        pthread_mutex_unlock(&g_active_socket_mutex);
        return -1;
    }
    entry->fd = fd;
    entry->next = g_active_sockets;
    g_active_sockets = entry;
    pthread_mutex_unlock(&g_active_socket_mutex);
    return 0;
}

static void unregister_active_socket(active_socket_t* entry) {
    pthread_mutex_lock(&g_active_socket_mutex);
    active_socket_t** current = &g_active_sockets;
    while (*current) {
        if (*current == entry) {
            *current = entry->next;
            break;
        }
        current = &(*current)->next;
    }
    pthread_mutex_unlock(&g_active_socket_mutex);
}

void shutdown_active_connections(void) {
    pthread_mutex_lock(&g_active_socket_mutex);
    for (active_socket_t* entry = g_active_sockets; entry; entry = entry->next)
        shutdown(entry->fd, SHUT_RDWR);
    pthread_mutex_unlock(&g_active_socket_mutex);
}

static void* websocket_session_main(void* arg);

void configure_websocket_limit(int maximum) {
    pthread_mutex_lock(&g_ws_capacity_mutex);
    g_ws_max_sessions = maximum;
    pthread_mutex_unlock(&g_ws_capacity_mutex);
}

void wait_for_websocket_sessions(void) {
    pthread_mutex_lock(&g_ws_capacity_mutex);
    while (g_ws_active_sessions > 0) pthread_cond_wait(&g_ws_capacity_cond, &g_ws_capacity_mutex);
    pthread_mutex_unlock(&g_ws_capacity_mutex);
}

static websocket_session_t* create_websocket_session(int client_fd, int backend_fd) {
    pthread_mutex_lock(&g_ws_capacity_mutex);
    if (!running || g_ws_active_sessions >= g_ws_max_sessions) {
        pthread_mutex_unlock(&g_ws_capacity_mutex);
        return NULL;
    }
    g_ws_active_sessions++;
    pthread_mutex_unlock(&g_ws_capacity_mutex);

    websocket_session_t* session = calloc(1, sizeof(*session));
    if (!session) goto fail_capacity;
    session->client_fd = client_fd;
    session->backend_fd = backend_fd;
    if (pthread_mutex_init(&session->mutex, NULL) != 0) goto fail_session;
    if (pthread_cond_init(&session->cond, NULL) != 0) goto fail_mutex;

    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&attr, 256 * 1024);
    pthread_t thread;
    int rc = pthread_create(&thread, &attr, websocket_session_main, session);
    pthread_attr_destroy(&attr);
    if (rc == 0) return session;

    pthread_cond_destroy(&session->cond);
fail_mutex:
    pthread_mutex_destroy(&session->mutex);
fail_session:
    free(session);
fail_capacity:
    pthread_mutex_lock(&g_ws_capacity_mutex);
    g_ws_active_sessions--;
    pthread_cond_broadcast(&g_ws_capacity_cond);
    pthread_mutex_unlock(&g_ws_capacity_mutex);
    return NULL;
}

static void release_websocket_session(websocket_session_t* session, int abort) {
    pthread_mutex_lock(&session->mutex);
    session->abort = abort;
    session->start = 1;
    pthread_cond_signal(&session->cond);
    pthread_mutex_unlock(&session->mutex);
}

typedef struct {
    int fd;
    unsigned char data[MAX_HEADER_SIZE];
    size_t start;
    size_t end;
} stream_reader_t;

static void reader_init(stream_reader_t* reader, int fd) {
    reader->fd = fd;
    reader->start = 0;
    reader->end = 0;
}

static ssize_t reader_fill(stream_reader_t* reader) {
    if (reader->start > 0) {
        memmove(reader->data, reader->data + reader->start, reader->end - reader->start);
        reader->end -= reader->start;
        reader->start = 0;
    }
    if (reader->end == sizeof(reader->data)) return -2;
    ssize_t n = recv(reader->fd, reader->data + reader->end,
                     sizeof(reader->data) - reader->end, 0);
    if (n > 0) reader->end += (size_t)n;
    return n;
}

static int reader_header(stream_reader_t* reader, char** header, int* header_len) {
    for (;;) {
        for (size_t i = reader->start; i + 3 < reader->end; i++) {
            if (memcmp(reader->data + i, "\r\n\r\n", 4) == 0) {
                size_t len = i + 4 - reader->start;
                char* copy = malloc(len + 1);
                if (!copy) return -1;
                memcpy(copy, reader->data + reader->start, len);
                copy[len] = '\0';
                reader->start += len;
                *header = copy;
                *header_len = (int)len;
                return 0;
            }
        }
        if (reader->end - reader->start >= MAX_HEADER_SIZE) return -2;
        ssize_t n = reader_fill(reader);
        if (n <= 0) return -1;
    }
}

static int reader_forward_exact(stream_reader_t* reader, int destination_fd, size_t length) {
    while (length > 0) {
        if (reader->start == reader->end) {
            ssize_t n = reader_fill(reader);
            if (n <= 0) return -1;
        }
        size_t available = reader->end - reader->start;
        size_t amount = available < length ? available : length;
        if (send_all(destination_fd, reader->data + reader->start, amount) < 0) return -1;
        reader->start += amount;
        length -= amount;
    }
    return 0;
}

static int reader_take_exact(stream_reader_t* reader, void* output, size_t length) {
    size_t copied = 0;
    while (copied < length) {
        if (reader->start == reader->end) {
            ssize_t n = reader_fill(reader);
            if (n <= 0) return -1;
        }
        size_t available = reader->end - reader->start;
        size_t amount = available < length - copied ? available : length - copied;
        memcpy((unsigned char*)output + copied, reader->data + reader->start, amount);
        reader->start += amount;
        copied += amount;
    }
    return 0;
}

static int reader_line(stream_reader_t* reader, char* line, size_t capacity, size_t* length) {
    for (;;) {
        for (size_t i = reader->start; i + 1 < reader->end; i++) {
            if (reader->data[i] == '\r' && reader->data[i + 1] == '\n') {
                size_t len = i + 2 - reader->start;
                if (len >= capacity) return -1;
                memcpy(line, reader->data + reader->start, len);
                line[len] = '\0';
                reader->start += len;
                *length = len;
                return 0;
            }
        }
        if (reader->end - reader->start >= capacity - 1) return -1;
        ssize_t n = reader_fill(reader);
        if (n <= 0) return -1;
    }
}

static int forward_chunked(stream_reader_t* reader, int destination_fd) {
    char line[MAX_LINE];
    for (;;) {
        size_t line_len;
        if (reader_line(reader, line, sizeof(line), &line_len) < 0) return -1;
        char* end = NULL;
        errno = 0;
        unsigned long long chunk = strtoull(line, &end, 16);
        if (errno || end == line || (*end != ';' && *end != '\r')) return -1;
        if (send_all(destination_fd, line, line_len) < 0) return -1;
        if (chunk > SIZE_MAX) return -1;
        if (chunk > 0) {
            if (reader_forward_exact(reader, destination_fd, (size_t)chunk) < 0) return -1;
            char ending[2];
            if (reader_take_exact(reader, ending, sizeof(ending)) < 0 ||
                memcmp(ending, "\r\n", 2) != 0 || send_all(destination_fd, ending, 2) < 0) return -1;
        }
        if (chunk == 0) {
            do {
                if (reader_line(reader, line, sizeof(line), &line_len) < 0) return -1;
                if (send_all(destination_fd, line, line_len) < 0) return -1;
            } while (line_len != 2);
            return 0;
        }
    }
}

static int register_tunnel(websocket_tunnel_t* tunnel) {
    pthread_mutex_lock(&g_tunnel_mutex);
    if (!running) {
        pthread_mutex_unlock(&g_tunnel_mutex);
        return -1;
    }
    tunnel->next = g_active_tunnels;
    g_active_tunnels = tunnel;
    pthread_mutex_unlock(&g_tunnel_mutex);
    return 0;
}

static void unregister_tunnel(websocket_tunnel_t* tunnel) {
    pthread_mutex_lock(&g_tunnel_mutex);
    websocket_tunnel_t** current = &g_active_tunnels;
    while (*current) {
        if (*current == tunnel) {
            *current = tunnel->next;
            break;
        }
        current = &(*current)->next;
    }
    pthread_mutex_unlock(&g_tunnel_mutex);
}

static void stop_tunnel(websocket_tunnel_t* tunnel) {
    pthread_mutex_lock(&tunnel->state_mutex);
    if (!tunnel->stopped) {
        tunnel->stopped = 1;
        shutdown(tunnel->client_fd, SHUT_RDWR);
        shutdown(tunnel->backend_fd, SHUT_RDWR);
    }
    pthread_mutex_unlock(&tunnel->state_mutex);
}

static int tunnel_is_stopped(websocket_tunnel_t* tunnel) {
    int stopped;
    pthread_mutex_lock(&tunnel->state_mutex);
    stopped = tunnel->stopped;
    pthread_mutex_unlock(&tunnel->state_mutex);
    return stopped;
}

void shutdown_active_tunnels(void) {
    int count = 0;
    pthread_mutex_lock(&g_tunnel_mutex);
    for (websocket_tunnel_t* tunnel = g_active_tunnels; tunnel; tunnel = tunnel->next) {
        stop_tunnel(tunnel);
        count++;
    }
    pthread_mutex_unlock(&g_tunnel_mutex);

    if (count > 0) {
        LOG_INFO("WS", "Shutdown requested for %d active tunnel(s)", count);
    }
}

static int find_crlf(char* buf, int start, int end) {
    for (int i = start; i < end - 1; i++) {
        if (buf[i] == '\r' && buf[i + 1] == '\n') {
            return i;
        }
    }
    return -1;
}

void set_socket_timeout(int fd, int recv_sec, int send_sec) {
    struct timeval tv;
    tv.tv_sec = recv_sec;
    tv.tv_usec = 0;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    tv.tv_sec = send_sec;
    tv.tv_usec = 0;
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
}

int is_keep_alive(http_request_t* req) {
    const char* conn = get_header(req, "Connection");
    if (conn && strcasestr(conn, "keep-alive")) {
        return 1;
    }
    if (conn && strcasecmp(conn, "close") == 0) {
        return 0;
    }
    if (strcmp(req->version, "HTTP/1.1") == 0) {
        return 1;
    }
    return 0;
}

http_request_t* parse_http_request(char* buffer, int header_len) {
    if (!buffer) {
        return NULL;
    }

    http_request_t* req = malloc(sizeof(http_request_t));
    if (!req) {
        return NULL;
    }
    memset(req, 0, sizeof(http_request_t));

    int pos = 0;
    int line_end = find_crlf(buffer, pos, header_len);
    if (line_end < 0) {
        free(req);
        return NULL;
    }

    char line[4096];
    int line_len = line_end - pos;
    if (line_len <= 0 || line_len >= (int)sizeof(line)) { free(req); return NULL; }
    memcpy(line, buffer + pos, (size_t)line_len);
    line[line_len] = '\0';

    if (sscanf(line, "%15s %2047s %15s", req->method, req->path, req->version) != 3) {
        free(req);
        return NULL;
    }

    LOG_INFO("HTTP", "%s %s %s", req->method, req->path, req->version);

    pos = line_end + 2;

    while (pos < header_len) {
        line_end = find_crlf(buffer, pos, header_len);
        if (line_end < 0 || line_end == pos) {
            break;
        }

        line_len = line_end - pos;
        if (line_len <= 0 || line_len >= (int)sizeof(line) || req->header_count >= MAX_HEADERS) {
            free(req);
            return NULL;
        }
        memcpy(line, buffer + pos, (size_t)line_len);
        line[line_len] = '\0';

        char* colon = memchr(line, ':', (size_t)line_len);
        if (colon) {
            *colon = '\0';
            char* key = line;
            char* value = colon + 1;
            while (*value == ' ') {
                value++;
            }
            if (strlen(key) >= sizeof(req->headers[0].key) ||
                strlen(value) >= sizeof(req->headers[0].value)) {
                free(req);
                return NULL;
            }
            add_header(req, key, value);
        }
        pos = line_end + 2;
    }

    return req;
}

ssize_t send_all(int sockfd, const void* buf, size_t len) {
    size_t total = 0;
    while (total < len) {
        ssize_t n = send(sockfd, (const char*)buf + total, len - total, MSG_NOSIGNAL);
        if (n <= 0) {
            if (n == -1 && errno == EINTR) {
                continue;
            }
            LOG_INFO("HTTP", "send failed fd=%d errno=%d", sockfd, errno);
            return -1;
        }
        total += (size_t)n;
    }
    return (ssize_t)total;
}

http_response_t* parse_http_response(char* buffer, int header_len) {
    if (!buffer) {
        return NULL;
    }

    http_response_t* resp = malloc(sizeof(http_response_t));
    if (!resp) {
        return NULL;
    }
    memset(resp, 0, sizeof(http_response_t));

    int pos = 0;
    int line_end = find_crlf(buffer, pos, header_len);
    if (line_end < 0) {
        free(resp);
        return NULL;
    }

    char line[4096];
    int line_len = line_end - pos;
    if (line_len <= 0 || line_len >= (int)sizeof(line)) { free(resp); return NULL; }
    memcpy(line, buffer + pos, (size_t)line_len);
    line[line_len] = '\0';

    sscanf(line, "%15s %d %63[^\r\n]", resp->version, &resp->status_code, resp->status_text);
    LOG_INFO("HTTP", "%s %d %s", resp->version, resp->status_code, resp->status_text);

    pos = line_end + 2;

    while (pos < header_len) {
        line_end = find_crlf(buffer, pos, header_len);
        if (line_end < 0 || line_end == pos) {
            break;
        }

        line_len = line_end - pos;
        if (line_len <= 0 || line_len >= (int)sizeof(line)) { free(resp); return NULL; }
        memcpy(line, buffer + pos, (size_t)line_len);
        line[line_len] = '\0';

        char* colon = memchr(line, ':', (size_t)line_len);
        if (colon) {
            *colon = '\0';
            char* key = line;
            char* value = colon + 1;
            while (*value == ' ') {
                value++;
            }
            if (strlen(key) >= sizeof(resp->headers[0].key) ||
                strlen(value) >= sizeof(resp->headers[0].value)) {
                free(resp);
                return NULL;
            }
            if (resp->header_count >= MAX_HEADERS) { free(resp); return NULL; }
            memcpy(resp->headers[resp->header_count].key, key, strlen(key) + 1);
            memcpy(resp->headers[resp->header_count].value, value, strlen(value) + 1);
            resp->header_count++;
        }
        pos = line_end + 2;
    }

    return resp;
}

static const char* get_response_header(http_response_t* resp, const char* key) {
    if (!resp || !key) return NULL;
    for (int i = 0; i < resp->header_count; i++) {
        if (strcasecmp(resp->headers[i].key, key) == 0) return resp->headers[i].value;
    }
    return NULL;
}

void add_header(http_request_t* req, const char* key, const char* value) {
    if (!req || req->header_count >= MAX_HEADERS) {
        return;
    }
    strncpy(req->headers[req->header_count].key, key, 
            sizeof(req->headers[req->header_count].key) - 1);
    req->headers[req->header_count].key[sizeof(req->headers[req->header_count].key) - 1] = '\0';
    
    strncpy(req->headers[req->header_count].value, value, 
            sizeof(req->headers[req->header_count].value) - 1);
    req->headers[req->header_count].value[sizeof(req->headers[req->header_count].value) - 1] = '\0';
    
    req->header_count++;
}

const char* get_header(http_request_t* req, const char* key) {
    if (!req || !key) {
        return NULL;
    }
    for (int i = 0; i < req->header_count; i++) {
        if (strcasecmp(req->headers[i].key, key) == 0) {
            return req->headers[i].value;
        }
    }
    return NULL;
}

void remove_header(http_request_t* req, const char* key) {
    if (!req || !key) {
        return;
    }
    for (int i = 0; i < req->header_count; i++) {
        if (strcasecmp(req->headers[i].key, key) == 0) {
            for (int j = i; j < req->header_count - 1; j++) {
                req->headers[j] = req->headers[j + 1];
            }
            req->header_count--;
            i--;
        }
    }
}

void free_request(http_request_t* req) {
    if (!req) {
        return;
    }
    if (req->body) {
        free(req->body);
    }
    free(req);
}

char* serialize_http_request(http_request_t* req) {
    if (!req) {
        return NULL;
    }

    int len = (int)strlen(req->method) + (int)strlen(req->path) + (int)strlen(req->version) + 4;
    for (int i = 0; i < req->header_count; i++) {
        len += (int)strlen(req->headers[i].key) + (int)strlen(req->headers[i].value) + 4;
    }
    len += 3;

    char* buf = malloc((size_t)len);
    if (!buf) {
        return NULL;
    }
    buf[0] = '\0';

    snprintf(buf, (size_t)len, "%s %s %s\r\n", req->method, req->path, req->version);
    for (int i = 0; i < req->header_count; i++) {
        strcat(buf, req->headers[i].key);
        strcat(buf, ": ");
        strcat(buf, req->headers[i].value);
        strcat(buf, "\r\n");
    }
    strcat(buf, "\r\n");

    return buf;
}

static void send_error_response(int fd, int status, const char* reason, const char* body) {
    char response[512];
    int len = snprintf(response, sizeof(response),
                       "HTTP/1.1 %d %s\r\nContent-Length: %zu\r\nConnection: close\r\n\r\n%s",
                       status, reason, strlen(body), body);
    if (len > 0 && (size_t)len < sizeof(response)) send_all(fd, response, (size_t)len);
}

void send_400(int fd) { send_error_response(fd, 400, "Bad Request", "Bad Request"); }
void send_502(int fd) {
    send_error_response(fd, 502, "Bad Gateway", "Bad Gateway");
}
void send_503(int fd) { send_error_response(fd, 503, "Service Unavailable", "Service Unavailable"); }

void get_client_ip(int fd, char* ip) {
    struct sockaddr_in addr;
    socklen_t len = sizeof(addr);
    getpeername(fd, (struct sockaddr*)&addr, &len);
    inet_ntop(AF_INET, &addr.sin_addr, ip, 64);
}

void modify_headers(http_request_t* req, int client_fd, backend_t* backend) {
    char client_ip[64];
    get_client_ip(client_fd, client_ip);

    /* X-Forwarded-For */
    const char* old_xff = get_header(req, "X-Forwarded-For");
    char xff[256];
    if (old_xff) {
        snprintf(xff, sizeof(xff), "%s, %s", old_xff, client_ip);
    } else {
        snprintf(xff, sizeof(xff), "%s", client_ip);
    }
    remove_header(req, "X-Forwarded-For");
    add_header(req, "X-Forwarded-For", xff);

    /* X-Real-IP */
    remove_header(req, "X-Real-IP");
    add_header(req, "X-Real-IP", client_ip);

    /* X-Forwarded-Host */
    const char* original_host = get_header(req, "Host");
    if (original_host) {
        remove_header(req, "X-Forwarded-Host");
        add_header(req, "X-Forwarded-Host", original_host);
    }

    /* Host */
    char host[128];
    snprintf(host, sizeof(host), "%s:%d", backend->ip, backend->port);
    remove_header(req, "Host");
    add_header(req, "Host", host);

    /* X-Forwarded-Proto */
    remove_header(req, "X-Forwarded-Proto");
    add_header(req, "X-Forwarded-Proto", "http");

    /* Connection */
    int client_keep_alive = is_keep_alive(req);
    remove_header(req, "Connection");
    remove_header(req, "Proxy-Connection");

    if (req->version[0] != '\0') {
        if (strcmp(req->version, "HTTP/1.0") == 0) {
            if (client_keep_alive) {
                add_header(req, "Connection", "Keep-Alive");
            }
        } else if (strcmp(req->version, "HTTP/1.1") == 0) {
            if (!client_keep_alive) {
                add_header(req, "Connection", "close");
            }
        }
    }

    /* Hop-by-Hop Headers */
    remove_header(req, "Keep-Alive");
    remove_header(req, "TE");
    remove_header(req, "Trailer");
    remove_header(req, "Transfer-Encoding");
    remove_header(req, "Upgrade");

    /* Log modified headers */
    LOG_INFO("PROXY", "Forward request:");
    LOG_INFO("PROXY", "  Host               : %s", host);
    LOG_INFO("PROXY", "  X-Real-IP          : %s", client_ip);
    LOG_INFO("PROXY", "  X-Forwarded-For    : %s", xff);
    LOG_INFO("PROXY", "  X-Forwarded-Proto  : http");
    if (original_host)
        LOG_INFO("PROXY", "  X-Forwarded-Host   : %s", original_host);
}

static int header_has_token(const char* value, const char* token) {
    if (!value) return 0;
    size_t token_len = strlen(token);
    while (*value) {
        while (*value == ' ' || *value == '\t' || *value == ',') value++;
        const char* end = value;
        while (*end && *end != ',') end++;
        const char* trimmed = end;
        while (trimmed > value && (trimmed[-1] == ' ' || trimmed[-1] == '\t')) trimmed--;
        if ((size_t)(trimmed - value) == token_len && strncasecmp(value, token, token_len) == 0) return 1;
        value = end;
    }
    return 0;
}

static int parse_length_value(const char* value, size_t* length) {
    if (!value || !*value || *value == '-') return -1;
    char* end;
    errno = 0;
    unsigned long long parsed = strtoull(value, &end, 10);
    while (*end == ' ' || *end == '\t') end++;
    if (errno || *end || parsed > SIZE_MAX) return -1;
    *length = (size_t)parsed;
    return 0;
}

static int response_content_length(http_response_t* response, size_t* length) {
    int found = 0;
    for (int i = 0; i < response->header_count; i++) {
        if (strcasecmp(response->headers[i].key, "Content-Length") == 0) {
            if (found || parse_length_value(response->headers[i].value, length) < 0) return -1;
            found = 1;
        }
    }
    return found;
}

int forward_response(int client_fd, int backend_fd, const char* request_method) {
    stream_reader_t reader;
    reader_init(&reader, backend_fd);
    char* header = NULL;
    int header_len = 0;
    http_response_t* resp = NULL;

    do {
        free(header);
        free(resp);
        header = NULL;
        resp = NULL;
        if (reader_header(&reader, &header, &header_len) < 0 ||
            !(resp = parse_http_response(header, header_len))) {
            free(header);
            free(resp);
            return -1;
        }
        if (send_all(client_fd, header, (size_t)header_len) < 0) {
            free(header);
            free(resp);
            return -1;
        }
    } while (resp->status_code >= 100 && resp->status_code < 200 && resp->status_code != 101);

    const char* te = get_response_header(resp, "Transfer-Encoding");
    const char* connection = get_response_header(resp, "Connection");
    int chunked = header_has_token(te, "chunked");
    size_t content_length = 0;
    int has_content_length = response_content_length(resp, &content_length);
    if (has_content_length < 0 || (te && has_content_length)) {
        free(header);
        free(resp);
        return -1;
    }
    int connection_close = header_has_token(connection, "close");
    int no_body = strcasecmp(request_method, "HEAD") == 0 ||
                  (resp->status_code >= 100 && resp->status_code < 200) ||
                  resp->status_code == 204 || resp->status_code == 304;
    int complete = 1;
    int framed = no_body || chunked || has_content_length;

    if (!no_body && chunked) {
        complete = forward_chunked(&reader, client_fd) == 0;
    } else if (!no_body && has_content_length) {
        complete = reader_forward_exact(&reader, client_fd, content_length) == 0;
    } else if (!no_body) {
        if (reader.start < reader.end &&
            send_all(client_fd, reader.data + reader.start, reader.end - reader.start) < 0) complete = 0;
        reader.start = reader.end;
        char buffer[8192];
        ssize_t n;
        while (complete && (n = recv(backend_fd, buffer, sizeof(buffer), 0)) > 0) {
            if (send_all(client_fd, buffer, (size_t)n) < 0) complete = 0;
        }
        connection_close = 1;
    }

    int clean_buffer = reader.start == reader.end;
    int keep_alive = complete && clean_buffer && framed && !connection_close &&
                     (strcmp(resp->version, "HTTP/1.1") == 0 ||
                      header_has_token(connection, "keep-alive"));
    free(header);
    free(resp);
    return complete ? keep_alive : -1;
}

static int request_content_length(http_request_t* request, size_t* length) {
    int found = 0;
    for (int i = 0; i < request->header_count; i++) {
        if (strcasecmp(request->headers[i].key, "Content-Length") == 0) {
            if (found || parse_length_value(request->headers[i].value, length) < 0) return -1;
            found = 1;
        }
    }
    return found;
}

static int handle_http(int client_fd, stream_reader_t* client_reader, http_request_t* request) {
    LOG_INFO("HTTP", "HTTP request processing start");
    int keep_alive = is_keep_alive(request);
    size_t content_length = 0;
    int has_content_length = request_content_length(request, &content_length);
    const char* transfer_encoding = get_header(request, "Transfer-Encoding");
    int chunked = header_has_token(transfer_encoding, "chunked");
    if (has_content_length < 0 || (transfer_encoding && has_content_length) ||
        (transfer_encoding && !chunked)) {
        send_400(client_fd);
        free_request(request);
        return 0;
    }
    char trailer[512] = "";
    const char* trailer_header = get_header(request, "Trailer");
    if (trailer_header) snprintf(trailer, sizeof(trailer), "%s", trailer_header);

    backend_t backend = route_match(request->path);
    if (backend.ip[0] == '\0' || backend.port <= 0) {
        send_error_response(client_fd, 404, "Not Found", "Not Found");
        free_request(request);
        return 0;
    }
    int backend_fd = get_backend_conn(&backend);
    if (backend_fd < 0) {
        LOG_INFO("HTTP", "Failed to get backend connection for %s:%d", backend.ip, backend.port);
        send_502(client_fd);
        free_request(request);
        return 0;
    }
    active_socket_t backend_activity;
    if (register_active_socket(&backend_activity, backend_fd) < 0) {
        release_backend_conn(&backend, backend_fd, 0);
        free_request(request);
        return 0;
    }

    set_socket_timeout(backend_fd, 10, 5);
    modify_headers(request, client_fd, &backend);
    if (chunked) {
        add_header(request, "Transfer-Encoding", "chunked");
        if (trailer[0]) add_header(request, "Trailer", trailer);
    }
    int expect_continue = 0;
    const char* expect = get_header(request, "Expect");
    if (expect && strcasecmp(expect, "100-continue") == 0) {
        expect_continue = 1;
        remove_header(request, "Expect");
    }

    char* req_data = serialize_http_request(request);
    if (!req_data) {
        send_502(client_fd);
        unregister_active_socket(&backend_activity);
        release_backend_conn(&backend, backend_fd, 0);
        free_request(request);
        return 0;
    }

    int req_len = (int)strlen(req_data);
    if (send_all(backend_fd, req_data, (size_t)req_len) < 0) {
        free(req_data);
        send_502(client_fd);
        unregister_active_socket(&backend_activity);
        release_backend_conn(&backend, backend_fd, 0);
        free_request(request);
        return 0;
    }

    if (expect_continue) {
        static const char response[] = "HTTP/1.1 100 Continue\r\n\r\n";
        if (send_all(client_fd, response, sizeof(response) - 1) < 0) {
            free(req_data);
            unregister_active_socket(&backend_activity);
            release_backend_conn(&backend, backend_fd, 0);
            free_request(request);
            return 0;
        }
    }

    if ((chunked && forward_chunked(client_reader, backend_fd) < 0) ||
        (!chunked && has_content_length &&
         reader_forward_exact(client_reader, backend_fd, content_length) < 0)) {
        free(req_data);
        unregister_active_socket(&backend_activity);
        release_backend_conn(&backend, backend_fd, 0);
        free_request(request);
        return 0;
    }

    free(req_data);

    char method[sizeof(request->method)];
    snprintf(method, sizeof(method), "%s", request->method);
    int backend_keep_alive = forward_response(client_fd, backend_fd, method);
    unregister_active_socket(&backend_activity);
    release_backend_conn(&backend, backend_fd, backend_keep_alive > 0);
    free_request(request);

    LOG_INFO("HTTP", "HTTP request processing end (backend_keep_alive=%d)", backend_keep_alive);
    if (backend_keep_alive < 0) {
        return 0;
    }
    return keep_alive;
}

static int handle_websocket(int client_fd, stream_reader_t* client_reader, http_request_t* request) {
    LOG_INFO("WS", "WebSocket request: %s %s", request->method, request->path);

    backend_t backend = route_match(request->path);
    if (backend.ip[0] == '\0' || backend.port <= 0) {
        free_request(request);
        send_error_response(client_fd, 404, "Not Found", "Not Found");
        return 0;
    }
    int backend_fd = connect_backend(&backend);
    if (backend_fd < 0) {
        free_request(request);
        send_502(client_fd);
        return 0;
    }
    active_socket_t backend_activity;
    if (register_active_socket(&backend_activity, backend_fd) < 0) {
        close(backend_fd);
        free_request(request);
        return 0;
    }

    set_socket_timeout(backend_fd, KEEP_ALIVE_TIMEOUT, KEEP_ALIVE_TIMEOUT);
    modify_headers(request, client_fd, &backend);
    add_header(request, "Connection", "Upgrade");
    add_header(request, "Upgrade", "websocket");

    char* req_data = serialize_http_request(request);
    if (!req_data) {
        unregister_active_socket(&backend_activity);
        close(backend_fd);
        free_request(request);
        send_502(client_fd);
        return 0;
    }

    if (send_all(backend_fd, req_data, strlen(req_data)) < 0) {
        free(req_data);
        unregister_active_socket(&backend_activity);
        close(backend_fd);
        free_request(request);
        send_502(client_fd);
        return 0;
    }
    free(req_data);
    free_request(request);

    if (client_reader->start < client_reader->end) {
        if (send_all(backend_fd, client_reader->data + client_reader->start,
                     client_reader->end - client_reader->start) < 0) {
            unregister_active_socket(&backend_activity);
            close(backend_fd);
            return 0;
        }
        client_reader->start = client_reader->end;
    }

    char* resp_header = NULL;
    int resp_header_len = 0;
    stream_reader_t backend_reader;
    reader_init(&backend_reader, backend_fd);
    if (reader_header(&backend_reader, &resp_header, &resp_header_len) < 0) {
        unregister_active_socket(&backend_activity);
        close(backend_fd);
        send_502(client_fd);
        return 0;
    }

    http_response_t* ws_resp = parse_http_response(resp_header, resp_header_len);
    if (!ws_resp || ws_resp->status_code != 101) {
        LOG_INFO("WS", "WebSocket upgrade failed: status=%d", ws_resp ? ws_resp->status_code : 0);
        free(ws_resp);
        free(resp_header);
        unregister_active_socket(&backend_activity);
        close(backend_fd);
        send_502(client_fd);
        return 0;
    }
    LOG_INFO("WS", "WebSocket upgrade successful (101 Switching Protocols)");
    free(ws_resp);

    websocket_session_t* session = create_websocket_session(client_fd, backend_fd);
    if (!session) {
        free(resp_header);
        unregister_active_socket(&backend_activity);
        close(backend_fd);
        send_503(client_fd);
        return 0;
    }

    if (send_all(client_fd, resp_header, (size_t)resp_header_len) < 0) {
        free(resp_header);
        unregister_active_socket(&backend_activity);
        release_websocket_session(session, 1);
        return 1;
    }
    free(resp_header);

    if (backend_reader.start < backend_reader.end) {
        if (send_all(client_fd, backend_reader.data + backend_reader.start,
                     backend_reader.end - backend_reader.start) < 0) {
            unregister_active_socket(&backend_activity);
            release_websocket_session(session, 1);
            return 1;
        }
    }

    unregister_active_socket(&backend_activity);
    release_websocket_session(session, 0);
    return 1;
}

static int tunnel_send_all(tunnel_direction_t* direction, const void* buffer, size_t length) {
    size_t total = 0;
    while (total < length && running && !tunnel_is_stopped(direction->tunnel)) {
        ssize_t n = send(direction->destination_fd,
                         (const char*)buffer + total,
                         length - total,
                         MSG_NOSIGNAL);
        if (n > 0) {
            total += (size_t)n;
            continue;
        }
        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            continue;
        }
        return -1;
    }
    return total == length ? 0 : -1;
}

static void* tunnel_relay_one_way(void* arg) {
    tunnel_direction_t* direction = (tunnel_direction_t*)arg;
    char buffer[8192];

    while (running && !tunnel_is_stopped(direction->tunnel)) {
        ssize_t n = recv(direction->source_fd, buffer, sizeof(buffer), 0);
        if (n > 0) {
            if (tunnel_send_all(direction, buffer, (size_t)n) < 0) {
                if (running && !tunnel_is_stopped(direction->tunnel)) {
                    LOG_INFO("WS", "Tunnel send failed (%s): errno=%d",
                             direction->direction, errno);
                    direction->failed = 1;
                }
                break;
            }
            direction->bytes_transferred += n;
            continue;
        }
        if (n == 0) {
            break;
        }
        if (errno == EINTR) {
            continue;
        }
        if (errno == EAGAIN || errno == EWOULDBLOCK) {
            continue;
        }
        if (running && !tunnel_is_stopped(direction->tunnel)) {
            LOG_INFO("WS", "Tunnel receive failed (%s): errno=%d",
                     direction->direction, errno);
            direction->failed = 1;
        }
        break;
    }

    stop_tunnel(direction->tunnel);
    return NULL;
}

int tunnel_bidirectional(int fd1, int fd2) {
    websocket_tunnel_t tunnel = {
        .client_fd = fd1,
        .backend_fd = fd2,
        .stopped = 0,
        .next = NULL,
    };
    tunnel_direction_t client_to_backend = {
        .tunnel = &tunnel,
        .source_fd = fd1,
        .destination_fd = fd2,
        .direction = "client->backend",
        .bytes_transferred = 0,
        .failed = 0,
    };
    tunnel_direction_t backend_to_client = {
        .tunnel = &tunnel,
        .source_fd = fd2,
        .destination_fd = fd1,
        .direction = "backend->client",
        .bytes_transferred = 0,
        .failed = 0,
    };

    int mutex_rc = pthread_mutex_init(&tunnel.state_mutex, NULL);
    if (mutex_rc != 0) {
        LOG_ERROR("WS", "Failed to initialize tunnel mutex: error=%d", mutex_rc);
        shutdown(fd1, SHUT_RDWR);
        shutdown(fd2, SHUT_RDWR);
        return -1;
    }

    if (register_tunnel(&tunnel) < 0) {
        LOG_INFO("WS", "Tunnel rejected because server is shutting down");
        stop_tunnel(&tunnel);
        pthread_mutex_destroy(&tunnel.state_mutex);
        return -1;
    }

    pthread_t reverse_thread;
    int create_rc = pthread_create(&reverse_thread, NULL, tunnel_relay_one_way, &backend_to_client);
    if (create_rc != 0) {
        LOG_ERROR("WS", "Failed to create reverse tunnel thread: error=%d", create_rc);
        stop_tunnel(&tunnel);
        unregister_tunnel(&tunnel);
        pthread_mutex_destroy(&tunnel.state_mutex);
        return -1;
    }

    tunnel_relay_one_way(&client_to_backend);

    int join_rc = pthread_join(reverse_thread, NULL);
    if (join_rc != 0) {
        LOG_ERROR("WS", "Failed to join reverse tunnel thread: error=%d", join_rc);
    }
    unregister_tunnel(&tunnel);
    pthread_mutex_destroy(&tunnel.state_mutex);

    LOG_INFO("WS", "Tunnel stats: client->backend %ld bytes, backend->client %ld bytes",
             client_to_backend.bytes_transferred, backend_to_client.bytes_transferred);
    return (join_rc == 0 && !client_to_backend.failed && !backend_to_client.failed) ? 0 : -1;
}

static void* websocket_session_main(void* arg) {
    websocket_session_t* session = (websocket_session_t*)arg;
    pthread_mutex_lock(&session->mutex);
    while (!session->start) pthread_cond_wait(&session->cond, &session->mutex);
    int abort = session->abort;
    pthread_mutex_unlock(&session->mutex);

    if (!abort) {
        LOG_INFO("WS", "WebSocket tunnel established: client_fd=%d <-> backend_fd=%d",
                 session->client_fd, session->backend_fd);
        tunnel_bidirectional(session->client_fd, session->backend_fd);
        LOG_INFO("WS", "WebSocket tunnel closed");
    }
    close(session->client_fd);
    close(session->backend_fd);
    pthread_cond_destroy(&session->cond);
    pthread_mutex_destroy(&session->mutex);
    free(session);

    pthread_mutex_lock(&g_ws_capacity_mutex);
    g_ws_active_sessions--;
    pthread_cond_broadcast(&g_ws_capacity_cond);
    pthread_mutex_unlock(&g_ws_capacity_mutex);
    return NULL;
}

void handle_client(int client_fd) {
    active_socket_t client_activity;
    if (register_active_socket(&client_activity, client_fd) < 0) {
        close(client_fd);
        return;
    }
    set_socket_timeout(client_fd, KEEP_ALIVE_TIMEOUT, 5);
    int request_count = 0;
    stream_reader_t reader;
    reader_init(&reader, client_fd);

    while (1) {
        char* header_buffer = NULL;
        int header_len = 0;

        int read_rc = reader_header(&reader, &header_buffer, &header_len);
        if (read_rc < 0) {
            if (read_rc == -2) send_error_response(client_fd, 431, "Request Header Fields Too Large",
                                                   "Request Header Fields Too Large");
            if (request_count > 0) {
                LOG_INFO("HTTP", "Keep-alive connection ended after %d requests fd=%d", request_count, client_fd);
            }
            break;
        }

        request_count++;
        LOG_INFO("HTTP", "Processing request #%d on fd=%d", request_count, client_fd);

        http_request_t* request = parse_http_request(header_buffer, header_len);
        free(header_buffer);
        if (!request) {
            send_400(client_fd);
            break;
        }
        int websocket = header_has_token(get_header(request, "Connection"), "Upgrade") &&
                        header_has_token(get_header(request, "Upgrade"), "websocket");
        if (websocket) {
            if (handle_websocket(client_fd, &reader, request)) client_fd = -1;
            break;
        }

        int keep_alive = handle_http(client_fd, &reader, request);
        if (!keep_alive) {
            LOG_INFO("HTTP", "Client requested connection close fd=%d", client_fd);
            break;
        }
        if (request_count >= MAX_KEEP_ALIVE_REQUESTS) {
            LOG_INFO("HTTP", "Max keep-alive requests reached fd=%d", client_fd);
            break;
        }
        set_socket_timeout(client_fd, KEEP_ALIVE_TIMEOUT, 5);
    }

    unregister_active_socket(&client_activity);
    if (client_fd >= 0) {
        close(client_fd);
        LOG_INFO("HTTP", "Closed client fd=%d after %d requests", client_fd, request_count);
    }
}
