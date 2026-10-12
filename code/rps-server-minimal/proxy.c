#define _POSIX_C_SOURCE 200809L

#include "proxy.h"

#include "config.h"

#include <ctype.h>
#include <errno.h>
#include <netdb.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

static ssize_t send_all(int fd, const void *data, size_t length) {
    const unsigned char *cursor = data;
    size_t sent = 0;
    while (sent < length) {
        ssize_t count = send(fd, cursor + sent, length - sent, MSG_NOSIGNAL);
        if (count > 0) {
            sent += (size_t)count;
        } else if (count < 0 && errno == EINTR) {
            continue;
        } else {
            return -1;
        }
    }
    return (ssize_t)sent;
}

static void set_timeout(int fd, int seconds) {
    struct timeval timeout = {.tv_sec = seconds, .tv_usec = 0};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout));
}

static void send_error(int fd, int status, const char *reason) {
    char response[512];
    int length = snprintf(response, sizeof(response),
                          "HTTP/1.1 %d %s\r\n"
                          "Content-Type: text/plain\r\n"
                          "Content-Length: %zu\r\n"
                          "Connection: close\r\n\r\n%s",
                          status, reason, strlen(reason), reason);
    if (length > 0 && (size_t)length < sizeof(response)) {
        send_all(fd, response, (size_t)length);
    }
}

static ssize_t find_header_end(const unsigned char *buffer, size_t length) {
    if (length < 4) return -1;
    for (size_t i = 3; i < length; i++) {
        if (buffer[i - 3] == '\r' && buffer[i - 2] == '\n' &&
            buffer[i - 1] == '\r' && buffer[i] == '\n') {
            return (ssize_t)(i + 1);
        }
    }
    return -1;
}

static int read_header(int fd, unsigned char *buffer, size_t capacity,
                       size_t *total, size_t *header_end) {
    *total = 0;
    while (*total < capacity) {
        ssize_t count = recv(fd, buffer + *total, capacity - *total, 0);
        if (count > 0) {
            *total += (size_t)count;
            ssize_t end = find_header_end(buffer, *total);
            if (end >= 0) {
                *header_end = (size_t)end;
                return 0;
            }
        } else if (count < 0 && errno == EINTR) {
            continue;
        } else {
            return -1;
        }
    }
    return -2;
}

static char *trim(char *text) {
    while (*text == ' ' || *text == '\t') text++;
    char *end = text + strlen(text);
    while (end > text && (end[-1] == ' ' || end[-1] == '\t')) end--;
    *end = '\0';
    return text;
}

static int parse_request(const unsigned char *data, size_t header_end, request_t *request) {
    if (memchr(data, '\0', header_end) != NULL) return -1;

    char *copy = malloc(header_end + 1);
    if (!copy) return -1;
    memcpy(copy, data, header_end);
    copy[header_end] = '\0';
    memset(request, 0, sizeof(*request));

    char *line_end = strstr(copy, "\r\n");
    if (!line_end) goto invalid;
    *line_end = '\0';
    char extra;
    if (sscanf(copy, "%15s %2047s %15s %c", request->method, request->target,
               request->version, &extra) != 3 || request->target[0] != '/' ||
        strncmp(request->version, "HTTP/1.", 7) != 0) {
        goto invalid;
    }

    char *cursor = line_end + 2;
    while (strncmp(cursor, "\r\n", 2) != 0) {
        line_end = strstr(cursor, "\r\n");
        if (!line_end || request->header_count >= MAX_HEADERS) goto invalid;
        *line_end = '\0';
        char *colon = strchr(cursor, ':');
        if (!colon) goto invalid;
        *colon = '\0';
        char *key = trim(cursor);
        char *value = trim(colon + 1);
        if (*key == '\0' || strlen(key) >= sizeof(request->headers[0].key) ||
            strlen(value) >= sizeof(request->headers[0].value)) {
            goto invalid;
        }
        snprintf(request->headers[request->header_count].key,
                 sizeof(request->headers[request->header_count].key), "%s", key);
        snprintf(request->headers[request->header_count].value,
                 sizeof(request->headers[request->header_count].value), "%s", value);
        request->header_count++;
        cursor = line_end + 2;
    }

    free(copy);
    return 0;

invalid:
    free(copy);
    return -1;
}

static const char *get_header(const request_t *request, const char *key) {
    for (size_t i = 0; i < request->header_count; i++) {
        if (strcasecmp(request->headers[i].key, key) == 0) return request->headers[i].value;
    }
    return NULL;
}

