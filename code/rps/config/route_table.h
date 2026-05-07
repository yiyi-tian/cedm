#ifndef ROUTE_TABLE_H
#define ROUTE_TABLE_H

#include "proxy/route.h"

typedef struct {
    char prefix[64];
    Backend backend;
} route_t;

extern route_t routes[];
extern int route_count;

#endif