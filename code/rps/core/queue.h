#ifndef QUEUE_H
#define QUEUE_H

#include <pthread.h>

typedef struct {
    int fds[1024];
    int front;
    int rear;

    pthread_mutex_t lock;
    pthread_cond_t cond;
} queue_t;

queue_t* queue_create();
void queue_push(queue_t* q, int fd);
int queue_pop(queue_t* q);

#endif