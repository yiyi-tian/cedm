#ifndef RPS_BACKEND_POOL_H
#define RPS_BACKEND_POOL_H

#include "common.h"
#include "config.h"

void init_backend_pool(void);
void shutdown_backend_pool(void);
int get_backend_conn(backend_t* backend);
void release_backend_conn(backend_t* backend, int fd, int keep_alive);
int cleanup_idle_connections(void);
int connect_backend(backend_t* backend);

#endif
