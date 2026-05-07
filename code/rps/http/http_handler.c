#include "http_parser.h"
#include "http_utils.h"
#include "net/socket_utils.h"
#include "proxy/route.h"
#include "proxy/backend.h"
#include "proxy/forward.h"
#include <unistd.h>
#include <string.h>
#include <stdio.h>

void handle_client(int client_fd) {

    set_socket_timeout(client_fd, 5, 5);

    while (1) {

        char* header_buffer = NULL;
        char* extra_data = NULL;
        int extra_len = 0;

        header_buffer = recv_data(client_fd, &extra_data, &extra_len);

        if (!header_buffer) break;

        protocol_t proto = detect_protocol(header_buffer);

        if (proto == PROTO_HTTP) {

            int keep_alive = handle_http(
                client_fd,
                header_buffer,
                extra_data,
                extra_len
            );

            free(header_buffer);

            if (!keep_alive) break;

        } else {
            send_400(client_fd);
            free(header_buffer);
            break;
        }
    }

    close(client_fd);
}