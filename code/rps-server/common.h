#ifndef RPS_COMMON_H
#define RPS_COMMON_H

#define _POSIX_C_SOURCE 200809L
#define _GNU_SOURCE

#include <pthread.h>
#include <signal.h>
#include <stddef.h>

#define MAX_HEADERS 64
#define MAX_LINE 4096
#define MAX_HEADER_SIZE (32 * 1024)
#define KEEP_ALIVE_TIMEOUT 15
#define MAX_KEEP_ALIVE_REQUESTS 100
#define DEFAULT_WORKER_COUNT 128
#define DEFAULT_BACKEND_POOL_SIZE 256
#define DEFAULT_QUEUE_CAPACITY 2048
#define DEFAULT_MAX_WEBSOCKET_CONNECTIONS 256
#define DEFAULT_CONNECT_TIMEOUT 5
#define BACKEND_IDLE_TIMEOUT 60
#define MAX_ROUTES 100

typedef struct {
    char key[64];
    char value[512];
} header_entry_t;

typedef struct {
    char method[16];
    char path[2048];
    char version[16];
    header_entry_t headers[MAX_HEADERS];
    int header_count;
    char* body;
} http_request_t;

typedef struct {
    char version[16];
    int status_code;
    char status_text[64];
    header_entry_t headers[MAX_HEADERS];
    int header_count;
    char* body;
} http_response_t;

typedef struct {
    char ip[32];
    int port;
} backend_t;

typedef struct {
    backend_t backend;
    char prefix[256];
} route_entry_t;

typedef struct {
    char listen_ip[64];
    int listen_port;
    int worker_count;
    int backend_pool_size;
    int queue_capacity;
    int max_websocket_connections;
    int connect_timeout;
} rps_server_config_t;

typedef struct {
    backend_t backend;
    int fd;
    time_t last_used;
    int in_use;
    int is_valid;
    int request_count;
    time_t created_at;
    time_t reused_at;
} backend_conn_t;

extern volatile sig_atomic_t running;

#endif
