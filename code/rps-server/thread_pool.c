#include "thread_pool.h"

#include <stdlib.h>
#include <pthread.h>

#include "logger.h"

extern volatile int running;

queue_t* queue_create(void) {
    queue_t* q = malloc(sizeof(queue_t));
    if (!q) {
        LOG_INFO("THREAD", "queue_create: malloc failed");
        return NULL;
    }
    q->head = NULL;
    q->tail = NULL;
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
        free(node);
        node = next;
        count++;
    }
    pthread_mutex_destroy(&q->mutex);
    pthread_cond_destroy(&q->cond);
    free(q);
    LOG_INFO("THREAD", "Task queue destroyed (freed %d pending tasks)", count);
}

void queue_push(queue_t* q, int fd) {
    node_t* node = malloc(sizeof(node_t));
    if (!node) {
        LOG_INFO("THREAD", "queue_push: malloc failed for fd=%d", fd);
        return;
    }
    node->fd = fd;
    node->next = NULL;

    pthread_mutex_lock(&q->mutex);
    if (!q->head) {
        q->head = node;
        q->tail = node;
    } else {
        q->tail->next = node;
        q->tail = node;
    }
    LOG_INFO("THREAD", "Task enqueued: fd=%d", fd);
    pthread_cond_signal(&q->cond);
    pthread_mutex_unlock(&q->mutex);
}

int queue_pop(queue_t* q) {
    pthread_mutex_lock(&q->mutex);
    while (!q->head && running) {
        pthread_cond_wait(&q->cond, &q->mutex);
    }

    if (!q->head) {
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
    pthread_mutex_unlock(&q->mutex);
    LOG_INFO("THREAD", "Task dequeued: fd=%d", fd);
    return fd;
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

void thread_pool_add_worker(thread_pool_t* pool, void* (*worker)(void*), void* arg) {
    if (!pool || pool->count >= pool->capacity) {
        LOG_INFO("THREAD", "thread_pool_add_worker: pool full or invalid (count=%d, capacity=%d)", 
                 pool ? pool->count : -1, pool ? pool->capacity : -1);
        return;
    }
    pthread_create(&pool->threads[pool->count], NULL, worker, arg);
    pool->count++;
    LOG_INFO("THREAD", "Worker thread %d started (total=%d/%d)", 
             pool->count - 1, pool->count, pool->capacity);
}