#ifndef RPS_PROTOCOL_H
#define RPS_PROTOCOL_H
#include "common.h"
#include <stdint.h>

#define QUEUE_LIMIT (64u * 1024u)

/* Every buffer has a hard limit; off is the first unsent/unconsumed byte. */
typedef struct {
    char* data;
    size_t off, len, cap, limit;
} buffer_t;
size_t buffer_size(const buffer_t* b);
int buffer_append(buffer_t* b, const void* data, size_t n);
void buffer_consume(buffer_t* b, size_t n);
void buffer_free(buffer_t* b);

typedef struct {
    char method[16], path[2048], version[16];
    header_entry_t headers[MAX_HEADERS];
    int count, status, keep_alive, websocket, chunked, has_length;
    uint64_t length;
} message_t;

/* Chunk decoder tracks only framing; the wire bytes are forwarded unchanged. */
typedef struct {
    uint64_t remaining, total;
    int chunked, eof_body, done, phase;
    size_t line_len, trailer_bytes;
    char line[MAX_LINE];
} framing_t;
size_t http_header_size(const buffer_t* b);
int http_parse(const char* data, size_t n, int response, message_t* m);
const char* http_header(const message_t* m, const char* key);
int http_token(const char* value, const char* token);
int http_request_wire(const message_t* m, const backend_t* backend, const char* client_ip,
                      buffer_t* out);
int http_response_wire(const message_t* m, int keep_alive, buffer_t* out);
void framing_init(framing_t* f, const message_t* m, int no_body);
/* Returns -1 malformed, -2 total limit exceeded, or 0; used ends at message boundary. */
int framing_feed(framing_t* f, const char* data, size_t n, size_t* used, uint64_t limit);
#endif
