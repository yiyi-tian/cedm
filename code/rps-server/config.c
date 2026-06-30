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

static route_entry_t g_route_table[MAX_ROUTES];
static int g_route_table_size = 0;

void rps_log_record(const char* fmt, ...) {
    time_t now = time(NULL);
    struct tm tm_info;
    char time_buf[32];
    va_list args;

    localtime_r(&now, &tm_info);
    strftime(time_buf, sizeof(time_buf), "%H:%M:%S", &tm_info);

    fprintf(stdout, "[%s] ", time_buf);
    va_start(args, fmt);
    vfprintf(stdout, fmt, args);
    va_end(args);
    fputc('\n', stdout);
    fflush(stdout);
}

int parse_config_file(const char* config_path, rps_server_config_t* cfg) {
    FILE* fp = fopen(config_path, "r");
    if (!fp) {
        LOG("Failed to open config file: %s", config_path);
        return -1;
    }

    memset(cfg, 0, sizeof(*cfg));
    strcpy(cfg->listen_ip, "0.0.0.0");
    cfg->listen_port = 8001;
    cfg->worker_count = 20;
    g_route_table_size = 0;

    char line[1024];
    while (fgets(line, sizeof(line), fp)) {
        char* p = line;
        while (*p == ' ' || *p == '\t') {
            p++;
        }
        if (*p == '\0' || *p == '\n' || *p == '#') {
            continue;
        }

        char key[128];
        if (sscanf(p, "%127[^=]", key) != 1) {
            continue;
        }
        char* eq = strchr(p, '=');
        if (!eq) {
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
        } else if (strcmp(key, "listen_port") == 0) {
            cfg->listen_port = atoi(value);
        } else if (strcmp(key, "worker_count") == 0) {
            cfg->worker_count = atoi(value);
        } else if (strncmp(key, "route", 5) == 0) {
            if (g_route_table_size >= MAX_ROUTES) {
                continue;
            }
            char prefix[256];
            char ip[64];
            int port;
            if (sscanf(value, "%255s %63s %d", prefix, ip, &port) == 3) {
                strncpy(g_route_table[g_route_table_size].prefix, prefix, sizeof(g_route_table[g_route_table_size].prefix) - 1);
                strncpy(g_route_table[g_route_table_size].backend.ip, ip, sizeof(g_route_table[g_route_table_size].backend.ip) - 1);
                g_route_table[g_route_table_size].backend.port = port;
                g_route_table_size++;
            }
        }
    }

    fclose(fp);

    if (cfg->listen_port <= 0 || cfg->listen_port > 65535) {
        LOG("Invalid listen_port in config");
        return -1;
    }
    if (cfg->worker_count <= 0 || cfg->worker_count > 128) {
        cfg->worker_count = 20;
    }
    if (g_route_table_size == 0) {
        LOG("No routes found in config");
        return -1;
    }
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

    LOG("Route matched: %s -> %s:%d", request_path, best_backend.ip, best_backend.port);
    return best_backend;
}

int create_pid_file(void) {
    int fd = open("/tmp/rps.pid", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) {
        return -1;
    }
    char buf[64];
    int len = snprintf(buf, sizeof(buf), "%d\n", (int)getpid());
    if (write(fd, buf, (size_t)len) != len) {
        close(fd);
        return -1;
    }
    close(fd);
    return 0;
}

int read_pid_file(pid_t* pid_out) {
    FILE* fp = fopen("/tmp/rps.pid", "r");
    if (!fp) {
        return -1;
    }
    int pid = 0;
    if (fscanf(fp, "%d", &pid) != 1 || pid <= 0) {
        fclose(fp);
        return -1;
    }
    fclose(fp);
    *pid_out = (pid_t)pid;
    return 0;
}

void remove_pid_file(void) {
    unlink("/tmp/rps.pid");
}
