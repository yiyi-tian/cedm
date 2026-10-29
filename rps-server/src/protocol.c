#include "protocol.h"
#include <ctype.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

size_t buffer_size(const buffer_t* buffer) {
    return buffer->len - buffer->off;
}

int buffer_append(buffer_t* buffer, const void* data, size_t n) {
    size_t live = buffer_size(buffer);
    if (n > buffer->limit - live) {
        return -1;
    }
    if (buffer->off && buffer->len + n > buffer->cap) {
        memmove(buffer->data, buffer->data + buffer->off, live);
        buffer->len = live;
        buffer->off = 0;
    }
    if (buffer->len + n > buffer->cap) {
        size_t cap = buffer->cap ? buffer->cap : 4096;
        while (cap < buffer->len + n && cap < buffer->limit) {
            cap *= 2;
        }
        if (cap > buffer->limit) {
            cap = buffer->limit;
        }
        char* p = realloc(buffer->data, cap);
        if (!p) {
            return -1;
        }
        buffer->data = p;
        buffer->cap = cap;
    }
    if (n) {
        memcpy(buffer->data + buffer->len, data, n);
    }
    buffer->len += n;
    return 0;
}

void buffer_consume(buffer_t* buffer, size_t n) {
    buffer->off += n;
    if (buffer->off == buffer->len) {
        buffer->off = buffer->len = 0;
    }
}

void buffer_free(buffer_t* buffer) {
    free(buffer->data);
    buffer->data = NULL;
    buffer->off = buffer->len = buffer->cap = 0;
}

size_t http_header_size(const buffer_t* buffer) {
    for (size_t i = buffer->off; i + 3 < buffer->len; i++) {
        if (!memcmp(buffer->data + i, "\r\n\r\n", 4)) {
            return i + 4 - buffer->off;
        }
    }
    return 0;
}

const char* http_header(const message_t* message, const char* key) {
    for (int i = 0; i < message->count; i++) {
        if (!strcasecmp(message->headers[i].key, key)) {
            return message->headers[i].value;
        }
    }
    return NULL;
}

int http_token(const char* v, const char* t) {
    if (!v) {
        return 0;
    }
    while (*v) {
        while (*v == ',' || *v == ' ' || *v == '\t') {
            v++;
        }
        const char* end = strchr(v, ',');
        if (!end) {
            end = v + strlen(v);
        }
        const char* trim = end;
        while (trim > v && (trim[-1] == ' ' || trim[-1] == '\t')) {
            trim--;
        }
        if ((size_t)(trim - v) == strlen(t) && !strncasecmp(v, t, (size_t)(trim - v))) {
            return 1;
        }
        v = end;
    }
    return 0;
}

static int decimal(const char* v, uint64_t* out) {
    if (!*v) {
        return -1;
    }
    uint64_t n = 0;
    for (; *v; v++) {
        if (!isdigit((unsigned char)*v) || n > (UINT64_MAX - (unsigned)(*v - '0')) / 10) {
            return -1;
        }
        n = n * 10 + (unsigned)(*v - '0');
    }
    *out = n;
    return 0;
}

