#include "thread_pool.h"

#include <stdlib.h>
#include <pthread.h>
#include <signal.h>
#include <unistd.h>

#include "logger.h"

extern volatile sig_atomic_t running;

queue_t* queue_create(int capacity) {
    queue_t* q = malloc(sizeof(queue_t));
    if (!q) {
        LOG_INFO("THREAD", "queue_create: malloc failed");
        return NULL;
    }
    q->head = NULL;
    q->tail = NULL;
    q->size = 0;
    q->capacity = capacity;
    q->shutting_down = 0;
    pthread_mutex_init(&q->mutex, NULL);
    pthread_cond_init(&q->cond, NULL);
    LOG_INFO("THREAD", "Task queue created");
    return q;
}

void queue_destroy(queue_t* q) {
    if (!q) {
        return;
    }
    node_t* node = q->head;
    int count = 0;
    while (node) {
        node_t* next = node->next;
        if (node->fd >= 0) close(node->fd);
        free(node);
        node = next;
        count++;
    }
    pthread_mutex_destroy(&q->mutex);
    pthread_cond_destroy(&q->cond);
    free(q);
    LOG_INFO("THREAD", "Task queue destroyed (freed %d pending tasks)", count);
}

int queue_push(queue_t* q, int fd) {
    node_t* node = malloc(sizeof(node_t));
    if (!node) {
        LOG_INFO("THREAD", "queue_push: malloc failed for fd=%d", fd);
        return -1;
    }
    node->fd = fd;
    node->next = NULL;

    pthread_mutex_lock(&q->mutex);
    if (q->shutting_down || q->size >= q->capacity) {
        pthread_mutex_unlock(&q->mutex);
        free(node);
        return -1;
    }
    if (!q->head) {
        q->head = node;
        q->tail = node;
    } else {
        q->tail->next = node;
        q->tail = node;
    }
    q->size++;
    LOG_INFO("THREAD", "Task enqueued: fd=%d", fd);
    pthread_cond_signal(&q->cond);
    pthread_mutex_unlock(&q->mutex);
    return 0;
}

int queue_pop(queue_t* q) {
    pthread_mutex_lock(&q->mutex);
    while (!q->head && !q->shutting_down) {
        pthread_cond_wait(&q->cond, &q->mutex);
    }

    if (q->shutting_down || !q->head) {
        pthread_mutex_unlock(&q->mutex);
        return -1;
    }

    node_t* node = q->head;
    int fd = node->fd;
    q->head = q->head->next;
    if (!q->head) {
        q->tail = NULL;
    }
    free(node);
    q->size--;
    pthread_mutex_unlock(&q->mutex);
    LOG_INFO("THREAD", "Task dequeued: fd=%d", fd);
    return fd;
}

void queue_shutdown(queue_t* q) {
    if (!q) return;
    pthread_mutex_lock(&q->mutex);
    q->shutting_down = 1;
    pthread_cond_broadcast(&q->cond);
    pthread_mutex_unlock(&q->mutex);
}

thread_pool_t* thread_pool_create(int count) {
    thread_pool_t* pool = malloc(sizeof(thread_pool_t));
    if (!pool) {
        LOG_INFO("THREAD", "thread_pool_create: malloc failed");
        return NULL;
    }
    pool->threads = malloc(sizeof(pthread_t) * count);
    if (!pool->threads) {
        LOG_INFO("THREAD", "thread_pool_create: malloc threads failed");
        free(pool);
        return NULL;
    }
    pool->count = 0;
    pool->capacity = count;

    LOG_INFO("THREAD", "Thread pool created: capacity=%d workers", count);
    return pool;
}

void thread_pool_destroy(thread_pool_t* pool) {
    if (!pool) {
        return;
    }
    LOG_INFO("THREAD", "Destroying thread pool: waiting for %d workers to join", pool->count);
    for (int i = 0; i < pool->count; i++) {
        pthread_join(pool->threads[i], NULL);
    }
    free(pool->threads);
    free(pool);
    LOG_INFO("THREAD", "Thread pool destroyed");
}

int thread_pool_add_worker(thread_pool_t* pool, void* (*worker)(void*), void* arg) {
    if (!pool || pool->count >= pool->capacity) {
        LOG_INFO("THREAD", "thread_pool_add_worker: pool full or invalid (count=%d, capacity=%d)", 
                 pool ? pool->count : -1, pool ? pool->capacity : -1);
        return -1;
    }
    int rc = pthread_create(&pool->threads[pool->count], NULL, worker, arg);
    if (rc != 0) {
        LOG_ERROR("THREAD", "pthread_create failed: error=%d", rc);
        return -1;
    }
    pool->count++;
    LOG_INFO("THREAD", "Worker thread %d started (total=%d/%d)", 
             pool->count - 1, pool->count, pool->capacity);
    return 0;
}
