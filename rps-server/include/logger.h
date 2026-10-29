// logger.h
#ifndef LOGGER_H
#define LOGGER_H

#include <stdio.h>
#include <time.h>
#include <string.h>
#include <time.h>

#define LOG_FILE_PATH "./logs/access.log"
#define LOG_MAX_LINE 1024

// 日志级别
typedef enum { LOG_LEVEL_INFO, LOG_LEVEL_WARN, LOG_LEVEL_ERROR, LOG_LEVEL_DEBUG } log_level_t;

// 初始化日志系统（创建目录和文件）
void log_init(void);
void log_set_worker_id(int worker_id);

// 关闭日志系统
void log_close(void);

// 写入日志（同时输出到终端和文件）
void log_write(log_level_t level, const char* tag, const char* format, ...);

// 便捷宏
#define LOG_INFO(tag, ...) log_write(LOG_LEVEL_INFO, tag, __VA_ARGS__)
#define LOG_WARN(tag, ...) log_write(LOG_LEVEL_WARN, tag, __VA_ARGS__)
#define LOG_ERROR(tag, ...) log_write(LOG_LEVEL_ERROR, tag, __VA_ARGS__)
#define LOG_DEBUG(tag, ...) log_write(LOG_LEVEL_DEBUG, tag, __VA_ARGS__)

#endif