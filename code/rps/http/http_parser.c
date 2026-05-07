#include "http_parser.h"
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

http_request_t* parse_http_request(char* header_buffer) {

    if (!header_buffer) return NULL;

    http_request_t* req = malloc(sizeof(http_request_t));
    if (!req) return NULL;

    memset(req, 0, sizeof(http_request_t));

    char* saveptr;
    char* line = strtok_r(header_buffer, "\r\n", &saveptr);

    if (!line) {
        free(req);
        return NULL;
    }

    // request line
    if (sscanf(line, "%s %s %s",
               req->method,
               req->path,
               req->version) != 3) {
        free(req);
        return NULL;
    }

    // headers
    while ((line = strtok_r(NULL, "\r\n", &saveptr))) {

        if (strlen(line) == 0) break;

        char* colon = strchr(line, ':');
        if (!colon) continue;

        *colon = '\0';

        char* key = line;
        char* value = colon + 1;

        while (*value == ' ') value++;

        add_header(req, key, value);
    }

    return req;
}

void free_request(http_request_t* req) {
    if (!req) return;

    if (req->body) free(req->body);

    free(req);
}