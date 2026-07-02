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
#include <errno.h>

#include "config.h"
#include "common.h"
#include "logger.h"

extern volatile int running;

static backend_conn_t g_backend_pool[BACKEND_POOL_SIZE];
static pthread_mutex_t g_backend_pool_mutex = PTHREAD_MUTEX_INITIALIZER;
static int g_total_connections_created = 0;
static int g_total_connections_reused = 0;
static int g_total_connections_closed = 0;

static void log_pool_status(void) {
    int active = 0, idle = 0, total = 0;
    pthread_mutex_lock(&g_backend_pool_mutex);
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid) {
            total++;
            if (g_backend_pool[i].in_use) {
                active++;
            } else {
                idle++;
            }
        }
    }
    pthread_mutex_unlock(&g_backend_pool_mutex);
    LOG_INFO("POOL", "[Pool Status] total=%d active=%d idle=%d | created=%d reused=%d closed=%d",
        total, active, idle, g_total_connections_created,
        g_total_connections_reused, g_total_connections_closed);
}

static void* pool_cleanup_thread(void* arg) {
    (void)arg;
    LOG_INFO("POOL", "[Cleanup Thread] Started, checking every 30s");
    while (running) {
        sleep(30);
        int cleaned = cleanup_idle_connections();
        if (cleaned > 0) {
            log_pool_status();
        }
    }
    LOG_INFO("POOL", "[Cleanup Thread] Exiting");
    return NULL;
}

void init_backend_pool(void) {
    pthread_mutex_lock(&g_backend_pool_mutex);
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        g_backend_pool[i].fd = -1;
        g_backend_pool[i].is_valid = 0;
        g_backend_pool[i].in_use = 0;
        g_backend_pool[i].request_count = 0;
        g_backend_pool[i].last_used = 0;
        g_backend_pool[i].created_at = 0;
        g_backend_pool[i].reused_at = 0;
        memset(g_backend_pool[i].backend.ip, 0, sizeof(g_backend_pool[i].backend.ip));
        g_backend_pool[i].backend.port = 0;
    }
    pthread_mutex_unlock(&g_backend_pool_mutex);

    g_total_connections_created = 0;
    g_total_connections_reused = 0;
    g_total_connections_closed = 0;

    pthread_t cleanup_tid;
    pthread_create(&cleanup_tid, NULL, pool_cleanup_thread, NULL);
    pthread_detach(cleanup_tid);

    LOG_INFO("POOL", "[Pool] Backend pool initialized: size=%d idle_timeout=%ds",
        BACKEND_POOL_SIZE, BACKEND_IDLE_TIMEOUT);
    log_pool_status();
}

int cleanup_idle_connections(void) {
    time_t now = time(NULL);
    int cleaned = 0;

    pthread_mutex_lock(&g_backend_pool_mutex);
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid && !g_backend_pool[i].in_use) {
            time_t idle_time = now - g_backend_pool[i].last_used;
            if (idle_time > BACKEND_IDLE_TIMEOUT) {
                LOG_INFO("POOL", "[Cleanup] Idle connection timeout: slot=%d backend=%s:%d fd=%d idle=%lds requests=%d",
                    i,
                    g_backend_pool[i].backend.ip,
                    g_backend_pool[i].backend.port,
                    g_backend_pool[i].fd,
                    (long)idle_time,
                    g_backend_pool[i].request_count);
                close(g_backend_pool[i].fd);
                g_backend_pool[i].fd = -1;
                g_backend_pool[i].is_valid = 0;
                g_backend_pool[i].request_count = 0;
                g_backend_pool[i].in_use = 0;
                g_total_connections_closed++;
                cleaned++;
            }
        }
    }
    pthread_mutex_unlock(&g_backend_pool_mutex);

    if (cleaned > 0) {
        LOG_INFO("POOL", "[Cleanup] Total cleaned: %d connections", cleaned);
    }
    return cleaned;
}

