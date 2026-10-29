#ifndef RPS_RUNTIME_H
#define RPS_RUNTIME_H

#include "common.h"
#include <assert.h>
#include <stdatomic.h>
#include <stdbool.h>

/* Immutable limit plus an atomic reservation count, shared by all reactors. */
typedef struct {
    atomic_int used;
    int limit;
} quota_t;

static inline void quota_init(quota_t* quota, int limit) {
    atomic_init(&quota->used, 0);
    quota->limit = limit;
}

static inline bool quota_reserve(quota_t* quota) {
    int used = atomic_load(&quota->used);
    while (used < quota->limit) {
        if (atomic_compare_exchange_weak(&quota->used, &used, used + 1)) {
            return true;
        }
    }
    return false;
}

static inline void quota_release(quota_t* quota) {
    int previous = atomic_fetch_sub(&quota->used, 1);
    assert(previous > 0);
    (void)previous;
}

typedef struct {
    atomic_bool stopping;
    atomic_bool failed;
    quota_t clients;
    quota_t websockets;
    quota_t backends;
} server_shared_t;

#endif
