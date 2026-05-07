#include "backend.h"
#include <arpa/inet.h>
#include <unistd.h>

int connect_backend(Backend* b) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);

    struct sockaddr_in addr;
    addr.sin_family = AF_INET;
    addr.sin_port = htons(b->port);
    inet_pton(AF_INET, b->ip, &addr.sin_addr);

    if (connect(fd, (struct sockaddr*)&addr, sizeof(addr)) < 0) {
        close(fd);
        return -1;
    }

    return fd;
}