#ifndef RPS_BACKEND_POOL_H
#define RPS_BACKEND_POOL_H

#include "runtime.h"

struct pool_entry;
typedef struct {
    struct pool_entry* entries;
    quota_t* quota;
} backend_pool_t;

/* Each instance belongs to one reactor. Only the total quota is shared. */
void backend_pool_init(backend_pool_t* pool, quota_t* quota);
int backend_pool_take(backend_pool_t* pool, const backend_t* backend, double now);
void backend_pool_track(backend_pool_t* pool, const backend_t* backend, int fd);
void backend_pool_forget(backend_pool_t* pool, int fd);
void backend_pool_release(backend_pool_t* pool, int fd, double now);
void backend_pool_expire(backend_pool_t* pool, double now);
void backend_pool_destroy(backend_pool_t* pool);

#endif
