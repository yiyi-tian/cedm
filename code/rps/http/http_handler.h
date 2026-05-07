#ifndef HTTP_HANDLER_H
#define HTTP_HANDLER_H

#include <stdlib.h>   
#include <string.h>   
#include "http/http_handler.h"
#include "proxy/route.h"
#include "net/socket_utils.h"

void handle_client(int client_fd);
int handle_http(int client_fd,
                char* header_buffer,
                char* extra_data,
                int extra_len);

#endif