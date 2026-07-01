#define _POSIX_C_SOURCE 200809L
#define _GNU_SOURCE

#include "backend_pool.h"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <netdb.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include "config.h"

static backend_conn_t g_backend_pool[BACKEND_POOL_SIZE];
static pthread_mutex_t g_backend_pool_mutex = PTHREAD_MUTEX_INITIALIZER;

static void* pool_cleanup_thread(void* arg) {
    (void)arg;
    while (running) {
        sleep(30);
        cleanup_idle_connections();
    }
    return NULL;
}

void init_backend_pool(void) {
    pthread_mutex_lock(&g_backend_pool_mutex);
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        g_backend_pool[i].fd = -1;
        g_backend_pool[i].is_valid = 0;
        g_backend_pool[i].in_use = 0;
        g_backend_pool[i].request_count = 0;
    }
    pthread_mutex_unlock(&g_backend_pool_mutex);

    pthread_t cleanup_tid;
    pthread_create(&cleanup_tid, NULL, pool_cleanup_thread, NULL);
    pthread_detach(cleanup_tid);

    LOG("Backend connection pool initialized");
}

void cleanup_idle_connections(void) {
    time_t now = time(NULL);
    int cleaned = 0;

    pthread_mutex_lock(&g_backend_pool_mutex);
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid && !g_backend_pool[i].in_use && (now - g_backend_pool[i].last_used) > BACKEND_IDLE_TIMEOUT) {
            LOG("Cleaning idle backend connection: %s:%d fd=%d requests=%d",
                g_backend_pool[i].backend.ip,
                g_backend_pool[i].backend.port,
                g_backend_pool[i].fd,
                g_backend_pool[i].request_count);
            close(g_backend_pool[i].fd);
            g_backend_pool[i].fd = -1;
            g_backend_pool[i].is_valid = 0;
            g_backend_pool[i].request_count = 0;
            cleaned++;
        }
    }
    pthread_mutex_unlock(&g_backend_pool_mutex);

    if (cleaned > 0) {
        LOG("Cleaned %d idle backend connections", cleaned);
    }
}

int connect_backend(backend_t* backend) {
    int sockfd = socket(AF_INET, SOCK_STREAM, 0);
    if (sockfd < 0) {
        perror("socket failed");
        return -1;
    }

    struct addrinfo hints;
    struct addrinfo* res = NULL;

    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;

    char port_str[16];
    snprintf(port_str, sizeof(port_str), "%d", backend->port);

    int ret = getaddrinfo(backend->ip, port_str, &hints, &res);
    if (ret != 0 || !res) {
        LOG("DNS resolve failed: %s:%d (%s)",
            backend->ip, backend->port, gai_strerror(ret));
        close(sockfd);
        return -1;
    }

    struct sockaddr_in* addr = (struct sockaddr_in*)res->ai_addr;

    if (connect(sockfd, (struct sockaddr*)addr, sizeof(*addr)) < 0) {
        perror("connect backend failed");
        freeaddrinfo(res);
        close(sockfd);
        return -1;
    }

    LOG("Backend connected %s:%d fd=%d",backend->ip, backend->port, sockfd);
    
    freeaddrinfo(res);
    return sockfd;
}

int get_backend_conn(backend_t* backend) {
    int new_fd = -1;
    pthread_mutex_lock(&g_backend_pool_mutex);

    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid && !g_backend_pool[i].in_use && strcmp(g_backend_pool[i].backend.ip, backend->ip) == 0 && g_backend_pool[i].backend.port == backend->port) {
            int error = 0;
            socklen_t len = sizeof(error);
            if (getsockopt(g_backend_pool[i].fd, SOL_SOCKET, SO_ERROR, &error, &len) == 0 && error == 0) {
                g_backend_pool[i].in_use = 1;
                g_backend_pool[i].last_used = time(NULL);
                g_backend_pool[i].request_count++;
                int fd = g_backend_pool[i].fd;
                LOG("Reusing backend connection: %s:%d fd=%d slot=%d requests=%d", backend->ip, backend->port, fd, i, g_backend_pool[i].request_count);
                pthread_mutex_unlock(&g_backend_pool_mutex);
                return fd;
            }
            LOG("Backend connection invalid: fd=%d slot=%d", g_backend_pool[i].fd, i);
            close(g_backend_pool[i].fd);
            g_backend_pool[i].fd = -1;
            g_backend_pool[i].is_valid = 0;
        }
    }

    pthread_mutex_unlock(&g_backend_pool_mutex);
    new_fd = connect_backend(backend);
    if (new_fd < 0) {
        return -1;
    }

    pthread_mutex_lock(&g_backend_pool_mutex);
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid && !g_backend_pool[i].in_use && strcmp(g_backend_pool[i].backend.ip, backend->ip) == 0 && g_backend_pool[i].backend.port == backend->port) {
            g_backend_pool[i].in_use = 1;
            g_backend_pool[i].last_used = time(NULL);
            g_backend_pool[i].request_count++;
            int fd = g_backend_pool[i].fd;
            close(new_fd);
            pthread_mutex_unlock(&g_backend_pool_mutex);
            return fd;
        }
    }

    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (!g_backend_pool[i].is_valid) {
            g_backend_pool[i].backend = *backend;
            g_backend_pool[i].fd = new_fd;
            g_backend_pool[i].last_used = time(NULL);
            g_backend_pool[i].in_use = 1;
            g_backend_pool[i].is_valid = 1;
            g_backend_pool[i].request_count = 1;
            LOG("New backend connection: %s:%d fd=%d slot=%d", backend->ip, backend->port, new_fd, i);
            pthread_mutex_unlock(&g_backend_pool_mutex);
            return new_fd;
        }
    }

    LOG("Backend pool full, returning unmanaged connection fd=%d", new_fd);
    pthread_mutex_unlock(&g_backend_pool_mutex);
    return new_fd;
}

void release_backend_conn(backend_t* backend, int fd, int keep_alive) {
    (void)backend;
    pthread_mutex_lock(&g_backend_pool_mutex);

    int found = 0;
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].fd == fd && g_backend_pool[i].is_valid) {
            if (keep_alive) {
                g_backend_pool[i].in_use = 0;
                g_backend_pool[i].last_used = time(NULL);
                LOG("Released backend connection to pool: fd=%d slot=%d requests=%d", fd, i, g_backend_pool[i].request_count);
            } else {
                LOG("Closing backend connection: fd=%d slot=%d requests=%d", fd, i, g_backend_pool[i].request_count);
                close(fd);
                g_backend_pool[i].fd = -1;
                g_backend_pool[i].is_valid = 0;
                g_backend_pool[i].request_count = 0;
            }
            found = 1;
            break;
        }
    }

    if (!found) {
        LOG("Closing unmanaged backend connection: fd=%d", fd);
        close(fd);
    }

    pthread_mutex_unlock(&g_backend_pool_mutex);
}

void shutdown_backend_pool(void) {
    pthread_mutex_lock(&g_backend_pool_mutex);
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid) {
            close(g_backend_pool[i].fd);
            g_backend_pool[i].fd = -1;
            g_backend_pool[i].is_valid = 0;
        }
    }
    pthread_mutex_unlock(&g_backend_pool_mutex);
}
