#include "thread_pool.h"
#include <stdlib.h>

thread_pool_t* thread_pool_create(int n) {
    thread_pool_t* pool = malloc(sizeof(thread_pool_t));
    pool->count = n;
    return pool;
}

void thread_pool_add_worker(thread_pool_t* pool,
                            void* (*func)(void*),
                            void* arg) {
    pthread_create(&pool->threads[0], NULL, func, arg);
}