static int header_has_token(const char *value, const char *token) {
    if (!value) return 0;
    size_t token_length = strlen(token);
    const char *cursor = value;
    while (*cursor) {
        while (*cursor == ' ' || *cursor == '\t' || *cursor == ',') cursor++;
        const char *end = cursor;
        while (*end && *end != ',') end++;
        const char *trimmed_end = end;
        while (trimmed_end > cursor &&
               (trimmed_end[-1] == ' ' || trimmed_end[-1] == '\t')) trimmed_end--;
        if ((size_t)(trimmed_end - cursor) == token_length &&
            strncasecmp(cursor, token, token_length) == 0) return 1;
        cursor = end;
    }
    return 0;
}

static int content_length(const request_t *request, size_t *result) {
    int found = 0;
    for (size_t i = 0; i < request->header_count; i++) {
        if (strcasecmp(request->headers[i].key, "Content-Length") != 0) continue;
        if (found || request->headers[i].value[0] == '\0') return -1;
        size_t value = 0;
        for (const unsigned char *p = (const unsigned char *)request->headers[i].value; *p; p++) {
            if (!isdigit(*p) || value > (SIZE_MAX - (*p - '0')) / 10) return -1;
            value = value * 10 + (size_t)(*p - '0');
        }
        *result = value;
        found = 1;
    }
    return found;
}

static int connect_backend(const backend_t *backend) {
    struct addrinfo hints;
    struct addrinfo *addresses = NULL;
    char port[16];
    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    snprintf(port, sizeof(port), "%d", backend->port);

    if (getaddrinfo(backend->host, port, &hints, &addresses) != 0) return -1;
    int fd = -1;
    for (struct addrinfo *address = addresses; address; address = address->ai_next) {
        fd = socket(address->ai_family, address->ai_socktype, address->ai_protocol);
        if (fd < 0) continue;
        if (connect(fd, address->ai_addr, address->ai_addrlen) == 0) break;
        close(fd);
        fd = -1;
    }
    freeaddrinfo(addresses);
    return fd;
}

static int forward_exact(int source, int destination, size_t remaining) {
    unsigned char buffer[IO_BUFFER_SIZE];
    while (remaining > 0) {
        size_t wanted = remaining < sizeof(buffer) ? remaining : sizeof(buffer);
        ssize_t count = recv(source, buffer, wanted, 0);
        if (count > 0) {
            if (send_all(destination, buffer, (size_t)count) < 0) return -1;
            remaining -= (size_t)count;
        } else if (count < 0 && errno == EINTR) {
            continue;
        } else {
            return -1;
        }
    }
    return 0;
}

static int send_http_request(int backend_fd, const request_t *request) {
    char output[MAX_HEADER_SIZE];
    size_t used = 0;
    int count = snprintf(output, sizeof(output), "%s %s %s\r\n",
                         request->method, request->target, request->version);
    if (count < 0 || (size_t)count >= sizeof(output)) return -1;
    used = (size_t)count;

    for (size_t i = 0; i < request->header_count; i++) {
        const char *key = request->headers[i].key;
        if (strcasecmp(key, "Connection") == 0 ||
            strcasecmp(key, "Proxy-Connection") == 0 ||
            strcasecmp(key, "Keep-Alive") == 0) continue;
        count = snprintf(output + used, sizeof(output) - used, "%s: %s\r\n",
                         key, request->headers[i].value);
        if (count < 0 || (size_t)count >= sizeof(output) - used) return -1;
        used += (size_t)count;
    }

    static const char ending[] = "Connection: close\r\n\r\n";
    if (sizeof(ending) - 1 > sizeof(output) - used) return -1;
    memcpy(output + used, ending, sizeof(ending) - 1);
    used += sizeof(ending) - 1;
    return send_all(backend_fd, output, used) < 0 ? -1 : 0;
}

static void handle_http(int client_fd, const server_config_t *config,
                        const request_t *request, const unsigned char *input,
                        size_t total, size_t header_end) {
    if (get_header(request, "Transfer-Encoding")) {
        send_error(client_fd, 501, "Not Implemented");
        return;
    }
    if (get_header(request, "Expect")) {
        send_error(client_fd, 417, "Expectation Failed");
        return;
    }

    size_t body_length = 0;
    int has_body = content_length(request, &body_length);
    if (has_body < 0) {
        send_error(client_fd, 400, "Bad Request");
        return;
    }
    const backend_t *backend = match_route(config, request->target);
    if (!backend) {
        send_error(client_fd, 404, "Not Found");
        return;
    }

    int backend_fd = connect_backend(backend);
    if (backend_fd < 0) {
        send_error(client_fd, 502, "Bad Gateway");
        return;
    }
    set_timeout(backend_fd, HTTP_TIMEOUT_SECONDS);

    int failed = send_http_request(backend_fd, request) < 0;
    size_t buffered = total - header_end;
    size_t initial_body = buffered < body_length ? buffered : body_length;
    if (!failed && initial_body > 0 &&
        send_all(backend_fd, input + header_end, initial_body) < 0) failed = 1;
    if (!failed && body_length > initial_body &&
        forward_exact(client_fd, backend_fd, body_length - initial_body) < 0) failed = 1;

    if (failed) {
        close(backend_fd);
        send_error(client_fd, 502, "Bad Gateway");
        return;
    }

    unsigned char buffer[IO_BUFFER_SIZE];
    for (;;) {
        ssize_t count = recv(backend_fd, buffer, sizeof(buffer), 0);
        if (count > 0) {
            if (send_all(client_fd, buffer, (size_t)count) < 0) break;
        } else if (count < 0 && errno == EINTR) {
            continue;
        } else {
            break;
        }
    }
    close(backend_fd);
}

