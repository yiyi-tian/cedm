#ifndef RPS_THREAD_POOL_H
#define RPS_THREAD_POOL_H

#include <pthread.h>

typedef struct node {
    int fd;
    struct node* next;
} node_t;

typedef struct {
    node_t* head;
    node_t* tail;
    pthread_mutex_t mutex;
    pthread_cond_t cond;
    int size;
    int capacity;
    int shutting_down;
} queue_t;

typedef struct {
    pthread_t* threads;
    int count;
    int capacity;
} thread_pool_t;

queue_t* queue_create(int capacity);
void queue_destroy(queue_t* q);
int queue_push(queue_t* q, int fd);
int queue_pop(queue_t* q);
void queue_shutdown(queue_t* q);

thread_pool_t* thread_pool_create(int count);
void thread_pool_destroy(thread_pool_t* pool);
int thread_pool_add_worker(thread_pool_t* pool, void* (*worker)(void*), void* arg);

#endif
