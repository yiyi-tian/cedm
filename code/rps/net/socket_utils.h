#ifndef SOCKET_UTILS_H
#define SOCKET_UTILS_H

#include <sys/types.h>
#include <unistd.h>
#include <stddef.h> 

void set_socket_timeout(int fd, int recv_sec, int send_sec);

char* recv_data(int fd,
                char** extra_data,
                int* extra_len);

ssize_t send_all(int sockfd,
                const void* buf,
                size_t len);

#endif