typedef struct {
    int source;
    int destination;
    int client_fd;
    int backend_fd;
} relay_t;

static void relay_bytes(relay_t *relay) {
    unsigned char buffer[IO_BUFFER_SIZE];
    for (;;) {
        ssize_t count = recv(relay->source, buffer, sizeof(buffer), 0);
        if (count > 0) {
            if (send_all(relay->destination, buffer, (size_t)count) < 0) break;
        } else if (count < 0 && errno == EINTR) {
            continue;
        } else {
            break;
        }
    }
    shutdown(relay->client_fd, SHUT_RDWR);
    shutdown(relay->backend_fd, SHUT_RDWR);
}

static void *reverse_relay(void *argument) {
    relay_bytes(argument);
    return NULL;
}

static int response_is_switching_protocols(const unsigned char *data, size_t header_end) {
    const unsigned char *line_end = memchr(data, '\r', header_end);
    if (!line_end) return 0;
    size_t line_length = (size_t)(line_end - data);
    if (line_length >= 128 || memchr(data, '\0', line_length)) return 0;
    char line[128];
    memcpy(line, data, line_length);
    line[line_length] = '\0';
    char version[16];
    int status = 0;
    return sscanf(line, "%15s %d", version, &status) == 2 && status == 101;
}

static void handle_websocket(int client_fd, const server_config_t *config,
                             const request_t *request, const unsigned char *input,
                             size_t total) {
    const backend_t *backend = match_route(config, request->target);
    if (!backend) {
        send_error(client_fd, 404, "Not Found");
        return;
    }
    int backend_fd = connect_backend(backend);
    if (backend_fd < 0) {
        send_error(client_fd, 502, "Bad Gateway");
        return;
    }
    set_timeout(backend_fd, HTTP_TIMEOUT_SECONDS);

    if (send_all(backend_fd, input, total) < 0) {
        close(backend_fd);
        send_error(client_fd, 502, "Bad Gateway");
        return;
    }

    unsigned char response[MAX_HEADER_SIZE];
    size_t response_total = 0;
    size_t response_header_end = 0;
    int result = read_header(backend_fd, response, sizeof(response),
                             &response_total, &response_header_end);
    if (result != 0 || !response_is_switching_protocols(response, response_header_end)) {
        close(backend_fd);
        send_error(client_fd, 502, "Bad Gateway");
        return;
    }
    if (send_all(client_fd, response, response_total) < 0) {
        close(backend_fd);
        return;
    }

    set_timeout(client_fd, 0);
    set_timeout(backend_fd, 0);
    relay_t client_to_backend = {
        .source = client_fd, .destination = backend_fd,
        .client_fd = client_fd, .backend_fd = backend_fd,
    };
    relay_t backend_to_client = {
        .source = backend_fd, .destination = client_fd,
        .client_fd = client_fd, .backend_fd = backend_fd,
    };
    pthread_t reverse;
    if (pthread_create(&reverse, NULL, reverse_relay, &backend_to_client) != 0) {
        shutdown(client_fd, SHUT_RDWR);
        close(backend_fd);
        return;
    }
    relay_bytes(&client_to_backend);
    pthread_join(reverse, NULL);
    close(backend_fd);
}

void handle_connection(int client_fd, const server_config_t *config) {
    set_timeout(client_fd, HTTP_TIMEOUT_SECONDS);
    unsigned char input[MAX_HEADER_SIZE];
    size_t total = 0;
    size_t header_end = 0;
    int result = read_header(client_fd, input, sizeof(input), &total, &header_end);
    if (result != 0) {
        if (result == -2) send_error(client_fd, 431, "Request Header Fields Too Large");
        else send_error(client_fd, 400, "Bad Request");
        return;
    }

    request_t request;
    if (parse_request(input, header_end, &request) < 0) {
        send_error(client_fd, 400, "Bad Request");
        return;
    }

    int websocket = header_has_token(get_header(&request, "Connection"), "Upgrade") &&
                    header_has_token(get_header(&request, "Upgrade"), "websocket");
    if (websocket) {
        handle_websocket(client_fd, config, &request, input, total);
    } else {
        handle_http(client_fd, config, &request, input, total, header_end);
    }
}
