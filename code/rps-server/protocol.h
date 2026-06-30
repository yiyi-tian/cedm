#ifndef RPS_PROTOCOL_H
#define RPS_PROTOCOL_H

#include <sys/types.h>

#include "common.h"

typedef enum {
    PROTO_UNKNOWN,
    PROTO_HTTP,
    PROTO_WEBSOCKET
} protocol_t;

void set_socket_timeout(int fd, int recv_sec, int send_sec);
void handle_client(int client_fd);
int handle_http(int client_fd, char* header_buffer, char* extra_data, int extra_len, int header_len);

char* recv_http_header(int fd, char** extra_data, int* extra_len, int* header_len_out);
int is_keep_alive(http_request_t* req);
protocol_t detect_protocol(char* buffer, int len);
http_request_t* parse_http_request(char* buffer, int header_len);
char* recv_http_body(int fd, int content_length, char* extra_data, int extra_len);
void modify_headers(http_request_t* req, int client_fd, backend_t* backend);
ssize_t send_all(int sockfd, const void* buf, size_t len);
int forward_response(int client_fd, int backend_fd);
http_response_t* parse_http_response(char* buffer, int header_len);

void add_header(http_request_t* req, const char* key, const char* value);
const char* get_header(http_request_t* req, const char* key);
int get_header_int(http_request_t* req, const char* key, int default_val);
void remove_header(http_request_t* req, const char* key);
void free_request(http_request_t* req);
char* serialize_http_request(http_request_t* req);

void send_400(int fd);
void send_502(int fd);
void get_client_ip(int fd, char* ip);
void handle_websocket(int client_fd, char* header_buffer);
int tunnel_bidirectional(int fd1, int fd2);

#endif
