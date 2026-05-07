#ifndef ROUTER_H
#define ROUTER_H

typedef struct {
    char ip[64];
    int port;
} Backend;

Backend route_match(const char* path);

#endif