int connect_backend(backend_t* backend) {
    int sockfd = socket(AF_INET, SOCK_STREAM, 0);
    if (sockfd < 0) {
        LOG_INFO("POOL", "[Connect] socket failed: errno=%d", errno);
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
        LOG_INFO("POOL", "[Connect] DNS resolve failed: %s:%d (%s)",
            backend->ip, backend->port, gai_strerror(ret));
        close(sockfd);
        return -1;
    }

    struct sockaddr_in* addr = (struct sockaddr_in*)res->ai_addr;

    if (connect(sockfd, (struct sockaddr*)addr, sizeof(*addr)) < 0) {
        LOG_INFO("POOL", "[Connect] connect failed: %s:%d errno=%d",
            backend->ip, backend->port, errno);
        freeaddrinfo(res);
        close(sockfd);
        return -1;
    }

    LOG_INFO("POOL", "[Connect] New connection established: %s:%d fd=%d",
        backend->ip, backend->port, sockfd);

    freeaddrinfo(res);
    return sockfd;
}

int get_backend_conn(backend_t* backend) {
    int new_fd = -1;

    /* 首先尝试从连接池获取空闲连接 */
    pthread_mutex_lock(&g_backend_pool_mutex);

    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid &&
            !g_backend_pool[i].in_use &&
            strcmp(g_backend_pool[i].backend.ip, backend->ip) == 0 &&
            g_backend_pool[i].backend.port == backend->port) {

            /* 检查连接是否仍然有效 */
            int error = 0;
            socklen_t len = sizeof(error);
            if (getsockopt(g_backend_pool[i].fd, SOL_SOCKET, SO_ERROR, &error, &len) == 0 && error == 0) {
                g_backend_pool[i].in_use = 1;
                g_backend_pool[i].last_used = time(NULL);
                g_backend_pool[i].request_count++;
                int fd = g_backend_pool[i].fd;
                g_total_connections_reused++;

                time_t age = g_backend_pool[i].last_used - g_backend_pool[i].created_at;
                LOG_INFO("POOL", "✅ REUSE: slot=%d %s:%d fd=%d requests=%d age=%lds",
                    i,
                    backend->ip,
                    backend->port,
                    fd,
                    g_backend_pool[i].request_count,
                    (long)age);

                pthread_mutex_unlock(&g_backend_pool_mutex);
                return fd;
            }

            /* 连接无效，清理它 */
            LOG_INFO("POOL", "❌ Invalid connection: slot=%d fd=%d backend=%s:%d",
                i, g_backend_pool[i].fd, backend->ip, backend->port);
            close(g_backend_pool[i].fd);
            g_backend_pool[i].fd = -1;
            g_backend_pool[i].is_valid = 0;
            g_backend_pool[i].request_count = 0;
            g_total_connections_closed++;
        }
    }

    pthread_mutex_unlock(&g_backend_pool_mutex);

    /* 没有可用连接，创建新连接 */
    new_fd = connect_backend(backend);
    if (new_fd < 0) {
        LOG_INFO("POOL", "❌ Failed to create new connection to %s:%d",
            backend->ip, backend->port);
        return -1;
    }

    /* 将新连接加入连接池 */
    pthread_mutex_lock(&g_backend_pool_mutex);

    /* 再次检查是否有其他线程刚刚创建了相同后端的连接 */
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid &&
            !g_backend_pool[i].in_use &&
            strcmp(g_backend_pool[i].backend.ip, backend->ip) == 0 &&
            g_backend_pool[i].backend.port == backend->port) {
            /* 找到了一个空闲连接，使用它而不是新建的 */
            g_backend_pool[i].in_use = 1;
            g_backend_pool[i].last_used = time(NULL);
            g_backend_pool[i].request_count++;
            int fd = g_backend_pool[i].fd;
            close(new_fd);
            g_total_connections_reused++;
            LOG_INFO("POOL", "⚡ RACE: using existing connection fd=%d slot=%d (closed new fd=%d)",
                fd, i, new_fd);
            pthread_mutex_unlock(&g_backend_pool_mutex);
            return fd;
        }
    }

    /* 查找空闲槽位 */
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (!g_backend_pool[i].is_valid) {
            g_backend_pool[i].backend = *backend;
            g_backend_pool[i].fd = new_fd;
            g_backend_pool[i].last_used = time(NULL);
            g_backend_pool[i].created_at = time(NULL);
            g_backend_pool[i].reused_at = 0;
            g_backend_pool[i].in_use = 1;
            g_backend_pool[i].is_valid = 1;
            g_backend_pool[i].request_count = 1;
            g_total_connections_created++;

            LOG_INFO("POOL", "🆕 NEW: slot=%d %s:%d fd=%d (total_created=%d)",
                i, backend->ip, backend->port, new_fd, g_total_connections_created);

            pthread_mutex_unlock(&g_backend_pool_mutex);
            return new_fd;
        }
    }

    /* 连接池已满，返回未管理的连接 */
    LOG_INFO("POOL", "⚠️ Pool FULL! Returning unmanaged connection fd=%d to %s:%d",
        new_fd, backend->ip, backend->port);
    pthread_mutex_unlock(&g_backend_pool_mutex);
    return new_fd;
}

