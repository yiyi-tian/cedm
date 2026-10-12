#define _POSIX_C_SOURCE 200809L
#define _GNU_SOURCE

#include "backend_pool.h"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>
#include <errno.h>

#include "config.h"
#include "common.h"
#include "logger.h"

static backend_conn_t* g_backend_pool = NULL;
static int g_backend_pool_capacity = 0;
static int g_connect_timeout = DEFAULT_CONNECT_TIMEOUT;
static pthread_mutex_t g_backend_pool_mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_cleanup_cond = PTHREAD_COND_INITIALIZER;
static pthread_t g_cleanup_tid;
static int g_cleanup_started = 0;
static int g_cleanup_stop = 0;
static int g_total_connections_created = 0;
static int g_total_connections_reused = 0;
static int g_total_connections_closed = 0;

static void log_pool_status(void) {
    int active = 0, idle = 0, total = 0;
    pthread_mutex_lock(&g_backend_pool_mutex);
    for (int i = 0; i < g_backend_pool_capacity; i++) {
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
    pthread_mutex_lock(&g_backend_pool_mutex);
    while (!g_cleanup_stop) {
        struct timespec deadline;
        clock_gettime(CLOCK_REALTIME, &deadline);
        deadline.tv_sec += 30;
        pthread_cond_timedwait(&g_cleanup_cond, &g_backend_pool_mutex, &deadline);
        if (g_cleanup_stop) break;
        pthread_mutex_unlock(&g_backend_pool_mutex);
        int cleaned = cleanup_idle_connections();
        if (cleaned > 0) {
            log_pool_status();
        }
        pthread_mutex_lock(&g_backend_pool_mutex);
    }
    pthread_mutex_unlock(&g_backend_pool_mutex);
    LOG_INFO("POOL", "[Cleanup Thread] Exiting");
    return NULL;
}

int init_backend_pool(int capacity, int connect_timeout) {
    pthread_mutex_lock(&g_backend_pool_mutex);
    g_backend_pool = calloc((size_t)capacity, sizeof(*g_backend_pool));
    if (!g_backend_pool) {
        pthread_mutex_unlock(&g_backend_pool_mutex);
        return -1;
    }
    g_backend_pool_capacity = capacity;
    g_connect_timeout = connect_timeout;
    g_cleanup_stop = 0;
    for (int i = 0; i < g_backend_pool_capacity; i++) {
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

    int rc = pthread_create(&g_cleanup_tid, NULL, pool_cleanup_thread, NULL);
    if (rc != 0) {
        free(g_backend_pool);
        g_backend_pool = NULL;
        g_backend_pool_capacity = 0;
        return -1;
    }
    g_cleanup_started = 1;

    LOG_INFO("POOL", "[Pool] Backend pool initialized: size=%d idle_timeout=%ds",
        g_backend_pool_capacity, BACKEND_IDLE_TIMEOUT);
    log_pool_status();
    return 0;
}

int cleanup_idle_connections(void) {
    time_t now = time(NULL);
    int cleaned = 0;

    pthread_mutex_lock(&g_backend_pool_mutex);
    for (int i = 0; i < g_backend_pool_capacity; i++) {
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
    struct timeval timeout = {.tv_sec = g_connect_timeout, .tv_usec = 0};
    setsockopt(sockfd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout));

    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)backend->port);
    if (inet_pton(AF_INET, backend->ip, &addr.sin_addr) != 1 ||
        connect(sockfd, (struct sockaddr*)&addr, sizeof(addr)) < 0) {
        LOG_INFO("POOL", "[Connect] connect failed: %s:%d errno=%d",
            backend->ip, backend->port, errno);
        close(sockfd);
        return -1;
    }

    LOG_INFO("POOL", "[Connect] New connection established: %s:%d fd=%d",
        backend->ip, backend->port, sockfd);

    return sockfd;
}

int get_backend_conn(backend_t* backend) {
    int new_fd = -1;

    /* 首先尝试从连接池获取空闲连接 */
    pthread_mutex_lock(&g_backend_pool_mutex);

    for (int i = 0; i < g_backend_pool_capacity; i++) {
        if (g_backend_pool[i].is_valid &&
            !g_backend_pool[i].in_use &&
            strcmp(g_backend_pool[i].backend.ip, backend->ip) == 0 &&
            g_backend_pool[i].backend.port == backend->port) {

            /* 检查连接是否仍然有效 */
            char probe;
            ssize_t probe_rc = recv(g_backend_pool[i].fd, &probe, 1, MSG_PEEK | MSG_DONTWAIT);
            if (probe_rc < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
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

    /* 查找空闲槽位 */
    for (int i = 0; i < g_backend_pool_capacity; i++) {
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
    for (int i = 0; i < g_backend_pool_capacity; i++) {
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
    if (g_cleanup_started) {
        pthread_mutex_lock(&g_backend_pool_mutex);
        g_cleanup_stop = 1;
        pthread_cond_signal(&g_cleanup_cond);
        pthread_mutex_unlock(&g_backend_pool_mutex);
        pthread_join(g_cleanup_tid, NULL);
        g_cleanup_started = 0;
    }
    pthread_mutex_lock(&g_backend_pool_mutex);
    int count = 0;
    for (int i = 0; i < g_backend_pool_capacity; i++) {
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
    free(g_backend_pool);
    g_backend_pool = NULL;
    g_backend_pool_capacity = 0;
    pthread_mutex_unlock(&g_backend_pool_mutex);

    LOG_INFO("POOL", "[Pool] Shutdown complete: closed %d connections", count);
    LOG_INFO("POOL", "[Pool] Statistics: created=%d reused=%d closed=%d",
        g_total_connections_created, g_total_connections_reused, g_total_connections_closed);
}
