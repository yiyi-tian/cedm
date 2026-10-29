#define _POSIX_C_SOURCE 200809L

#include "common.h"
#include "config.h"
#include "proxy.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define PID_FILE "/tmp/rps-minimal.pid"

static volatile sig_atomic_t running = 1;
static int listen_fd = -1;
static server_config_t server_config;

typedef struct {
    int client_fd;
    const server_config_t *config;
} connection_argument_t;

static void stop_handler(int signal_number) {
    (void)signal_number;
    running = 0;
    if (listen_fd >= 0) close(listen_fd);
    listen_fd = -1;
}

static int write_pid_file(void) {
    int fd = open(PID_FILE, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return -1;
    char text[32];
    int length = snprintf(text, sizeof(text), "%ld\n", (long)getpid());
    int ok = length > 0 && write(fd, text, (size_t)length) == length;
    close(fd);
    return ok ? 0 : -1;
}

static int stop_server(void) {
    FILE *file = fopen(PID_FILE, "r");
    if (!file) {
        fprintf(stderr, "rps-minimal is not running\n");
        return 1;
    }
    long pid = 0;
    int valid = fscanf(file, "%ld", &pid) == 1 && pid > 1;
    fclose(file);
    if (!valid || kill((pid_t)pid, 0) < 0) {
        unlink(PID_FILE);
        fprintf(stderr, "stale PID file\n");
        return 1;
    }
    if (kill((pid_t)pid, SIGTERM) < 0) {
        perror("kill");
        return 1;
    }
    return 0;
}

static void block_stop_signals(void) {
    sigset_t signals;
    sigemptyset(&signals);
    sigaddset(&signals, SIGINT);
    sigaddset(&signals, SIGTERM);
    pthread_sigmask(SIG_BLOCK, &signals, NULL);
}

static void *connection_main(void *argument) {
    connection_argument_t *connection = argument;
    int client_fd = connection->client_fd;
    const server_config_t *config = connection->config;
    free(connection);

    block_stop_signals();
    handle_connection(client_fd, config);
    close(client_fd);
    return NULL;
}

static int create_listener(const server_config_t *config) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    int reuse = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));

    struct sockaddr_in address;
    memset(&address, 0, sizeof(address));
    address.sin_family = AF_INET;
    address.sin_port = htons((uint16_t)config->listen_port);
    if (inet_pton(AF_INET, config->listen_ip, &address.sin_addr) != 1 ||
        bind(fd, (struct sockaddr *)&address, sizeof(address)) < 0 ||
        listen(fd, 128) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

int main(int argc, char **argv) {
    if (argc == 2 && strcmp(argv[1], "stop") == 0) return stop_server();
    if (argc != 4 || strcmp(argv[1], "start") != 0 || strcmp(argv[2], "-c") != 0) {
        fprintf(stderr, "Usage: ./rps start -c <config-path>\n       ./rps stop\n");
        return 1;
    }
    if (load_config(argv[3], &server_config) < 0) {
        fprintf(stderr, "invalid config: %s\n", argv[3]);
        return 1;
    }

    struct sigaction action;
    memset(&action, 0, sizeof(action));
    action.sa_handler = stop_handler;
    sigemptyset(&action.sa_mask);
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGTERM, &action, NULL);
    signal(SIGPIPE, SIG_IGN);

    listen_fd = create_listener(&server_config);
    if (listen_fd < 0) {
        perror("listen");
        return 1;
    }
    if (write_pid_file() < 0) {
        perror("pid file");
        close(listen_fd);
        return 1;
    }
    fprintf(stderr, "rps-minimal listening on %s:%d\n",
            server_config.listen_ip, server_config.listen_port);

    pthread_attr_t attributes;
    pthread_attr_init(&attributes);
    pthread_attr_setdetachstate(&attributes, PTHREAD_CREATE_DETACHED);

    while (running) {
        int client_fd = accept(listen_fd, NULL, NULL);
        if (client_fd < 0) {
            if (errno == EINTR) continue;
            if (!running || errno == EBADF || errno == EINVAL) break;
            perror("accept");
            continue;
        }

        connection_argument_t *argument = malloc(sizeof(*argument));
        if (!argument) {
            static const char unavailable[] =
                "HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
            send(client_fd, unavailable, sizeof(unavailable) - 1, MSG_NOSIGNAL);
            close(client_fd);
            continue;
        }
        argument->client_fd = client_fd;
        argument->config = &server_config;

        pthread_t thread;
        int result = pthread_create(&thread, &attributes, connection_main, argument);
        if (result != 0) {
            free(argument);
            static const char unavailable[] =
                "HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
            send(client_fd, unavailable, sizeof(unavailable) - 1, MSG_NOSIGNAL);
            close(client_fd);
        }
    }

    pthread_attr_destroy(&attributes);
    if (listen_fd >= 0) close(listen_fd);
    unlink(PID_FILE);
    return 0;
}