int http_parse(const char* data, size_t n, int response, message_t* message) {
    if (n > MAX_HEADER_SIZE || memchr(data, 0, n)) {
        return -1;
    }
    char* copy = malloc(n + 1);
    if (!copy) {
        return -1;
    }
    memcpy(copy, data, n);
    copy[n] = 0;
    memset(message, 0, sizeof(*message));
    char *line = copy, *end = strstr(line, "\r\n"), extra;
    if (!end || (size_t)(end - line) >= MAX_LINE) {
        goto bad;
    }
    *end = 0;
    if (response) {
        if (sscanf(line, "%15s %d", message->version, &message->status) != 2 ||
            message->status < 100 || message->status > 599) {
            goto bad;
        }
    } else if (sscanf(line, "%15s %2047s %15s %c", message->method, message->path, message->version,
                      &extra) != 3) {
        goto bad;
    }
    if (strcmp(message->version, "HTTP/1.1") && strcmp(message->version, "HTTP/1.0")) {
        goto bad;
    }
    line = end + 2;
    while (*line) {
        end = strstr(line, "\r\n");
        if (!end) {
            goto bad;
        }
        if (end == line) {
            break;
        }
        *end = 0;
        char* colon = strchr(line, ':');
        if (!colon || colon == line || message->count >= MAX_HEADERS) {
            goto bad;
        }
        *colon = 0;
        for (char* p = line; *p; p++) {
            if (!isalnum((unsigned char)*p) && !strchr("!#$%&'*+-.^_`|~", *p)) {
                goto bad;
            }
        }
        char* value = colon + 1;
        while (*value == ' ' || *value == '\t') {
            value++;
        }
        char* tail = value + strlen(value);
        while (tail > value && (tail[-1] == ' ' || tail[-1] == '\t')) {
            *--tail = 0;
        }
        for (char* p = value; *p; p++) {
            if ((unsigned char)*p < 32 && *p != '\t') {
                goto bad;
            }
        }
        if (strlen(line) >= sizeof(message->headers[0].key) ||
            strlen(value) >= sizeof(message->headers[0].value)) {
            goto bad;
        }
        strcpy(message->headers[message->count].key, line);
        strcpy(message->headers[message->count++].value, value);
        if (!strcasecmp(line, "Content-Length")) {
            if (message->has_length || decimal(value, &message->length) < 0) {
                goto bad;
            }
            message->has_length = 1;
        }
        line = end + 2;
    }
    int transfer_count = 0;
    for (int i = 0; i < message->count; i++) {
        if (!strcasecmp(message->headers[i].key, "Transfer-Encoding")) {
            transfer_count++;
        }
    }
    if (transfer_count > 1) {
        goto bad;
    }
    const char* te = http_header(message, "Transfer-Encoding");
    /* Only the coding actually implemented by the original proxy is accepted. */
    if (te && (message->has_length || strcasecmp(te, "chunked"))) {
        goto bad;
    }
    message->chunked = te != NULL;
    const char* connection = http_header(message, "Connection");
    if (http_token(connection, "Content-Length") || http_token(connection, "Transfer-Encoding")) {
        goto bad;
    }
    message->keep_alive =
        !http_token(connection, "close") &&
        (!strcmp(message->version, "HTTP/1.1") || http_token(connection, "keep-alive"));
    message->websocket = http_token(connection, "Upgrade") &&
                         http_token(http_header(message, "Upgrade"), "websocket");
    free(copy);
    return 0;
bad:
    free(copy);
    return -1;
}

static int field(buffer_t* buffer, const char* key, const char* value) {
    return buffer_append(buffer, key, strlen(key)) || buffer_append(buffer, ": ", 2) ||
                   buffer_append(buffer, value, strlen(value)) || buffer_append(buffer, "\r\n", 2)
               ? -1
               : 0;
}

static int hop(const message_t* message, const char* key) {
    return !strcasecmp(key, "Connection") || !strcasecmp(key, "Proxy-Connection") ||
           !strcasecmp(key, "Keep-Alive") || !strcasecmp(key, "TE") ||
           !strcasecmp(key, "Upgrade") || http_token(http_header(message, "Connection"), key);
}

int http_request_wire(const message_t* message, const backend_t* backend, const char* ip,
                      buffer_t* out) {
    char line[4096];
    int n = snprintf(line, sizeof(line), "%s %s %s\r\n", message->method, message->path,
                     message->version);
    if (n < 0 || (size_t)n >= sizeof(line) || buffer_append(out, line, (size_t)n)) {
        return -1;
    }
    for (int i = 0; i < message->count; i++) {
        const char* key = message->headers[i].key;
        if (hop(message, key) || !strcasecmp(key, "Expect") || !strcasecmp(key, "Host") ||
            !strcasecmp(key, "X-Real-IP") || !strcasecmp(key, "X-Forwarded-For") ||
            !strcasecmp(key, "X-Forwarded-Host") || !strcasecmp(key, "X-Forwarded-Proto")) {
            continue;
        }
        if (field(out, key, message->headers[i].value)) {
            return -1;
        }
    }
    snprintf(line, sizeof(line), "%s:%d", backend->ip, backend->port);
    if (field(out, "Host", line) || field(out, "X-Real-IP", ip) ||
        field(out, "X-Forwarded-Proto", "http")) {
        return -1;
    }
    const char *host = http_header(message, "Host"), *xff = http_header(message, "X-Forwarded-For");
    if (host && field(out, "X-Forwarded-Host", host)) {
        return -1;
    }
    snprintf(line, sizeof(line), "%s%s%s", xff ? xff : "", xff ? ", " : "", ip);
    if (field(out, "X-Forwarded-For", line)) {
        return -1;
    }
    if (field(out, "Connection", message->websocket ? "Upgrade" : "keep-alive")) {
        return -1;
    }
    if (message->websocket && field(out, "Upgrade", "websocket")) {
        return -1;
    }
    return buffer_append(out, "\r\n", 2);
}

