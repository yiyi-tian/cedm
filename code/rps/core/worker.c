#include "worker.h"
#include "http/http_handler.h"

void* worker_loop(void* arg) {
    queue_t* queue = (queue_t*)arg;

    while (1) {
        int client_fd = queue_pop(queue);

        if (client_fd == -1) break;

        handle_client(client_fd);
    }

    return NULL;
}