void release_backend_conn(backend_t* backend, int fd, int keep_alive) {
    (void)backend;
    pthread_mutex_lock(&g_backend_pool_mutex);

    int found = 0;
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].fd == fd && g_backend_pool[i].is_valid) {
            if (keep_alive && g_backend_pool[i].in_use) {
                g_backend_pool[i].in_use = 0;
                g_backend_pool[i].last_used = time(NULL);
                LOG_INFO("POOL", "🔄 RELEASE: slot=%d %s:%d fd=%d requests=%d (keep-alive)",
                    i,
                    g_backend_pool[i].backend.ip,
                    g_backend_pool[i].backend.port,
                    fd,
                    g_backend_pool[i].request_count);
            } else if (keep_alive && !g_backend_pool[i].in_use) {
                LOG_INFO("POOL", "⚠️ Double release: slot=%d fd=%d (already idle)", i, fd);
            } else {
                LOG_INFO("POOL", "🔒 CLOSE: slot=%d %s:%d fd=%d requests=%d (no keep-alive)",
                    i,
                    g_backend_pool[i].backend.ip,
                    g_backend_pool[i].backend.port,
                    fd,
                    g_backend_pool[i].request_count);
                close(fd);
                g_backend_pool[i].fd = -1;
                g_backend_pool[i].is_valid = 0;
                g_backend_pool[i].request_count = 0;
                g_backend_pool[i].in_use = 0;
                g_total_connections_closed++;
            }
            found = 1;
            break;
        }
    }

    if (!found) {
        LOG_INFO("POOL", "🔒 CLOSE: unmanaged connection fd=%d", fd);
        close(fd);
    }

    pthread_mutex_unlock(&g_backend_pool_mutex);
}

void shutdown_backend_pool(void) {
    pthread_mutex_lock(&g_backend_pool_mutex);
    int count = 0;
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid) {
            LOG_INFO("POOL", "[Pool] Shutdown: closing slot=%d %s:%d fd=%d requests=%d",
                i,
                g_backend_pool[i].backend.ip,
                g_backend_pool[i].backend.port,
                g_backend_pool[i].fd,
                g_backend_pool[i].request_count);
            close(g_backend_pool[i].fd);
            g_backend_pool[i].fd = -1;
            g_backend_pool[i].is_valid = 0;
            count++;
        }
    }
    pthread_mutex_unlock(&g_backend_pool_mutex);

    LOG_INFO("POOL", "[Pool] Shutdown complete: closed %d connections", count);
    LOG_INFO("POOL", "[Pool] Statistics: created=%d reused=%d closed=%d",
        g_total_connections_created, g_total_connections_reused, g_total_connections_closed);
}