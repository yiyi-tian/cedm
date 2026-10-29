#define _POSIX_C_SOURCE 200809L
#define _GNU_SOURCE

#include "config.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>   /* 新增：用于 errno */
#include <signal.h>
#include <sys/file.h>
#include <arpa/inet.h>
#include <netdb.h>
#include <limits.h>

#include "logger.h"  /* 新增：使用带标签的日志 */

static route_entry_t g_route_table[MAX_ROUTES];
static int g_route_table_size = 0;
static int g_pid_fd = -1;

static int resolve_ipv4(const char* host, char* output, size_t output_size) {
    struct addrinfo hints = {0};
    struct addrinfo* result = NULL;
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    if (getaddrinfo(host, NULL, &hints, &result) != 0 || !result) return -1;
    struct sockaddr_in* address = (struct sockaddr_in*)result->ai_addr;
    int ok = inet_ntop(AF_INET, &address->sin_addr, output, output_size) != NULL;
    freeaddrinfo(result);
    return ok ? 0 : -1;
}

int parse_config_file(const char* config_path, rps_server_config_t* cfg) {
    FILE* fp = fopen(config_path, "r");
    if (!fp) {
        LOG_INFO("CONFIG", "Failed to open config file: %s (errno=%d)", config_path, errno);
        return -1;
    }

    LOG_INFO("CONFIG", "Loading config from: %s", config_path);

    memset(cfg, 0, sizeof(*cfg));
    strcpy(cfg->listen_ip, "0.0.0.0");
    cfg->listen_port = 8001;
    cfg->reactor_threads = DEFAULT_REACTOR_THREADS;
    cfg->backend_pool_size = DEFAULT_BACKEND_POOL_SIZE;
    cfg->queue_capacity = DEFAULT_QUEUE_CAPACITY;
    cfg->max_websocket_connections = DEFAULT_MAX_WEBSOCKET_CONNECTIONS;
    cfg->connect_timeout = DEFAULT_CONNECT_TIMEOUT;
    g_route_table_size = 0;

    char line[1024];
    int line_num = 0;
    while (fgets(line, sizeof(line), fp)) {
        line_num++;
        char* p = line;
        while (*p == ' ' || *p == '\t') {
            p++;
        }
        if (*p == '\0' || *p == '\n' || *p == '#') {
            continue;
        }

        char key[128];
        if (sscanf(p, "%127[^=]", key) != 1) {
            LOG_INFO("CONFIG", "Warning: line %d invalid format, skipping", line_num);
            continue;
        }
        char* eq = strchr(p, '=');
        if (!eq) {
            LOG_INFO("CONFIG", "Warning: line %d missing '=', skipping", line_num);
            continue;
        }
        char* value = eq + 1;

        char* key_end = key + strlen(key) - 1;
        while (key_end >= key && (*key_end == ' ' || *key_end == '\t')) {
            *key_end-- = '\0';
        }
        while (*value == ' ' || *value == '\t') {
            value++;
        }
        char* value_end = value + strlen(value) - 1;
        while (value_end >= value && (*value_end == '\n' || *value_end == '\r' || *value_end == ' ' || *value_end == '\t')) {
            *value_end-- = '\0';
        }

        if (strcmp(key, "listen_ip") == 0) {
            strncpy(cfg->listen_ip, value, sizeof(cfg->listen_ip) - 1);
            LOG_INFO("CONFIG", "  listen_ip = %s", cfg->listen_ip);
        } else if (strcmp(key, "listen_port") == 0) {
            cfg->listen_port = atoi(value);
            LOG_INFO("CONFIG", "  listen_port = %d", cfg->listen_port);
        } else if (strcmp(key, "worker_count") == 0) {
            LOG_ERROR("CONFIG", "worker_count was removed; use reactor_threads (1..64)");
            fclose(fp);
            return -1;
        } else if (strcmp(key, "reactor_threads") == 0) {
            char* end = NULL;
            errno = 0;
            long count = strtol(value, &end, 10);
            if (errno || end == value || *end || count < 1 || count > MAX_REACTOR_THREADS) {
                LOG_ERROR("CONFIG", "reactor_threads must be an integer from 1 to %d", MAX_REACTOR_THREADS);
                fclose(fp);
                return -1;
            }
            cfg->reactor_threads = (int)count;
        } else if (strcmp(key, "backend_pool_size") == 0) {
            cfg->backend_pool_size = atoi(value);
        } else if (strcmp(key, "queue_capacity") == 0) {
            cfg->queue_capacity = atoi(value);
        } else if (strcmp(key, "max_websocket_connections") == 0) {
            cfg->max_websocket_connections = atoi(value);
        } else if (strcmp(key, "connect_timeout") == 0) {
            cfg->connect_timeout = atoi(value);
        } else if (strncmp(key, "route", 5) == 0) {
            if (g_route_table_size >= MAX_ROUTES) {
                LOG_INFO("CONFIG", "Warning: max routes exceeded, ignoring extra route");
                continue;
            }
            char prefix[256];
            char ip[64];
            int port;
            if (sscanf(value, "%255s %63s %d", prefix, ip, &port) == 3) {
                if (strlen(prefix) >= sizeof(g_route_table[0].prefix) ||
                    strlen(ip) >= sizeof(g_route_table[0].backend.ip) ||
                    port <= 0 || port > 65535) {
                    LOG_INFO("CONFIG", "Warning: invalid route at line %d", line_num);
                    continue;
                }
                snprintf(g_route_table[g_route_table_size].prefix,
                         sizeof(g_route_table[g_route_table_size].prefix), "%s", prefix);
                if (resolve_ipv4(ip, g_route_table[g_route_table_size].backend.ip,
                                 sizeof(g_route_table[g_route_table_size].backend.ip)) < 0) {
                    LOG_INFO("CONFIG", "Warning: cannot resolve backend '%s'", ip);
                    continue;
                }
                g_route_table[g_route_table_size].backend.port = port;
                LOG_INFO("CONFIG", "  route[%d] = '%s' -> %s:%d",
                         g_route_table_size, prefix, ip, port);
                g_route_table_size++;
            } else {
                LOG_INFO("CONFIG", "Warning: route format error: '%s' (expected 'prefix ip port')", value);
            }
        }
    }

    fclose(fp);

    if (cfg->listen_port <= 0 || cfg->listen_port > 65535) {
        LOG_INFO("CONFIG", "Invalid listen_port in config: %d", cfg->listen_port);
        return -1;
    }
    if (cfg->backend_pool_size <= 0 || cfg->backend_pool_size > 4096) cfg->backend_pool_size = DEFAULT_BACKEND_POOL_SIZE;
    if (cfg->queue_capacity <= 0 || cfg->queue_capacity > 65535) cfg->queue_capacity = DEFAULT_QUEUE_CAPACITY;
    if (cfg->max_websocket_connections <= 0 || cfg->max_websocket_connections > 2048) cfg->max_websocket_connections = DEFAULT_MAX_WEBSOCKET_CONNECTIONS;
    if (cfg->connect_timeout <= 0 || cfg->connect_timeout > 60) cfg->connect_timeout = DEFAULT_CONNECT_TIMEOUT;
    if (g_route_table_size == 0) {
        LOG_INFO("CONFIG", "ERROR: No routes found in config");
        return -1;
    }

    LOG_INFO("CONFIG", "Config loaded: routes=%d listen=%s:%d reactor_threads=%d queue=%d backend_pool=%d ws=%d connect_timeout=%ds",
             g_route_table_size, cfg->listen_ip, cfg->listen_port, cfg->reactor_threads,
             cfg->queue_capacity, cfg->backend_pool_size, cfg->max_websocket_connections,
             cfg->connect_timeout);
    return 0;
}

