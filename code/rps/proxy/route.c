#include "route.h"
#include "config/route_table.h"
#include <string.h>

Backend route_match(const char* path) {
    for (int i = 0; i < route_count; i++) {
        if (strncmp(path, routes[i].prefix,
                    strlen(routes[i].prefix)) == 0) {
            return routes[i].backend;
        }
    }
    Backend b = {"127.0.0.1", 9000};
    return b;
}