int http_response_wire(const message_t* message, int keep_alive, buffer_t* out) {
    /* Preserve the backend status line separately in reactor; this writes headers only. */
    for (int i = 0; i < message->count; i++) {
        if (hop(message, message->headers[i].key)) {
            continue;
        }
        if (field(out, message->headers[i].key, message->headers[i].value)) {
            return -1;
        }
    }
    if (field(out, "Connection",
              message->status == 101 ? "Upgrade"
              : keep_alive           ? "keep-alive"
                                     : "close")) {
        return -1;
    }
    if (message->status == 101 && field(out, "Upgrade", "websocket")) {
        return -1;
    }
    return buffer_append(out, "\r\n", 2);
}

void framing_init(framing_t* frame, const message_t* message, int no_body) {
    memset(frame, 0, sizeof(*frame));
    frame->chunked = message->chunked;
    frame->remaining = message->length;
    frame->eof_body = !message->chunked && !message->has_length;
    frame->done = no_body || (!frame->chunked && !frame->eof_body && !frame->remaining);
}

int framing_feed(framing_t* frame, const char* data, size_t n, size_t* used, uint64_t limit) {
    *used = 0;
    if (!frame->chunked) {
        size_t take = n;
        if (frame->done) {
            take = 0;
        } else if (!frame->eof_body && frame->remaining < take) {
            take = (size_t)frame->remaining;
        }
        if (take > limit - frame->total) {
            return -2;
        }
        frame->total += take;
        *used = take;
        if (!frame->eof_body) {
            frame->remaining -= take;
            if (!frame->remaining) {
                frame->done = 1;
            }
        }
        return 0;
    }
    while (*used < n && !frame->done) {
        if (frame->total >= limit) {
            return -2;
        }
        unsigned char c = (unsigned char)data[(*used)++];
        frame->total++;
        if (frame->phase == 1) {
            if (!--frame->remaining) {
                frame->phase = 2;
            }
            continue;
        }
        if (frame->phase == 2) {
            if (c != '\r') {
                return -1;
            }
            frame->phase = 3;
            continue;
        }
        if (frame->phase == 3) {
            if (c != '\n') {
                return -1;
            }
            frame->phase = 0;
            continue;
        }
        if (frame->line_len >= sizeof(frame->line) - 1) {
            return -1;
        }
        frame->line[frame->line_len++] = (char)c;
        if (frame->phase == 4 && ++frame->trailer_bytes > MAX_HEADER_SIZE) {
            return -1;
        }
        if (c == '\n') {
            if (frame->line_len < 2 || frame->line[frame->line_len - 2] != '\r') {
                return -1;
            }
            frame->line[frame->line_len - 2] = 0;
            if (frame->phase == 4) {
                if (frame->line_len == 2) {
                    frame->done = 1;
                } else if (!strchr(frame->line, ':')) {
                    return -1;
                }
            } else {
                char* end;
                errno = 0;
                if (!isxdigit((unsigned char)frame->line[0])) {
                    return -1;
                }
                unsigned long long size = strtoull(frame->line, &end, 16);
                if (errno || (*end && *end != ';')) {
                    return -1;
                }
                if (size > limit - frame->total) {
                    return -2;
                }
                frame->remaining = size;
                frame->phase = size ? 1 : 4;
            }
            frame->line_len = 0;
        }
    }
    return 0;
}
