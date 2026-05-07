#include "http_utils.h"
#include <string.h>
#include <stdio.h>
#include <stdlib.h>

const char* get_header(http_request_t* req, const char* key) {

    for (int i = 0; i < req->header_count; i++) {
        if (strcasecmp(req->headers[i].key, key) == 0) {
            return req->headers[i].value;
        }
    }

    return NULL;
}

void add_header(http_request_t* req,
                const char* key,
                const char* value) {

    if (req->header_count >= 32) {
        return; // 防溢出
    }

    strncpy(req->headers[req->header_count].key, key, 63);
    strncpy(req->headers[req->header_count].value, value, 255);

    req->header_count++;
}

int is_keep_alive(http_request_t* req) {

    const char* conn = get_header(req, "Connection");

    if (conn && strcasecmp(conn, "close") == 0) {
        return 0;
    }

    if (strcmp(req->version, "HTTP/1.1") == 0) {
        return 1;
    }

    return 0;
}

int get_header_int(http_request_t* req,
                   const char* key,
                   int default_value) {

    const char* v = get_header(req, key);
    if (!v) return default_value;

    return atoi(v);
}

/*
 * 最简 HTTP 序列化
 */
char* serialize_http_request(http_request_t* req) {

    char* buf = malloc(4096);
    if (!buf) return NULL;

    snprintf(buf, 4096,
             "%s %s %s\r\n"
             "Host: backend\r\n"
             "Connection: keep-alive\r\n"
             "\r\n",
             req->method,
             req->path,
             req->version);

    return buf;
}

void modify_headers(http_request_t* req,
                    int client_fd,
                    void* backend) {
    
}