#include "backend_pool.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

typedef struct {
    backend_t backend;
    int fd;
    int in_use;
    double idle_since;
} pool_entry_t;

static pool_entry_t* g_entries;
static int g_capacity;

/* A readable idle socket is closed or contains unsolicited bytes: never reuse it. */
static int reusable(int fd) {
    char byte;
    ssize_t result;
    do {
        result = recv(fd, &byte, 1, MSG_PEEK | MSG_DONTWAIT);
    } while (result < 0 && errno == EINTR);
    return result < 0 && (errno == EAGAIN || errno == EWOULDBLOCK);
}

int backend_pool_init(int capacity) {
    g_entries = calloc((size_t)capacity, sizeof(*g_entries));
    if (!g_entries) {
        return -1;
    }
    g_capacity = capacity;
    for (int i = 0; i < capacity; i++) {
        g_entries[i].fd = -1;
    }
    return 0;
}

int backend_pool_take(const backend_t* backend, double now) {
    backend_pool_expire(now);
    for (int i = 0; i < g_capacity; i++) {
        pool_entry_t* entry = &g_entries[i];
        if (entry->fd >= 0 && !entry->in_use && entry->backend.port == backend->port &&
            !strcmp(entry->backend.ip, backend->ip)) {
            entry->in_use = 1;
            return entry->fd;
        }
    }
    return -1;
}

void backend_pool_track(const backend_t* backend, int fd) {
    for (int i = 0; i < g_capacity; i++) {
        if (g_entries[i].fd < 0) {
            g_entries[i] = (pool_entry_t){.backend = *backend, .fd = fd, .in_use = 1};
            return;
        }
    }
    /* A full pool does not block new requests; untracked connections close on release. */
}

void backend_pool_forget(int fd) {
    for (int i = 0; i < g_capacity; i++) {
        if (g_entries[i].fd == fd) {
            g_entries[i].fd = -1;
            return;
        }
    }
}

void backend_pool_release(int fd, double now) {
    for (int i = 0; i < g_capacity; i++) {
        pool_entry_t* entry = &g_entries[i];
        if (entry->fd != fd) {
            continue;
        }
        if (reusable(fd)) {
            entry->in_use = 0;
            entry->idle_since = now;
            return;
        }
        entry->fd = -1;
        break;
    }
    close(fd);
}

void backend_pool_expire(double now) {
    for (int i = 0; i < g_capacity; i++) {
        pool_entry_t* entry = &g_entries[i];
        if (entry->fd >= 0 && !entry->in_use &&
            (now - entry->idle_since >= BACKEND_IDLE_TIMEOUT || !reusable(entry->fd))) {
            close(entry->fd);
            entry->fd = -1;
        }
    }
}

void backend_pool_destroy(void) {
    for (int i = 0; i < g_capacity; i++) {
        if (g_entries[i].fd >= 0) {
            close(g_entries[i].fd);
        }
    }
    free(g_entries);
    g_entries = NULL;
    g_capacity = 0;
}
