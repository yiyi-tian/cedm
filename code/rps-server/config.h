#ifndef RPS_CONFIG_H
#define RPS_CONFIG_H

#include <sys/types.h>

#include "common.h"

#define LOG(fmt, ...) rps_log_record(fmt, ##__VA_ARGS__)

int parse_config_file(const char* config_path, rps_server_config_t* cfg);
backend_t route_match(const char* request_path);

int create_pid_file(void);
int read_pid_file(pid_t* pid_out);
void remove_pid_file(void);

void rps_log_record(const char* fmt, ...);

#endif
