#include "queue.h"
#include <stdlib.h>

queue_t* queue_create() {
    queue_t* q = malloc(sizeof(queue_t));
    q->front = q->rear = 0;
    pthread_mutex_init(&q->lock, NULL);
    pthread_cond_init(&q->cond, NULL);
    return q;
}

void queue_push(queue_t* q, int fd) {
    pthread_mutex_lock(&q->lock);
    q->fds[q->rear++ % 1024] = fd;
    pthread_cond_signal(&q->cond);
    pthread_mutex_unlock(&q->lock);
}

int queue_pop(queue_t* q) {
    pthread_mutex_lock(&q->lock);
    while (q->front == q->rear) {
        pthread_cond_wait(&q->cond, &q->lock);
    }
    int fd = q->fds[q->front++ % 1024];
    pthread_mutex_unlock(&q->lock);
    return fd;
}