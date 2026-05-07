#include "forward.h"
#include <unistd.h>

int forward_response(int client_fd, int backend_fd) {
    char buf[4096];
    int n;

    while ((n = recv(backend_fd, buf, sizeof(buf), 0)) > 0) {
        send(client_fd, buf, n, 0);
    }

    return 0;
}