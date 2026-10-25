#ifndef RPS_BACKEND_POOL_H
#define RPS_BACKEND_POOL_H

#include "common.h"

/* The reactor exclusively owns this pool. No operation waits for socket I/O. */
int backend_pool_init(int capacity);
int backend_pool_take(const backend_t* backend, double now);
void backend_pool_track(const backend_t* backend, int fd);
void backend_pool_forget(int fd);
void backend_pool_release(int fd, double now);
void backend_pool_expire(double now);
void backend_pool_destroy(void);

#endif
