#define _GNU_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include "../logger.h"
#include "../protocol.h"

volatile sig_atomic_t running = 1;

void log_write(log_level_t level, const char* tag, const char* format, ...) {
    (void)level;
    (void)tag;
    (void)format;
}

typedef struct {
    int client_fd;
    int backend_fd;
    int result;
} tunnel_runner_t;

static void fail(const char* message) {
    fprintf(stderr, "FAIL: %s (errno=%d: %s)\n", message, errno, strerror(errno));
    exit(1);
}

static void set_timeout(int fd) {
    struct timeval timeout = {.tv_sec = 2, .tv_usec = 0};
    if (setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) < 0 ||
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout)) < 0) {
        fail("setsockopt timeout");
    }
}

static void write_exact(int fd, const void* buffer, size_t length) {
    size_t total = 0;
    while (total < length) {
        ssize_t n = send(fd, (const char*)buffer + total, length - total, MSG_NOSIGNAL);
        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n <= 0) {
            fail("send test data");
        }
        total += (size_t)n;
    }
}

static void read_exact(int fd, void* buffer, size_t length) {
    size_t total = 0;
    while (total < length) {
        ssize_t n = recv(fd, (char*)buffer + total, length - total, 0);
        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n <= 0) {
            fail("receive relayed test data");
        }
        total += (size_t)n;
    }
}

static void* run_tunnel(void* arg) {
    tunnel_runner_t* runner = (tunnel_runner_t*)arg;
    runner->result = tunnel_bidirectional(runner->client_fd, runner->backend_fd);
    return NULL;
}

static void join_with_timeout(pthread_t thread) {
    struct timespec deadline;
    if (clock_gettime(CLOCK_REALTIME, &deadline) < 0) {
        fail("clock_gettime");
    }
    deadline.tv_sec += 2;
    int rc = pthread_timedjoin_np(thread, NULL, &deadline);
    if (rc != 0) {
        errno = rc;
        fail("tunnel thread did not exit");
    }
}

static pthread_t start_tunnel(int client_pair[2], int backend_pair[2], tunnel_runner_t* runner) {
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, client_pair) < 0 ||
        socketpair(AF_UNIX, SOCK_STREAM, 0, backend_pair) < 0) {
        fail("socketpair");
    }
    set_timeout(client_pair[0]);
    set_timeout(backend_pair[0]);

    runner->client_fd = client_pair[1];
    runner->backend_fd = backend_pair[1];
    runner->result = -99;

    pthread_t thread;
    int rc = pthread_create(&thread, NULL, run_tunnel, runner);
    if (rc != 0) {
        errno = rc;
        fail("pthread_create test tunnel");
    }
    return thread;
}

static void assert_bidirectional_transfer(int client_fd, int backend_fd) {
    static const unsigned char client_message[] = {0x81, 0x03, 'o', 'n', 'e'};
    static const unsigned char backend_message[] = {0x82, 0x04, 0x00, 0xff, 0x42, 0x7f};
    unsigned char received[sizeof(backend_message)];

    write_exact(client_fd, client_message, sizeof(client_message));
    read_exact(backend_fd, received, sizeof(client_message));
    if (memcmp(received, client_message, sizeof(client_message)) != 0) {
        fail("client-to-backend payload mismatch");
    }

    write_exact(backend_fd, backend_message, sizeof(backend_message));
    read_exact(client_fd, received, sizeof(backend_message));
    if (memcmp(received, backend_message, sizeof(backend_message)) != 0) {
        fail("backend-to-client payload mismatch");
    }
}

static void close_test_fds(int client_pair[2], int backend_pair[2]) {
    close(client_pair[0]);
    close(client_pair[1]);
    close(backend_pair[0]);
    close(backend_pair[1]);
}

static void test_peer_disconnect_stops_both_directions(void) {
    for (int iteration = 0; iteration < 20; iteration++) {
        int client_pair[2];
        int backend_pair[2];
        tunnel_runner_t runner;
        pthread_t thread = start_tunnel(client_pair, backend_pair, &runner);

        assert_bidirectional_transfer(client_pair[0], backend_pair[0]);
        if (shutdown(client_pair[0], SHUT_RDWR) < 0) {
            fail("shutdown client peer");
        }
        join_with_timeout(thread);
        if (runner.result != 0) {
            fail("peer disconnect reported a tunnel failure");
        }

        char byte;
        if (recv(backend_pair[0], &byte, sizeof(byte), 0) != 0) {
            fail("backend peer did not observe tunnel shutdown");
        }
        close_test_fds(client_pair, backend_pair);
    }
}

static void test_server_shutdown_stops_idle_tunnel(void) {
    int client_pair[2];
    int backend_pair[2];
    tunnel_runner_t runner;
    pthread_t thread = start_tunnel(client_pair, backend_pair, &runner);

    assert_bidirectional_transfer(client_pair[0], backend_pair[0]);
    shutdown_active_tunnels();
    join_with_timeout(thread);
    if (runner.result != 0) {
        fail("server shutdown reported a tunnel failure");
    }

    char byte;
    if (recv(client_pair[0], &byte, sizeof(byte), 0) != 0 ||
        recv(backend_pair[0], &byte, sizeof(byte), 0) != 0) {
        fail("idle tunnel peers did not observe server shutdown");
    }
    close_test_fds(client_pair, backend_pair);
}

int main(void) {
    test_peer_disconnect_stops_both_directions();
    test_server_shutdown_stops_idle_tunnel();
    puts("PASS: blocking WebSocket tunnel relay and shutdown");
    return 0;
}
