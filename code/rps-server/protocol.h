#ifndef RPS_PROTOCOL_H
#define RPS_PROTOCOL_H

#include <sys/types.h>

#include "common.h"

void set_socket_timeout(int fd, int recv_sec, int send_sec);
void handle_client(int client_fd);

int is_keep_alive(http_request_t* req);
http_request_t* parse_http_request(char* buffer, int header_len);
void modify_headers(http_request_t* req, int client_fd, backend_t* backend);
ssize_t send_all(int sockfd, const void* buf, size_t len);
int forward_response(int client_fd, int backend_fd, const char* request_method);
http_response_t* parse_http_response(char* buffer, int header_len);

void add_header(http_request_t* req, const char* key, const char* value);
const char* get_header(http_request_t* req, const char* key);
void remove_header(http_request_t* req, const char* key);
void free_request(http_request_t* req);
char* serialize_http_request(http_request_t* req);

void send_400(int fd);
void send_502(int fd);
void send_503(int fd);
void get_client_ip(int fd, char* ip);
int tunnel_bidirectional(int fd1, int fd2);
void shutdown_active_tunnels(void);
void shutdown_active_connections(void);
void configure_websocket_limit(int maximum);
void wait_for_websocket_sessions(void);

#endif
