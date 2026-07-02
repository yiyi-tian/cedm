#define _POSIX_C_SOURCE 200809L
#define _GNU_SOURCE

#include "protocol.h"

#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

#include "backend_pool.h"
#include "config.h"
#include "logger.h"

static int contains_double_crlf(char* buffer, int len) {
    for (int i = 0; i <= len - 4; i++) {
        if (memcmp(buffer + i, "\r\n\r\n", 4) == 0) {
            return 1;
        }
    }
    return 0;
}

static int find_crlf(char* buf, int start, int end) {
    for (int i = start; i < end - 1; i++) {
        if (buf[i] == '\r' && buf[i + 1] == '\n') {
            return i;
        }
    }
    return -1;
}

static int read_line_from_socket(int fd, char* buf, int max_len) {
    int i = 0;
    char c;

    while (i < max_len - 1) {
        int n = recv(fd, &c, 1, 0);
        if (n <= 0) {
            return -1;
        }
        buf[i++] = c;
        if (i >= 2 && buf[i - 2] == '\r' && buf[i - 1] == '\n') {
            buf[i] = '\0';
            return i;
        }
    }
    return -1;
}

static int read_chunked_body(int backend_fd, int client_fd) {
    char line[4096];
    int total_data = 0;

    while (1) {
        if (read_line_from_socket(backend_fd, line, sizeof(line)) < 0) {
            LOG_INFO("HTTP", "Failed to read chunk size");
            return -1;
        }

        char* endptr;
        int chunk_size = (int)strtol(line, &endptr, 16);
        if (endptr == line) {
            LOG_INFO("HTTP", "Invalid chunk size: %s", line);
            return -1;
        }

        if (send_all(client_fd, line, strlen(line)) < 0) {
            return -1;
        }

        if (chunk_size == 0) {
            char trailer[4096];
            while (1) {
                int len = read_line_from_socket(backend_fd, trailer, sizeof(trailer));
                if (len < 0) {
                    return -1;
                }
                if (send_all(client_fd, trailer, (size_t)len) < 0) {
                    return -1;
                }
                if (len == 2 && trailer[0] == '\r' && trailer[1] == '\n') {
                    break;
                }
            }
            break;
        }

        int chunk_total = chunk_size + 2;
        int read_size = 0;
        while (read_size < chunk_total) {
            char buf[4096];
            int to_read = chunk_total - read_size;
            if (to_read > (int)sizeof(buf)) {
                to_read = (int)sizeof(buf);
            }
            int n = recv(backend_fd, buf, (size_t)to_read, 0);
            if (n <= 0) {
                LOG_INFO("HTTP", "Failed to read chunk data");
                return -1;
            }
            if (send_all(client_fd, buf, (size_t)n) < 0) {
                return -1;
            }
            read_size += n;
        }

        total_data += chunk_size;
    }

    LOG_INFO("HTTP", "Chunked body forwarded: %d bytes of data", total_data);
    return 0;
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

char* recv_http_header(int fd, char** extra_data, int* extra_len, int* header_len_out) {
    int buf_size = 4096;
    int total = 0;

    char* buffer = malloc((size_t)buf_size);
    if (!buffer) {
        return NULL;
    }

    while (1) {
        if (total + 1024 > buf_size) {
            buf_size *= 2;
            char* new_buf = realloc(buffer, (size_t)buf_size);
            if (!new_buf) {
                free(buffer);
                return NULL;
            }
            buffer = new_buf;
        }

        int n = recv(fd, buffer + total, (size_t)(buf_size - total), 0);
        LOG_INFO("HTTP", "recv fd=%d bytes=%d", fd, n);

        if (n < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                LOG_INFO("HTTP", "recv timeout fd=%d", fd);
            } else {
                LOG_INFO("HTTP", "recv error fd=%d errno=%d", fd, errno);
            }
            free(buffer);
            return NULL;
        }

        if (n == 0) {
            LOG_INFO("HTTP", "client closed fd=%d", fd);
            free(buffer);
            return NULL;
        }

        total += n;

        for (int i = 0; i <= total - 4; i++) {
            if (memcmp(buffer + i, "\r\n\r\n", 4) == 0) {
                int header_len = i + 4;
                *header_len_out = header_len;
                *extra_len = total - header_len;
                if (*extra_len > 0) {
                    *extra_data = malloc((size_t)*extra_len);
                    memcpy(*extra_data, buffer + header_len, (size_t)*extra_len);
                } else {
                    *extra_data = NULL;
                }
                return buffer;
            }
        }
    }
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

protocol_t detect_protocol(char* buffer, int len) {
    if (!contains_double_crlf(buffer, len)) {
        return PROTO_UNKNOWN;
    }

    int line_end = find_crlf(buffer, 0, len);
    if (line_end < 0) {
        return PROTO_UNKNOWN;
    }

    char line[1024];
    int line_len = line_end;
    if (line_len >= (int)sizeof(line)) {
        return PROTO_UNKNOWN;
    }

    memcpy(line, buffer, (size_t)line_len);
    line[line_len] = '\0';

    char method[16];
    char path[256];
    char version[16];

    if (sscanf(line, "%15s %255s %15s", method, path, version) != 3) {
        return PROTO_UNKNOWN;
    }
    if (strncmp(version, "HTTP/", 5) != 0) {
        return PROTO_UNKNOWN;
    }

    char* temp = malloc((size_t)len + 1);
    if (!temp) {
        return PROTO_UNKNOWN;
    }
    memcpy(temp, buffer, (size_t)len);
    temp[len] = '\0';

    if (strcasestr(temp, "Upgrade: websocket") && strcasestr(temp, "Connection: Upgrade")) {
        free(temp);
        LOG_INFO("PROTO", "Protocol detected: WebSocket");
        return PROTO_WEBSOCKET;
    }

    free(temp);
    LOG_INFO("PROTO", "Protocol detected: HTTP");
    return PROTO_HTTP;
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
            add_header(req, key, value);
        }
        pos = line_end + 2;
    }

    return req;
}

