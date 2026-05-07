#ifndef HTTP_UTILS_H
#define HTTP_UTILS_H

#include "http_parser.h"

const char* get_header(http_request_t* req, const char* key);

void add_header(http_request_t* req,
                const char* key,
                const char* value);

int is_keep_alive(http_request_t* req);

void modify_headers(http_request_t* req,
                    int client_fd,
                    void* backend);

int get_header_int(http_request_t* req,
                   const char* key,
                   int default_value);

char* serialize_http_request(http_request_t* req);

#endif