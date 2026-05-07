#ifndef THREAD_POOL_H
#define THREAD_POOL_H

#include <pthread.h>

typedef struct {
    pthread_t threads[32];
    int count;
} thread_pool_t;

thread_pool_t* thread_pool_create(int n);

void thread_pool_add_worker(thread_pool_t* pool,
                            void* (*func)(void*),
                            void* arg);

#endif