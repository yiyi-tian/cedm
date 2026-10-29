#ifndef RPS_MINIMAL_CONFIG_H
#define RPS_MINIMAL_CONFIG_H

#include "common.h"

int load_config(const char *path, server_config_t *config);
const backend_t *match_route(const server_config_t *config, const char *target);

#endif
