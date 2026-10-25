#include "common.h"
#include "config.h"
#include "logger.h"
#include "service.h"
#include <pthread.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char** argv) {
    if (argc == 2 && !strcmp(argv[1], "stop")) {
        pid_t pid;
        if (read_pid_file(&pid) < 0 || kill(pid, SIGINT) < 0) {
            return 1;
        }
        return 0;
    }
    if (argc != 4 || strcmp(argv[1], "start") || strcmp(argv[2], "-c")) {
        fprintf(stderr, "Usage: ./rps start -c <config-path> | ./rps stop\n");
        return 1;
    }
    sigset_t shutdown_signals;
    sigemptyset(&shutdown_signals);
    sigaddset(&shutdown_signals, SIGINT);
    sigaddset(&shutdown_signals, SIGTERM);
    if (pthread_sigmask(SIG_BLOCK, &shutdown_signals, NULL) != 0) {
        return 1;
    }
    log_init();
    rps_server_config_t config;
    if (create_pid_file() < 0) {
        log_close();
        return 1;
    }
    int result = 1;
    if (parse_config_file(argv[3], &config) == 0) {
        result = service_run(&config) < 0;
    }
    remove_pid_file();
    log_close();
    return result;
}