backend_t route_match(const char* request_path) {
    int best_len = 0;
    backend_t best_backend;
    memset(&best_backend, 0, sizeof(best_backend));

    for (int i = 0; i < g_route_table_size; i++) {
        const char* prefix = g_route_table[i].prefix;
        int prefix_len = (int)strlen(prefix);

        if (strncmp(request_path, prefix, (size_t)prefix_len) == 0) {
            if (prefix_len > best_len) {
                best_len = prefix_len;
                best_backend = g_route_table[i].backend;
            }
        }
    }

    if (best_len > 0) {
        LOG_INFO("ROUTE", "Matched: '%s' -> %s:%d",
                 request_path, best_backend.ip, best_backend.port);
    } else {
        LOG_INFO("ROUTE", "No route matched for: '%s'", request_path);
    }
    return best_backend;
}

int create_pid_file(void) {
    g_pid_fd = open("/tmp/rps.pid", O_RDWR | O_CREAT, 0644);
    if (g_pid_fd < 0 || flock(g_pid_fd, LOCK_EX | LOCK_NB) < 0) {
        LOG_INFO("RPS", "Failed to create pid file: errno=%d", errno);
        if (g_pid_fd >= 0) close(g_pid_fd);
        g_pid_fd = -1;
        return -1;
    }
    if (ftruncate(g_pid_fd, 0) < 0) {
        close(g_pid_fd);
        g_pid_fd = -1;
        return -1;
    }
    char buf[64];
    int len = snprintf(buf, sizeof(buf), "%d\n", (int)getpid());
    if (write(g_pid_fd, buf, (size_t)len) != len) {
        LOG_INFO("RPS", "Failed to write pid file: errno=%d", errno);
        close(g_pid_fd);
        g_pid_fd = -1;
        return -1;
    }
    LOG_INFO("RPS", "PID file created: /tmp/rps.pid (pid=%d)", (int)getpid());
    return 0;
}

int read_pid_file(pid_t* pid_out) {
    FILE* fp = fopen("/tmp/rps.pid", "r");
    if (!fp) {
        LOG_INFO("RPS", "No PID file found (/tmp/rps.pid)");
        return -1;
    }
    int pid = 0;
    if (fscanf(fp, "%d", &pid) != 1 || pid <= 0) {
        LOG_INFO("RPS", "Invalid PID file content");
        fclose(fp);
        return -1;
    }
    fclose(fp);
    if (kill((pid_t)pid, 0) < 0 && errno == ESRCH) {
        LOG_INFO("RPS", "Stale PID file: %d", pid);
        return -1;
    }
    char proc_path[64];
    char executable[PATH_MAX];
    snprintf(proc_path, sizeof(proc_path), "/proc/%d/exe", pid);
    ssize_t executable_len = readlink(proc_path, executable, sizeof(executable) - 1);
    if (executable_len <= 0) return -1;
    executable[executable_len] = '\0';
    const char* basename = strrchr(executable, '/');
    basename = basename ? basename + 1 : executable;
    if (strcmp(basename, "rps") != 0) {
        LOG_INFO("RPS", "PID %d is not an rps process", pid);
        return -1;
    }
    *pid_out = (pid_t)pid;
    LOG_INFO("RPS", "Read PID from file: %d", pid);
    return 0;
}

void remove_pid_file(void) {
    if (g_pid_fd >= 0) {
        if (unlink("/tmp/rps.pid") == 0) {
            LOG_INFO("RPS", "PID file removed: /tmp/rps.pid");
        }
        flock(g_pid_fd, LOCK_UN);
        close(g_pid_fd);
        g_pid_fd = -1;
    }
}
