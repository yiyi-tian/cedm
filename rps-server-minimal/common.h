#ifndef RPS_MINIMAL_COMMON_H
#define RPS_MINIMAL_COMMON_H

#include <stddef.h>

#define MAX_ROUTES 32
#define MAX_HEADERS 64
#define MAX_HEADER_SIZE (16 * 1024)
#define IO_BUFFER_SIZE 8192
#define HTTP_TIMEOUT_SECONDS 15

typedef struct {
    char host[256];
    int port;
} backend_t;

typedef struct {
    char prefix[256];
    backend_t backend;
} route_t;

typedef struct {
    char listen_ip[64];
    int listen_port;
    route_t routes[MAX_ROUTES];
    size_t route_count;
} server_config_t;

typedef struct {
    char key[128];
    char value[1024];
} header_t;

typedef struct {
    char method[16];
    char target[2048];
    char version[16];
    header_t headers[MAX_HEADERS];
    size_t header_count;
} request_t;

#endif
