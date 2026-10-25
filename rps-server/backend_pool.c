#include "backend_pool.h"
#include "fault.h"
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

typedef struct pool_entry {
    backend_t backend;
    int fd;
    int in_use;
    double idle_since;
    struct pool_entry* next;
} pool_entry_t;

static int reusable(int fd) {
    char byte;
    ssize_t result;
    do {
        result = recv(fd, &byte, 1, MSG_PEEK | MSG_DONTWAIT);
    } while (result < 0 && errno == EINTR);
    return result < 0 && (errno == EAGAIN || errno == EWOULDBLOCK);
}

void backend_pool_init(backend_pool_t* pool, quota_t* quota) {
    pool->entries = NULL;
    pool->quota = quota;
}

int backend_pool_take(backend_pool_t* pool, const backend_t* backend, double now) {
    backend_pool_expire(pool, now);
    for (pool_entry_t* entry = pool->entries; entry; entry = entry->next) {
        if (!entry->in_use && entry->backend.port == backend->port &&
            !strcmp(entry->backend.ip, backend->ip)) {
            entry->in_use = 1;
            return entry->fd;
        }
    }
    return -1;
}

void backend_pool_track(backend_pool_t* pool, const backend_t* backend, int fd) {
    if (!quota_reserve(pool->quota)) {
        return;
    }
    pool_entry_t* entry = test_fail("pool_alloc") ? NULL : malloc(sizeof(*entry));
    if (!entry) {
        quota_release(pool->quota);
        return; /* An untracked socket remains owned by the request and closes on release. */
    }
    *entry = (pool_entry_t){.backend = *backend, .fd = fd, .in_use = 1, .next = pool->entries};
    pool->entries = entry;
}

void backend_pool_forget(backend_pool_t* pool, int fd) {
    pool_entry_t** current = &pool->entries;
    while (*current) {
        pool_entry_t* entry = *current;
        if (entry->fd == fd) {
            *current = entry->next;
            free(entry);
            quota_release(pool->quota);
            return;
        }
        current = &entry->next;
    }
}

void backend_pool_release(backend_pool_t* pool, int fd, double now) {
    for (pool_entry_t* entry = pool->entries; entry; entry = entry->next) {
        if (entry->fd != fd) {
            continue;
        }
        if (reusable(fd)) {
            entry->in_use = 0;
            entry->idle_since = now;
            return;
        }
        break;
    }
    backend_pool_forget(pool, fd);
    close(fd);
}

void backend_pool_expire(backend_pool_t* pool, double now) {
    pool_entry_t** current = &pool->entries;
    while (*current) {
        pool_entry_t* entry = *current;
        if (!entry->in_use &&
            (now - entry->idle_since >= BACKEND_IDLE_TIMEOUT || !reusable(entry->fd))) {
            *current = entry->next;
            close(entry->fd);
            free(entry);
            quota_release(pool->quota);
        } else {
            current = &entry->next;
        }
    }
}

void backend_pool_destroy(backend_pool_t* pool) {
    while (pool->entries) {
        pool_entry_t* entry = pool->entries;
        pool->entries = entry->next;
        close(entry->fd);
        free(entry);
        quota_release(pool->quota);
    }
}
