// logger.c
#define _POSIX_C_SOURCE 200809L

#include "logger.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>
#include <time.h>
#include <pthread.h>

static FILE* g_log_file = NULL;
static pthread_mutex_t g_log_mutex = PTHREAD_MUTEX_INITIALIZER;
static _Thread_local int g_worker_id = -1;

void log_set_worker_id(int worker_id) {
    g_worker_id = worker_id;
}

// 获取当前时间字符串
static void get_time_str(char* buf, size_t size) {
    time_t now = time(NULL);
    struct tm tm;
    localtime_r(&now, &tm);
    strftime(buf, size, "%Y-%m-%d %H:%M:%S", &tm);
}

// 获取日志级别字符串
static const char* level_str(log_level_t level) {
    switch (level) {
    case LOG_LEVEL_INFO:
        return "INFO";
    case LOG_LEVEL_WARN:
        return "WARN";
    case LOG_LEVEL_ERROR:
        return "ERROR";
    case LOG_LEVEL_DEBUG:
        return "DEBUG";
    default:
        return "UNKNOWN";
    }
}

// 确保目录存在
static void ensure_log_dir(void) {
    char* dir = strdup(LOG_FILE_PATH);
    if (!dir) {
        return;
    }

    char* p = strrchr(dir, '/');
    if (p) {
        *p = '\0';
        // 逐级创建目录
        char* path = dir;
        char* next = path;
        while ((next = strchr(next, '/')) != NULL) {
            *next = '\0';
            mkdir(path, 0755);
            *next = '/';
            next++;
        }
        mkdir(path, 0755);
    }
    free(dir);
}

void log_init(void) {
    ensure_log_dir();

    g_log_file = fopen(LOG_FILE_PATH, "a");
    if (!g_log_file) {
        fprintf(stderr, "Warning: Cannot open log file %s\n", LOG_FILE_PATH);
        return;
    }
    setbuf(g_log_file, NULL); // 无缓冲，实时写入

    LOG_INFO("RPS", "=== RPS Server Started ===");
    LOG_INFO("RPS", "Log file: %s", LOG_FILE_PATH);
}

void log_close(void) {
    if (g_log_file) {
        LOG_INFO("RPS", "=== RPS Server Stopped ===");
        fclose(g_log_file);
        g_log_file = NULL;
    }
}

void log_write(log_level_t level, const char* tag, const char* format, ...) {
    char time_buf[32];
    get_time_str(time_buf, sizeof(time_buf));

    char msg_buf[LOG_MAX_LINE];
    va_list args;
    va_start(args, format);
    vsnprintf(msg_buf, sizeof(msg_buf), format, args);
    va_end(args);

    // 格式化日志： [时间] [级别] [标签] 消息
    char log_line[LOG_MAX_LINE + 64];
    snprintf(log_line, sizeof(log_line), "[%s] [%s] [%s] worker=%d %s\n", time_buf,
             level_str(level), tag, g_worker_id, msg_buf);

    pthread_mutex_lock(&g_log_mutex);
    // 输出到终端
    printf("%s", log_line);
    fflush(stdout);

    // 输出到文件
    if (g_log_file) {
        fputs(log_line, g_log_file);
        fflush(g_log_file);
    }
    pthread_mutex_unlock(&g_log_mutex);
}