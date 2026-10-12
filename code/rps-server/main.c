#define _POSIX_C_SOURCE 200809L
#define _GNU_SOURCE

#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "backend_pool.h"
#include "common.h"
#include "config.h"
#include "protocol.h"
#include "thread_pool.h"
#include "logger.h"

volatile sig_atomic_t running = 1;
static volatile sig_atomic_t g_shutdown_signal = 0;

static int g_listen_fd = -1;
static queue_t* g_task_queue = NULL;
static thread_pool_t* g_thread_pool = NULL;
static rps_server_config_t g_server_config;

static void signal_handler(int sig) {
    g_shutdown_signal = sig;
    running = 0;
}

static void* worker_loop(void* arg) {
    queue_t* task_queue = (queue_t*)arg;

    pthread_t tid = pthread_self();
    LOG_INFO("WORKER", "Thread %lu started", (unsigned long)tid);

    while (1) {
        int client_fd = queue_pop(task_queue);
        if (client_fd == -1) {
            break;
        }
        if (client_fd >= 0) {
            LOG_INFO("WORKER", "Thread %lu handling fd=%d", (unsigned long)tid, client_fd);
            handle_client(client_fd);
        }
    }

    LOG_INFO("WORKER", "Thread %lu exiting", (unsigned long)tid);
    return NULL;
}

static int rps_server_init(const char* config_path) {
    struct sockaddr_in server_addr;

    log_init(); 

    if (parse_config_file(config_path, &g_server_config) < 0) {
        LOG_ERROR("CONFIG", "Failed to parse config file: %s", config_path);
        return -1;
    }

    g_listen_fd = socket(AF_INET, SOCK_STREAM, 0);
    if (g_listen_fd < 0) {
        LOG_ERROR("NET", "socket failed: errno=%d", errno);
        return -1;
    }

    memset(&server_addr, 0, sizeof(server_addr));
    server_addr.sin_family = AF_INET;
    server_addr.sin_port = htons(g_server_config.listen_port);
    if (inet_pton(AF_INET, g_server_config.listen_ip, &server_addr.sin_addr) <= 0) {
        LOG_ERROR("CONFIG", "invalid listen_ip: %s", g_server_config.listen_ip);
        close(g_listen_fd);
        g_listen_fd = -1;
        return -1;
    }

    int opt = 1;
    setsockopt(g_listen_fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    if (bind(g_listen_fd, (struct sockaddr*)&server_addr, sizeof(server_addr)) < 0) {
        LOG_ERROR("NET", "bind failed: errno=%d", errno);
        close(g_listen_fd);
        g_listen_fd = -1;
        return -1;
    }

    if (listen(g_listen_fd, 1024) < 0) {
        LOG_ERROR("NET", "listen failed: errno=%d", errno);
        close(g_listen_fd);
        g_listen_fd = -1;
        return -1;
    }

    if (init_backend_pool(g_server_config.backend_pool_size, g_server_config.connect_timeout) < 0) {
        return -1;
    }
    configure_websocket_limit(g_server_config.max_websocket_connections);

    g_thread_pool = thread_pool_create(g_server_config.worker_count);
    g_task_queue = queue_create(g_server_config.queue_capacity);
    if (!g_thread_pool || !g_task_queue) {
        LOG_ERROR("RPS", "failed to create worker pool or queue");
        return -1;
    }

    LOG_INFO("RPS", "Thread pool initialized: %d workers", g_server_config.worker_count);

    for (int i = 0; i < g_server_config.worker_count; i++) {
        if (thread_pool_add_worker(g_thread_pool, worker_loop, (void*)g_task_queue) < 0) {
            LOG_ERROR("RPS", "failed to start all worker threads");
            queue_shutdown(g_task_queue);
            thread_pool_destroy(g_thread_pool);
            g_thread_pool = NULL;
            return -1;
        }
    }

    LOG_INFO("RPS", "Server listening on %s:%d", 
             g_server_config.listen_ip, g_server_config.listen_port);
    return 0;
}

static void rps_server_shutdown(void) {
    running = 0;

    if (g_listen_fd >= 0) {
        close(g_listen_fd);
        g_listen_fd = -1;
    }

    shutdown_active_connections();
    shutdown_active_tunnels();

    queue_shutdown(g_task_queue);

    if (g_thread_pool) {
        thread_pool_destroy(g_thread_pool);
        g_thread_pool = NULL;
    }

    shutdown_active_tunnels();
    wait_for_websocket_sessions();

    if (g_task_queue) {
        queue_destroy(g_task_queue);
        g_task_queue = NULL;
    }

    shutdown_backend_pool();
    remove_pid_file();

    LOG_INFO("RPS", "Server shutdown complete");
    log_close();
}

int main(int argc, char** argv) {
    if (argc >= 2 && strcmp(argv[1], "stop") == 0) {
        pid_t pid;
        if (read_pid_file(&pid) < 0) {
            LOG_INFO("RPS", "No running rps process found");
            return 1;
        }
        if (kill(pid, SIGINT) < 0) {
            LOG_INFO("RPS", "Failed to stop pid=%d errno=%d", (int)pid, errno);
            return 1;
        }
        LOG_INFO("RPS", "Stop signal sent to pid=%d", (int)pid);
        return 0;
    }

    if (argc != 4 || strcmp(argv[1], "start") != 0 || strcmp(argv[2], "-c") != 0) {
        fprintf(stderr, "Usage: ./rps start -c <config-path>\n");
        fprintf(stderr, "   or: ./rps stop\n");
        return 1;
    }

    struct sigaction sa;
    sigset_t shutdown_signals;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = signal_handler;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);

    sigemptyset(&shutdown_signals);
    sigaddset(&shutdown_signals, SIGINT);
    sigaddset(&shutdown_signals, SIGTERM);
    if (pthread_sigmask(SIG_BLOCK, &shutdown_signals, NULL) != 0) {
        fprintf(stderr, "Failed to block shutdown signals\n");
        return 1;
    }

    running = 1;
    g_shutdown_signal = 0;
    if (create_pid_file() < 0) {
        fprintf(stderr, "Failed to acquire pid file\n");
        return 1;
    }

    if (rps_server_init(argv[3]) < 0) {
        rps_server_shutdown();
        return 1;
    }

    if (pthread_sigmask(SIG_UNBLOCK, &shutdown_signals, NULL) != 0) {
        LOG_ERROR("RPS", "Failed to unblock shutdown signals");
        rps_server_shutdown();
        return 1;
    }

    while (running) {
        int client_fd;
        struct sockaddr_in client_addr;
        socklen_t client_len = sizeof(client_addr);

        client_fd = accept(g_listen_fd, (struct sockaddr*)&client_addr, &client_len);
        if (client_fd >= 0) {
            LOG_INFO("ACCEPT", "fd=%d from %s:%d", 
                     client_fd, inet_ntoa(client_addr.sin_addr), ntohs(client_addr.sin_port));
            if (queue_push(g_task_queue, client_fd) < 0) {
                LOG_WARN("ACCEPT", "Task queue full; rejecting fd=%d", client_fd);
                send_503(client_fd);
                close(client_fd);
            }
        } else {
            if (errno == EINTR && !running) {
                break;
            }
            if (errno == EINTR) {
                continue;
            }
            LOG_ERROR("NET", "accept failed errno=%d", errno);
        }
    }

    if (g_shutdown_signal != 0) {
        LOG_INFO("RPS", "Received signal %d, shutting down...", (int)g_shutdown_signal);
    }

    rps_server_shutdown();
    return 0;
}
