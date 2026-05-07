#ifndef HTTP_PARSER_H
#define HTTP_PARSER_H

#include <stddef.h>

typedef struct {
    char key[64];
    char value[256];
} header_kv_t;

typedef struct {
    char method[16];
    char path[256];
    char version[16];

    header_kv_t headers[32];
    int header_count;

    char* body;
} http_request_t;

http_request_t* parse_http_request(char* header_buffer);

void free_request(http_request_t* req);

const char* get_header(http_request_t* req, const char* key);

void add_header(http_request_t* req,
                const char* key,
                const char* value);

#endif