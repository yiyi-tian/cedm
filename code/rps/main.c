#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <signal.h>
#include <arpa/inet.h>
#include "core/thread_pool.h"
#include "core/queue.h"
#include "core/worker.h"

volatile int running = 1;

void signal_handler(int sig) {
    running = 0;
}

int main() {
    int listen_fd;
    struct sockaddr_in server_addr;

    signal(SIGINT, signal_handler);

    listen_fd = socket(AF_INET, SOCK_STREAM, 0);

    int opt = 1;
    setsockopt(listen_fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    server_addr.sin_family = AF_INET;
    server_addr.sin_addr.s_addr = INADDR_ANY;
    server_addr.sin_port = htons(8000);

    bind(listen_fd, (struct sockaddr*)&server_addr, sizeof(server_addr));
    listen(listen_fd, 1024);

    queue_t* queue = queue_create();
    thread_pool_t* pool = thread_pool_create(4);

    for (int i = 0; i < 4; i++) {
        thread_pool_add_worker(pool, worker_loop, queue);
    }

    printf("Gateway listening on :8000\n");

    while (running) {
        int client_fd = accept(listen_fd, NULL, NULL);
        if (client_fd >= 0) {
            queue_push(queue, client_fd);
        }
    }

    close(listen_fd);
    return 0;
}