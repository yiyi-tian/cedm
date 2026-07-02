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

#include "logger.h"  /* 新增：使用带标签的日志 */

static route_entry_t g_route_table[MAX_ROUTES];
static int g_route_table_size = 0;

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
    cfg->worker_count = 20;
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
            cfg->worker_count = atoi(value);
            LOG_INFO("CONFIG", "  worker_count = %d", cfg->worker_count);
        } else if (strncmp(key, "route", 5) == 0) {
            if (g_route_table_size >= MAX_ROUTES) {
                LOG_INFO("CONFIG", "Warning: max routes exceeded, ignoring extra route");
                continue;
            }
            char prefix[256];
            char ip[64];
            int port;
            if (sscanf(value, "%255s %63s %d", prefix, ip, &port) == 3) {
                strncpy(g_route_table[g_route_table_size].prefix, prefix, sizeof(g_route_table[g_route_table_size].prefix) - 1);
                strncpy(g_route_table[g_route_table_size].backend.ip, ip, sizeof(g_route_table[g_route_table_size].backend.ip) - 1);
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
    if (cfg->worker_count <= 0 || cfg->worker_count > 128) {
        LOG_INFO("CONFIG", "worker_count adjusted from %d to 20 (valid range: 1-128)", cfg->worker_count);
        cfg->worker_count = 20;
    }
    if (g_route_table_size == 0) {
        LOG_INFO("CONFIG", "ERROR: No routes found in config");
        return -1;
    }

    LOG_INFO("CONFIG", "Config loaded successfully: %d routes, listen %s:%d, workers=%d",
             g_route_table_size, cfg->listen_ip, cfg->listen_port, cfg->worker_count);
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
    int fd = open("/tmp/rps.pid", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) {
        LOG_INFO("RPS", "Failed to create pid file: errno=%d", errno);
        return -1;
    }
    char buf[64];
    int len = snprintf(buf, sizeof(buf), "%d\n", (int)getpid());
    if (write(fd, buf, (size_t)len) != len) {
        LOG_INFO("RPS", "Failed to write pid file: errno=%d", errno);
        close(fd);
        return -1;
    }
    close(fd);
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
    *pid_out = (pid_t)pid;
    LOG_INFO("RPS", "Read PID from file: %d", pid);
    return 0;
}

void remove_pid_file(void) {
    if (unlink("/tmp/rps.pid") == 0) {
        LOG_INFO("RPS", "PID file removed: /tmp/rps.pid");
    }
}