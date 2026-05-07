#include "socket_utils.h"
#include <unistd.h>
#include <string.h>
#include <stdlib.h>
#include <errno.h>
#include <sys/socket.h>
#include <sys/time.h>

void set_socket_timeout(int fd, int recv_sec, int send_sec) {
    struct timeval tv;

    tv.tv_sec = recv_sec;
    tv.tv_usec = 0;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));

    tv.tv_sec = send_sec;
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
}

ssize_t send_all(int sockfd, const void* buf, size_t len) {
    size_t total = 0;

    while (total < len) {
        ssize_t n = send(sockfd,
                         (const char*)buf + total,
                         len - total,
                         MSG_NOSIGNAL);

        if (n <= 0) {
            if (errno == EINTR) continue;
            if (errno == EAGAIN) continue;
            return -1;
        }

        total += n;
    }

    return total;
}

/*
 * 简化版 recv_data：
 * 只做 HTTP header + extra_data 分离
 */
char* recv_data(int fd, char** extra_data, int* extra_len) {
    int cap = 4096;
    int total = 0;

    char* buf = malloc(cap);
    if (!buf) return NULL;

    while (1) {

        if (total + 1024 > cap) {
            cap *= 2;
            char* tmp = realloc(buf, cap);
            if (!tmp) {
                free(buf);
                return NULL;
            }
            buf = tmp;
        }

        int n = recv(fd, buf + total, cap - total, 0);
        if (n <= 0) {
            free(buf);
            return NULL;
        }

        total += n;

        // 找 \r\n\r\n
        for (int i = 0; i < total - 4; i++) {
            if (memcmp(buf + i, "\r\n\r\n", 4) == 0) {

                int header_len = i + 4;

                *extra_len = total - header_len;

                if (*extra_len > 0) {
                    *extra_data = malloc(*extra_len);
                    memcpy(*extra_data,
                           buf + header_len,
                           *extra_len);
                } else {
                    *extra_data = NULL;
                    *extra_len = 0;
                }

                buf[header_len] = '\0';
                return buf;
            }
        }
    }
}