#define _POSIX_C_SOURCE 200809L

#include "config.h"

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static char *trim(char *text) {
    while (isspace((unsigned char)*text)) text++;
    char *end = text + strlen(text);
    while (end > text && isspace((unsigned char)end[-1])) end--;
    *end = '\0';
    return text;
}

int load_config(const char *path, server_config_t *config) {
    FILE *file = fopen(path, "r");
    if (!file) return -1;

    memset(config, 0, sizeof(*config));
    snprintf(config->listen_ip, sizeof(config->listen_ip), "0.0.0.0");
    config->listen_port = 8001;

    char line[2048];
    while (fgets(line, sizeof(line), file)) {
        char *entry = trim(line);
        if (*entry == '\0' || *entry == '#') continue;

        char *separator = strchr(entry, '=');
        if (!separator) continue;
        *separator = '\0';
        char *key = trim(entry);
        char *value = trim(separator + 1);

        if (strcmp(key, "listen_ip") == 0) {
            if (strlen(value) >= sizeof(config->listen_ip)) goto invalid;
            snprintf(config->listen_ip, sizeof(config->listen_ip), "%s", value);
        } else if (strcmp(key, "listen_port") == 0) {
            char *end = NULL;
            long port = strtol(value, &end, 10);
            if (!end || *end != '\0' || port < 1 || port > 65535) goto invalid;
            config->listen_port = (int)port;
        } else if (strncmp(key, "route", 5) == 0) {
            if (config->route_count >= MAX_ROUTES) goto invalid;
            route_t *route = &config->routes[config->route_count];
            char extra;
            if (sscanf(value, "%255s %255s %d %c", route->prefix,
                       route->backend.host, &route->backend.port, &extra) != 3 ||
                route->prefix[0] != '/' || route->backend.port < 1 ||
                route->backend.port > 65535) {
                goto invalid;
            }
            config->route_count++;
        }
        /* Unknown keys are intentionally ignored for enhanced-config compatibility. */
    }

    fclose(file);
    return config->route_count > 0 ? 0 : -1;

invalid:
    fclose(file);
    return -1;
}

const backend_t *match_route(const server_config_t *config, const char *target) {
    const backend_t *best = NULL;
    size_t best_length = 0;

    for (size_t i = 0; i < config->route_count; i++) {
        size_t length = strlen(config->routes[i].prefix);
        if (length > best_length && strncmp(target, config->routes[i].prefix, length) == 0) {
            best = &config->routes[i].backend;
            best_length = length;
        }
    }
    return best;
}