char* recv_http_body(int fd, int content_length, char* extra_data, int extra_len) {
    if (content_length <= 0) {
        return NULL;
    }

    char* body = malloc((size_t)content_length + 1);
    if (!body) {
        return NULL;
    }

    int total = 0;
    if (extra_data && extra_len > 0) {
        int copy_len = extra_len > content_length ? content_length : extra_len;
        memcpy(body, extra_data, (size_t)copy_len);
        total += copy_len;
    }

    while (total < content_length) {
        int n = recv(fd, body + total, (size_t)(content_length - total), 0);
        if (n <= 0) {
            free(body);
            return NULL;
        }
        total += n;
    }

    body[content_length] = '\0';
    return body;
}

ssize_t send_all(int sockfd, const void* buf, size_t len) {
    size_t total = 0;
    while (total < len) {
        ssize_t n = send(sockfd, (const char*)buf + total, len - total, MSG_NOSIGNAL);
        if (n <= 0) {
            if (n == -1 && (errno == EINTR || errno == EAGAIN)) {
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
            add_header((http_request_t*)resp, key, value);
        }
        pos = line_end + 2;
    }

    return resp;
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

int get_header_int(http_request_t* req, const char* key, int default_val) {
    const char* value = get_header(req, key);
    if (!value) {
        return default_val;
    }
    return atoi(value);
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

void send_400(int fd) {
    const char* response = "HTTP/1.1 400 Bad Request\r\nContent-Length: 12\r\nConnection: close\r\n\r\nBad Request";
    send(fd, response, strlen(response), 0);
}

void send_502(int fd) {
    const char* response = "HTTP/1.1 502 Bad Gateway\r\nContent-Length: 11\r\nConnection: close\r\n\r\nBad Gateway";
    send(fd, response, strlen(response), 0);
}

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

int forward_response(int client_fd, int backend_fd) {
    char* header_buffer = NULL;
    char* extra_data = NULL;
    int extra_len = 0;
    int header_len = 0;

    header_buffer = recv_http_header(backend_fd, &extra_data, &extra_len, &header_len);
    if (!header_buffer) {
        LOG_INFO("HTTP", "Failed to read response header from backend fd=%d", backend_fd);
        return -1;
    }

    http_response_t* resp = parse_http_response(header_buffer, header_len);
    if (!resp) {
        LOG_INFO("HTTP", "Failed to parse response header");
        free(header_buffer);
        free(extra_data);
        return -1;
    }

    const char* transfer_encoding = get_header((http_request_t*)resp, "Transfer-Encoding");
    int is_chunked = transfer_encoding && strcasestr(transfer_encoding, "chunked") != NULL;
    const char* content_length_str = get_header((http_request_t*)resp, "Content-Length");
    int content_length = content_length_str ? atoi(content_length_str) : 0;
    const char* connection_header = get_header((http_request_t*)resp, "Connection");
    int connection_close = connection_header && strcasecmp(connection_header, "close") == 0;

    int backend_keep_alive = 1;
    if (connection_close) {
        backend_keep_alive = 0;
    } else if (strcmp(resp->version, "HTTP/1.0") == 0) {
        const char* ka = get_header((http_request_t*)resp, "Keep-Alive");
        if (!ka) {
            backend_keep_alive = 0;
        }
    }

    LOG_INFO("HTTP", "Response: status=%d chunked=%d cl=%d close=%d keep_alive=%d",
             resp->status_code, is_chunked, content_length, connection_close, backend_keep_alive);

    if (send_all(client_fd, header_buffer, (size_t)header_len) < 0) {
        free(header_buffer);
        free(extra_data);
        free(resp);
        return -1;
    }

    int ret = 0;
    if (is_chunked) {
        if (extra_len > 0 && send_all(client_fd, extra_data, (size_t)extra_len) < 0) {
            free(header_buffer);
            free(extra_data);
            free(resp);
            return -1;
        }
        ret = read_chunked_body(backend_fd, client_fd);
    } else if (content_length > 0) {
        int total = 0;
        if (extra_len > 0) {
            int copy_len = extra_len > content_length ? content_length : extra_len;
            if (send_all(client_fd, extra_data, (size_t)copy_len) < 0) {
                free(header_buffer);
                free(extra_data);
                free(resp);
                return -1;
            }
            total += copy_len;
        }

        char buf[4096];
        while (total < content_length) {
            int remain = content_length - total;
            int recv_size = remain > (int)sizeof(buf) ? (int)sizeof(buf) : remain;
            int n = recv(backend_fd, buf, (size_t)recv_size, 0);
            if (n <= 0) {
                LOG_INFO("HTTP", "Failed to read body, total=%d/%d", total, content_length);
                break;
            }
            if (send_all(client_fd, buf, (size_t)n) < 0) {
                break;
            }
            total += n;
        }
    } else if (connection_close) {
        if (extra_len > 0 && send_all(client_fd, extra_data, (size_t)extra_len) < 0) {
            free(header_buffer);
            free(extra_data);
            free(resp);
            return -1;
        }
        char buf[4096];
        int n;
        while ((n = recv(backend_fd, buf, sizeof(buf), 0)) > 0) {
            if (send_all(client_fd, buf, (size_t)n) < 0) {
                break;
            }
        }
    } else {
        if (extra_len > 0) {
            send_all(client_fd, extra_data, (size_t)extra_len);
        }
    }

    free(header_buffer);
    free(extra_data);
    free(resp);

    if (ret < 0) {
        return -1;
    }
    return backend_keep_alive;
}

int handle_http(int client_fd, char* header_buffer, char* extra_data, int extra_len, int header_len) {
    LOG_INFO("HTTP", "HTTP request processing start");
    http_request_t* request = parse_http_request(header_buffer, header_len);
    if (!request) {
        free(extra_data);
        send_400(client_fd);
        return 0;
    }

    int keep_alive = is_keep_alive(request);
    int content_length = get_header_int(request, "Content-Length", 0);

    if (content_length > 0) {
        request->body = recv_http_body(client_fd, content_length, extra_data, extra_len);
        if (!request->body) {
            free(extra_data);
            send_400(client_fd);
            free_request(request);
            return 0;
        }
    }

    free(extra_data);

    backend_t backend = route_match(request->path);
    int backend_fd = get_backend_conn(&backend);
    if (backend_fd < 0) {
        LOG_INFO("HTTP", "Failed to get backend connection for %s:%d", backend.ip, backend.port);
        send_502(client_fd);
        free_request(request);
        return 0;
    }

    set_socket_timeout(backend_fd, 10, 5);
    modify_headers(request, client_fd, &backend);

    char* req_data = serialize_http_request(request);
    if (!req_data) {
        send_502(client_fd);
        release_backend_conn(&backend, backend_fd, 0);
        free_request(request);
        return 0;
    }

    int req_len = (int)strlen(req_data);
    if (send_all(backend_fd, req_data, (size_t)req_len) < 0) {
        free(req_data);
        send_502(client_fd);
        release_backend_conn(&backend, backend_fd, 0);
        free_request(request);
        return 0;
    }

    if (request->body && send_all(backend_fd, request->body, (size_t)content_length) < 0) {
        free(req_data);
        send_502(client_fd);
        release_backend_conn(&backend, backend_fd, 0);
        free_request(request);
        return 0;
    }

    free(req_data);

    int backend_keep_alive = forward_response(client_fd, backend_fd);
    release_backend_conn(&backend, backend_fd, backend_keep_alive > 0);
    free_request(request);

    LOG_INFO("HTTP", "HTTP request processing end (backend_keep_alive=%d)", backend_keep_alive);
    if (backend_keep_alive < 0) {
        return 0;
    }
    return keep_alive;
}

void handle_websocket(int client_fd, char* header_buffer) {
    int header_len = (int)strlen(header_buffer);
    http_request_t* request = parse_http_request(header_buffer, header_len);
    if (!request) {
        send_400(client_fd);
        return;
    }

    LOG_INFO("WS", "WebSocket request: %s %s", request->method, request->path);

    backend_t backend = route_match(request->path);
    int backend_fd = connect_backend(&backend);
    if (backend_fd < 0) {
        free_request(request);
        send_502(client_fd);
        return;
    }

    set_socket_timeout(backend_fd, KEEP_ALIVE_TIMEOUT, KEEP_ALIVE_TIMEOUT);
    modify_headers(request, client_fd, &backend);
    add_header(request, "Connection", "Upgrade");
    add_header(request, "Upgrade", "websocket");

    char* req_data = serialize_http_request(request);
    if (!req_data) {
        close(backend_fd);
        free_request(request);
        send_502(client_fd);
        return;
    }

    if (send_all(backend_fd, req_data, strlen(req_data)) < 0) {
        free(req_data);
        close(backend_fd);
        free_request(request);
        send_502(client_fd);
        return;
    }
    free(req_data);
    free_request(request);

    char* resp_header = NULL;
    char* extra_data = NULL;
    int extra_len = 0;
    int resp_header_len = 0;
    resp_header = recv_http_header(backend_fd, &extra_data, &extra_len, &resp_header_len);
    if (!resp_header) {
        close(backend_fd);
        send_502(client_fd);
        return;
    }

    http_response_t* ws_resp = parse_http_response(resp_header, resp_header_len);
    if (!ws_resp || ws_resp->status_code != 101) {
        LOG_INFO("WS", "WebSocket upgrade failed: status=%d", ws_resp ? ws_resp->status_code : 0);
        free(ws_resp);
        free(resp_header);
        free(extra_data);
        close(backend_fd);
        send_502(client_fd);
        return;
    }
    LOG_INFO("WS", "WebSocket upgrade successful (101 Switching Protocols)");
    free(ws_resp);

    if (send_all(client_fd, resp_header, (size_t)resp_header_len) < 0) {
        free(resp_header);
        free(extra_data);
        close(backend_fd);
        return;
    }
    free(resp_header);

    if (extra_data && extra_len > 0) {
        if (send_all(client_fd, extra_data, (size_t)extra_len) < 0) {
            free(extra_data);
            close(backend_fd);
            return;
        }
    }
    free(extra_data);

    LOG_INFO("WS", "WebSocket tunnel established: client_fd=%d <-> backend_fd=%d", client_fd, backend_fd);
    tunnel_bidirectional(client_fd, backend_fd);
    LOG_INFO("WS", "WebSocket tunnel closed");
    close(backend_fd);
}

int tunnel_bidirectional(int fd1, int fd2) {
    char buf[8192];
    long total_client_to_backend = 0;
    long total_backend_to_client = 0;

    while (1) {
        fd_set readfds;
        FD_ZERO(&readfds);
        FD_SET(fd1, &readfds);
        FD_SET(fd2, &readfds);
        int maxfd = fd1 > fd2 ? fd1 : fd2;

        int rc = select(maxfd + 1, &readfds, NULL, NULL, NULL);
        if (rc <= 0) {
            if (rc < 0 && errno == EINTR) {
                continue;
            }
            break;
        }

        if (FD_ISSET(fd1, &readfds)) {
            int n = recv(fd1, buf, sizeof(buf), 0);
            if (n <= 0) {
                break;
            }
            if (send_all(fd2, buf, (size_t)n) < 0) {
                break;
            }
            total_client_to_backend += n;
        }

        if (FD_ISSET(fd2, &readfds)) {
            int n = recv(fd2, buf, sizeof(buf), 0);
            if (n <= 0) {
                break;
            }
            if (send_all(fd1, buf, (size_t)n) < 0) {
                break;
            }
            total_backend_to_client += n;
        }
    }

    LOG_INFO("WS", "Tunnel stats: client->backend %ld bytes, backend->client %ld bytes",
             total_client_to_backend, total_backend_to_client);
    return 0;
}

void handle_client(int client_fd) {
    set_socket_timeout(client_fd, KEEP_ALIVE_TIMEOUT, 5);
    int request_count = 0;

    while (1) {
        char* header_buffer = NULL;
        char* extra_data = NULL;
        int extra_len = 0;
        int header_len = 0;

        header_buffer = recv_http_header(client_fd, &extra_data, &extra_len, &header_len);
        if (!header_buffer) {
            if (request_count > 0) {
                LOG_INFO("HTTP", "Keep-alive connection ended after %d requests fd=%d", request_count, client_fd);
            }
            break;
        }

        request_count++;
        LOG_INFO("HTTP", "Processing request #%d on fd=%d", request_count, client_fd);

        protocol_t proto = detect_protocol(header_buffer, header_len);
        if (proto == PROTO_WEBSOCKET) {
            handle_websocket(client_fd, header_buffer);
            free(header_buffer);
            free(extra_data);
            break;
        }
        if (proto == PROTO_HTTP) {
            int keep_alive = handle_http(client_fd, header_buffer, extra_data, extra_len, header_len);
            free(header_buffer);
            if (!keep_alive) {
                LOG_INFO("HTTP", "Client requested connection close fd=%d", client_fd);
                break;
            }
            if (request_count >= MAX_KEEP_ALIVE_REQUESTS) {
                LOG_INFO("HTTP", "Max keep-alive requests reached fd=%d", client_fd);
                break;
            }
            set_socket_timeout(client_fd, KEEP_ALIVE_TIMEOUT, 5);
            continue;
        }

        send_400(client_fd);
        free(header_buffer);
        free(extra_data);
        break;
    }

    close(client_fd);
    LOG_INFO("HTTP", "Closed client fd=%d after %d requests", client_fd, request_count);
}