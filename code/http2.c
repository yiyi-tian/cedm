#define _POSIX_C_SOURCE 200809L
#define _GNU_SOURCE 
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <signal.h>
#include <errno.h>
#include <pthread.h>
#include <sys/time.h>
#include <time.h>
#include <sys/select.h>
#include <fcntl.h>
#include <stdarg.h>

#define LOG(fmt, ...) rps_log_record(fmt, ##__VA_ARGS__)

#define MAX_HEADERS 64
#define MAX_LINE 4096
#define KEEP_ALIVE_TIMEOUT 15
#define MAX_KEEP_ALIVE_REQUESTS 100
#define BACKEND_POOL_SIZE 50
#define BACKEND_IDLE_TIMEOUT 60

typedef struct {
    char key[64];
    char value[512];
} header_entry_t;

typedef struct {
    char method[16];
    char path[2048];
    char version[16];
    header_entry_t headers[MAX_HEADERS];
    int header_count;
    char* body;
} http_request_t;

typedef struct {
    char version[16];
    int status_code;
    char status_text[64];
    header_entry_t headers[MAX_HEADERS];
    int header_count;
    char* body;
} http_response_t;

typedef struct {
    char ip[32];
    int port;
} backend_t;

typedef struct {
    backend_t backend;
    char prefix[256];
} route_entry_t;

typedef struct {
    char listen_ip[64];
    int listen_port;
    int worker_count;
} rps_server_config_t;

// 后端连接池条目
typedef struct {
    backend_t backend;
    int fd;
    time_t last_used;
    int in_use;
    int is_valid;
    int request_count;
} backend_conn_t;

static route_entry_t g_route_table[100];
static int g_route_table_size = 0;

// 后端连接池
static backend_conn_t g_backend_pool[BACKEND_POOL_SIZE];
static pthread_mutex_t g_backend_pool_mutex = PTHREAD_MUTEX_INITIALIZER;

typedef struct node {
    int fd;
    struct node* next;
} node_t;

typedef struct {
    node_t* head;
    node_t* tail;
    pthread_mutex_t mutex;
    pthread_cond_t cond;
} queue_t;

typedef struct {
    pthread_t* threads;
    int count;
} thread_pool_t;

volatile int running = 1;
static int g_listen_fd = -1;
static queue_t* g_task_queue = NULL;
static thread_pool_t* g_thread_pool = NULL;
static rps_server_config_t g_server_config;

// 新增函数声明
void init_backend_pool();
int get_backend_conn(backend_t* backend);
void release_backend_conn(backend_t* backend, int fd, int keep_alive);
void cleanup_idle_connections();
void* pool_cleanup_thread(void* arg);
int read_line_from_socket(int fd, char* buf, int max_len);
int read_chunked_body(int backend_fd, int client_fd);

queue_t* queue_create();
void queue_destroy(queue_t* q);
void queue_push(queue_t* q, int fd);
int queue_pop(queue_t* q);
thread_pool_t* thread_pool_create(int count);
void thread_pool_destroy(thread_pool_t* pool);
void thread_pool_add_worker(thread_pool_t* pool, void* (*worker)(void*), void* arg);
void signal_handler(int sig);
void* worker_loop(void* arg);
void handle_client(int client_fd);
int handle_http(int client_fd, char* header_buffer, char* extra_data, int extra_len, int header_len);
void set_socket_timeout(int fd, int recv_sec, int send_sec);
char* recv_http_header(int fd, char** extra_data, int* extra_len, int* header_len_out);
int is_keep_alive(http_request_t* req);
typedef enum {
    PROTO_UNKNOWN,
    PROTO_HTTP,
    PROTO_WEBSOCKET
} protocol_t;
protocol_t detect_protocol(char* buffer, int len);
http_request_t* parse_http_request(char* buffer, int header_len);
char* recv_http_body(int fd, int content_length, char* extra_data, int extra_len);
backend_t route_match(const char* request_path);
int connect_backend(backend_t* backend);
void modify_headers(http_request_t *req, int client_fd, backend_t *backend);
ssize_t send_all(int sockfd, const void *buf, size_t len);
int forward_response(int client_fd, int backend_fd);
http_response_t* parse_http_response(char* buffer, int header_len);
void add_header(http_request_t* req, const char* key, const char* value);
const char* get_header(http_request_t* req, const char* key);
int get_header_int(http_request_t* req, const char* key, int default_val);
void remove_header(http_request_t* req, const char* key);
void free_request(http_request_t* req);
char* serialize_http_request(http_request_t* req);
void send_400(int fd);
void send_502(int fd);
void get_client_ip(int fd, char* ip);
int contains_double_crlf(char* buffer, int len);
static int find_crlf(char* buf, int start, int end);
void handle_websocket(int client_fd, char* header_buffer);
int tunnel_bidirectional(int fd1, int fd2);
void rps_log_record(const char* fmt, ...);
int rps_server_init(const char* config_path);
void rps_server_shutdown();
int parse_config_file(const char* config_path, rps_server_config_t* cfg);
int create_pid_file();
int read_pid_file(pid_t* pid_out);
void remove_pid_file();

// ============ 后端连接池实现 ============
void init_backend_pool() {
    pthread_mutex_lock(&g_backend_pool_mutex);
    
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        g_backend_pool[i].fd = -1;
        g_backend_pool[i].is_valid = 0;
        g_backend_pool[i].in_use = 0;
        g_backend_pool[i].request_count = 0;
    }
    
    pthread_mutex_unlock(&g_backend_pool_mutex);
    
    // 启动清理线程
    pthread_t cleanup_tid;
    pthread_create(&cleanup_tid, NULL, pool_cleanup_thread, NULL);
    pthread_detach(cleanup_tid);
    
    LOG("Backend connection pool initialized");
}

void* pool_cleanup_thread(void* arg) {
    while (running) {
        sleep(30);
        cleanup_idle_connections();
    }
    return NULL;
}

void cleanup_idle_connections() {
    time_t now = time(NULL);
    int cleaned = 0;
    
    pthread_mutex_lock(&g_backend_pool_mutex);
    
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid && 
            !g_backend_pool[i].in_use &&
            (now - g_backend_pool[i].last_used) > BACKEND_IDLE_TIMEOUT) {
            
            LOG("Cleaning idle backend connection: %s:%d fd=%d requests=%d",
                g_backend_pool[i].backend.ip,
                g_backend_pool[i].backend.port,
                g_backend_pool[i].fd,
                g_backend_pool[i].request_count);
            
            close(g_backend_pool[i].fd);
            g_backend_pool[i].fd = -1;
            g_backend_pool[i].is_valid = 0;
            g_backend_pool[i].request_count = 0;
            cleaned++;
        }
    }
    
    pthread_mutex_unlock(&g_backend_pool_mutex);
    
    if (cleaned > 0) {
        LOG("Cleaned %d idle backend connections", cleaned);
    }
}

int get_backend_conn(backend_t* backend) {
    int new_fd = -1;
    pthread_mutex_lock(&g_backend_pool_mutex);
    
    // 查找可复用的空闲连接
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid && 
            !g_backend_pool[i].in_use &&
            strcmp(g_backend_pool[i].backend.ip, backend->ip) == 0 &&
            g_backend_pool[i].backend.port == backend->port) {
            
            // 检查连接是否仍然有效
            int error = 0;
            socklen_t len = sizeof(error);
            if (getsockopt(g_backend_pool[i].fd, SOL_SOCKET, SO_ERROR, &error, &len) == 0 && error == 0) {
                // 连接有效，复用
                g_backend_pool[i].in_use = 1;
                g_backend_pool[i].last_used = time(NULL);
                g_backend_pool[i].request_count++;
                
                int fd = g_backend_pool[i].fd;
                
                LOG("Reusing backend connection: %s:%d fd=%d slot=%d requests=%d",
                    backend->ip, backend->port, fd, i, g_backend_pool[i].request_count);
                
                pthread_mutex_unlock(&g_backend_pool_mutex);
                return fd;
            } else {
                // 连接已失效
                LOG("Backend connection invalid: fd=%d slot=%d", g_backend_pool[i].fd, i);
                close(g_backend_pool[i].fd);
                g_backend_pool[i].fd = -1;
                g_backend_pool[i].is_valid = 0;
            }
        }
    }
    
    // 创建新连接
    pthread_mutex_unlock(&g_backend_pool_mutex);

    new_fd = connect_backend(backend);
    if (new_fd < 0) {
        return -1;
    }

    pthread_mutex_lock(&g_backend_pool_mutex);

    // double-check: another thread may have inserted reusable connection while we connected
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid &&
            !g_backend_pool[i].in_use &&
            strcmp(g_backend_pool[i].backend.ip, backend->ip) == 0 &&
            g_backend_pool[i].backend.port == backend->port) {
            g_backend_pool[i].in_use = 1;
            g_backend_pool[i].last_used = time(NULL);
            g_backend_pool[i].request_count++;
            int fd = g_backend_pool[i].fd;
            close(new_fd);
            pthread_mutex_unlock(&g_backend_pool_mutex);
            return fd;
        }
    }
    
    // 查找空位存储
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (!g_backend_pool[i].is_valid) {
            g_backend_pool[i].backend = *backend;
            g_backend_pool[i].fd = new_fd;
            g_backend_pool[i].last_used = time(NULL);
            g_backend_pool[i].in_use = 1;
            g_backend_pool[i].is_valid = 1;
            g_backend_pool[i].request_count = 1;
            
            LOG("New backend connection: %s:%d fd=%d slot=%d",
                backend->ip, backend->port, new_fd, i);
            
            pthread_mutex_unlock(&g_backend_pool_mutex);
            return new_fd;
        }
    }
    
    // 池满，直接返回连接（不加入池管理）
    LOG("Backend pool full, returning unmanaged connection fd=%d", new_fd);
    pthread_mutex_unlock(&g_backend_pool_mutex);
    return new_fd;
}

void release_backend_conn(backend_t* backend, int fd, int keep_alive) {
    pthread_mutex_lock(&g_backend_pool_mutex);
    
    // 查找连接在池中的位置
    int found = 0;
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].fd == fd && g_backend_pool[i].is_valid) {
            if (keep_alive) {
                // 归还到池
                g_backend_pool[i].in_use = 0;
                g_backend_pool[i].last_used = time(NULL);
                LOG("Released backend connection to pool: fd=%d slot=%d requests=%d",
                    fd, i, g_backend_pool[i].request_count);
            } else {
                // 关闭连接
                LOG("Closing backend connection: fd=%d slot=%d requests=%d",
                    fd, i, g_backend_pool[i].request_count);
                close(fd);
                g_backend_pool[i].fd = -1;
                g_backend_pool[i].is_valid = 0;
                g_backend_pool[i].request_count = 0;
            }
            found = 1;
            break;
        }
    }
    
    if (!found) {
        // 不在池中的连接直接关闭
        LOG("Closing unmanaged backend connection: fd=%d", fd);
        close(fd);
    }
    
    pthread_mutex_unlock(&g_backend_pool_mutex);
}

// ============ 新增辅助函数 ============
int read_line_from_socket(int fd, char* buf, int max_len) {
    int i = 0;
    char c;
    
    while (i < max_len - 1) {
        int n = recv(fd, &c, 1, 0);
        if (n <= 0) return -1;
        
        buf[i++] = c;
        
        if (i >= 2 && buf[i-2] == '\r' && buf[i-1] == '\n') {
            buf[i] = '\0';
            return i;
        }
    }
    return -1;
}

int read_chunked_body(int backend_fd, int client_fd) {
    char line[4096];
    int chunk_size;
    int total_data = 0;
    
    while (1) {
        // 读取 chunk 大小
        if (read_line_from_socket(backend_fd, line, sizeof(line)) < 0) {
            LOG("Failed to read chunk size");
            return -1;
        }
        
        char* endptr;
        chunk_size = strtol(line, &endptr, 16);
        
        if (endptr == line) {
            LOG("Invalid chunk size: %s", line);
            return -1;
        }
        
        // 转发 chunk 大小行
        if (send_all(client_fd, line, strlen(line)) < 0) {
            return -1;
        }
        
        // 最后一个 chunk
        if (chunk_size == 0) {
            // 读取并转发 trailer
            char trailer[4096];
            while (1) {
                int len = read_line_from_socket(backend_fd, trailer, sizeof(trailer));
                if (len < 0) return -1;
                
                if (send_all(client_fd, trailer, len) < 0) return -1;
                
                if (len == 2 && trailer[0] == '\r' && trailer[1] == '\n') {
                    break;
                }
            }
            break;
        }
        
        // 读取 chunk 数据 + CRLF
        int chunk_total = chunk_size + 2;
        int read_size = 0;
        
        while (read_size < chunk_total) {
            char buf[4096];
            int to_read = chunk_total - read_size;
            if (to_read > sizeof(buf)) to_read = sizeof(buf);
            
            int n = recv(backend_fd, buf, to_read, 0);
            if (n <= 0) {
                LOG("Failed to read chunk data");
                return -1;
            }
            
            if (send_all(client_fd, buf, n) < 0) {
                return -1;
            }
            
            read_size += n;
        }
        
        total_data += chunk_size;
    }
    
    LOG("Chunked body forwarded: %d bytes of data", total_data);
    return 0;
}

// ============ 修改现有函数 ============
void signal_handler(int sig) {
    running = 0;
}

void rps_log_record(const char* fmt, ...) {
    time_t now = time(NULL);
    struct tm tm_info;
    char time_buf[32];
    va_list args;

    localtime_r(&now, &tm_info);
    strftime(time_buf, sizeof(time_buf), "%H:%M:%S", &tm_info);

    fprintf(stdout, "[%s] ", time_buf);
    va_start(args, fmt);
    vfprintf(stdout, fmt, args);
    va_end(args);
    fputc('\n', stdout);
    fflush(stdout);
}

int parse_config_file(const char* config_path, rps_server_config_t* cfg) {
    FILE* fp = fopen(config_path, "r");
    if (!fp) {
        LOG("Failed to open config file: %s", config_path);
        return -1;
    }

    memset(cfg, 0, sizeof(*cfg));
    strcpy(cfg->listen_ip, "0.0.0.0");
    cfg->listen_port = 8001;
    cfg->worker_count = 20;
    g_route_table_size = 0;

    char line[1024];
    while (fgets(line, sizeof(line), fp)) {
        char* p = line;
        while (*p == ' ' || *p == '\t') p++;
        if (*p == '\0' || *p == '\n' || *p == '#') continue;

        char key[128];
        if (sscanf(p, "%127[^=]", key) != 1) continue;
        char* eq = strchr(p, '=');
        if (!eq) continue;
        char* value = eq + 1;

        char* key_end = key + strlen(key) - 1;
        while (key_end >= key && (*key_end == ' ' || *key_end == '\t')) {
            *key_end-- = '\0';
        }
        while (*value == ' ' || *value == '\t') value++;
        char* value_end = value + strlen(value) - 1;
        while (value_end >= value && (*value_end == '\n' || *value_end == '\r' || *value_end == ' ' || *value_end == '\t')) {
            *value_end-- = '\0';
        }

        if (strcmp(key, "listen_ip") == 0) {
            strncpy(cfg->listen_ip, value, sizeof(cfg->listen_ip) - 1);
        } else if (strcmp(key, "listen_port") == 0) {
            cfg->listen_port = atoi(value);
        } else if (strcmp(key, "worker_count") == 0) {
            cfg->worker_count = atoi(value);
        } else if (strncmp(key, "route", 5) == 0) {
            if (g_route_table_size >= 100) continue;
            char prefix[256], ip[64];
            int port;
            if (sscanf(value, "%255s %63s %d", prefix, ip, &port) == 3) {
                strncpy(g_route_table[g_route_table_size].prefix, prefix, sizeof(g_route_table[g_route_table_size].prefix) - 1);
                strncpy(g_route_table[g_route_table_size].backend.ip, ip, sizeof(g_route_table[g_route_table_size].backend.ip) - 1);
                g_route_table[g_route_table_size].backend.port = port;
                g_route_table_size++;
            }
        }
    }

    fclose(fp);

    if (cfg->listen_port <= 0 || cfg->listen_port > 65535) {
        LOG("Invalid listen_port in config");
        return -1;
    }
    if (cfg->worker_count <= 0 || cfg->worker_count > 128) {
        cfg->worker_count = 20;
    }
    if (g_route_table_size == 0) {
        LOG("No routes found in config");
        return -1;
    }
    return 0;
}

int create_pid_file() {
    int fd = open("/tmp/rps.pid", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return -1;
    char buf[64];
    int len = snprintf(buf, sizeof(buf), "%d\n", (int)getpid());
    if (write(fd, buf, len) != len) {
        close(fd);
        return -1;
    }
    close(fd);
    return 0;
}

int read_pid_file(pid_t* pid_out) {
    FILE* fp = fopen("/tmp/rps.pid", "r");
    if (!fp) return -1;
    int pid = 0;
    if (fscanf(fp, "%d", &pid) != 1 || pid <= 0) {
        fclose(fp);
        return -1;
    }
    fclose(fp);
    *pid_out = (pid_t)pid;
    return 0;
}

void remove_pid_file() {
    unlink("/tmp/rps.pid");
}

int rps_server_init(const char* config_path) {
    struct sockaddr_in server_addr;

    if (parse_config_file(config_path, &g_server_config) < 0) {
        return -1;
    }

    g_listen_fd = socket(AF_INET, SOCK_STREAM, 0);
    if (g_listen_fd < 0) {
        LOG("socket failed: errno=%d", errno);
        return -1;
    }

    memset(&server_addr, 0, sizeof(server_addr));
    server_addr.sin_family = AF_INET;
    server_addr.sin_port = htons(g_server_config.listen_port);
    if (inet_pton(AF_INET, g_server_config.listen_ip, &server_addr.sin_addr) <= 0) {
        LOG("invalid listen_ip: %s", g_server_config.listen_ip);
        close(g_listen_fd);
        g_listen_fd = -1;
        return -1;
    }

    int opt = 1;
    setsockopt(g_listen_fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    if (bind(g_listen_fd, (struct sockaddr*)&server_addr, sizeof(server_addr)) < 0) {
        LOG("bind failed: errno=%d", errno);
        close(g_listen_fd);
        g_listen_fd = -1;
        return -1;
    }

    if (listen(g_listen_fd, 1024) < 0) {
        LOG("listen failed: errno=%d", errno);
        close(g_listen_fd);
        g_listen_fd = -1;
        return -1;
    }

    init_backend_pool();

    g_thread_pool = thread_pool_create(g_server_config.worker_count);
    g_task_queue = queue_create();
    if (!g_thread_pool || !g_task_queue) {
        LOG("failed to create worker pool or queue");
        return -1;
    }

    for (int i = 0; i < g_server_config.worker_count; i++) {
        thread_pool_add_worker(g_thread_pool, worker_loop, (void*)g_task_queue);
    }

    LOG("RPS listening on %s:%d", g_server_config.listen_ip, g_server_config.listen_port);
    return 0;
}

void rps_server_shutdown() {
    running = 0;

    if (g_listen_fd >= 0) {
        close(g_listen_fd);
        g_listen_fd = -1;
    }

    if (g_task_queue && g_server_config.worker_count > 0) {
        for (int i = 0; i < g_server_config.worker_count; i++) {
            queue_push(g_task_queue, -1);
        }
    }

    if (g_thread_pool) {
        thread_pool_destroy(g_thread_pool);
        g_thread_pool = NULL;
    }
    if (g_task_queue) {
        queue_destroy(g_task_queue);
        g_task_queue = NULL;
    }

    pthread_mutex_lock(&g_backend_pool_mutex);
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid) {
            close(g_backend_pool[i].fd);
            g_backend_pool[i].fd = -1;
            g_backend_pool[i].is_valid = 0;
        }
    }
    pthread_mutex_unlock(&g_backend_pool_mutex);

    remove_pid_file();
    LOG("RPS shutdown complete");
}

int main(int argc, char** argv) {
    if (argc >= 2 && strcmp(argv[1], "stop") == 0) {
        pid_t pid;
        if (read_pid_file(&pid) < 0) {
            LOG("No running rps process found");
            return 1;
        }
        if (kill(pid, SIGINT) < 0) {
            LOG("Failed to stop pid=%d errno=%d", (int)pid, errno);
            return 1;
        }
        LOG("Stop signal sent to pid=%d", (int)pid);
        return 0;
    }

    if (argc != 4 || strcmp(argv[1], "start") != 0 || strcmp(argv[2], "-c") != 0) {
        LOG("Usage: ./rps start -c <config-path>");
        LOG("   or: ./rps stop");
        return 1;
    }

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = signal_handler;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);

    running = 1;
    if (rps_server_init(argv[3]) < 0) {
        return 1;
    }

    if (create_pid_file() < 0) {
        LOG("Failed to create pid file");
        rps_server_shutdown();
        return 1;
    }

    while (running) {
        int client_fd;
        struct sockaddr_in client_addr;
        socklen_t client_len = sizeof(client_addr);

        client_fd = accept(g_listen_fd, (struct sockaddr*)&client_addr, &client_len);
        if (client_fd >= 0) {
            LOG("Accepted client fd=%d from %s:%d", client_fd, inet_ntoa(client_addr.sin_addr), ntohs(client_addr.sin_port));
            queue_push(g_task_queue, client_fd);
        } else {
            if (errno == EINTR && !running) break;
            if (errno == EINTR) continue;
            LOG("accept failed errno=%d", errno);
        }
    }

    rps_server_shutdown();
    return 0;
}
    int listen_fd;
    struct sockaddr_in server_addr;

    // 使用 sigaction 替代 signal
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = signal_handler;
    sa.sa_flags = 0;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);

    listen_fd = socket(AF_INET, SOCK_STREAM, 0);

    if (listen_fd < 0) {
        perror("socket");
        exit(1);
    }

    memset(&server_addr, 0, sizeof(server_addr));
    server_addr.sin_family = AF_INET;
    server_addr.sin_addr.s_addr = INADDR_ANY;   
    server_addr.sin_port = htons(8001);

    int opt = 1;
    setsockopt(listen_fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    if (bind(listen_fd,
            (struct sockaddr*)&server_addr,
            sizeof(server_addr)) < 0) {
        perror("bind");
        exit(1);
    }

    if (listen(listen_fd, 1024) < 0) {
        perror("listen");
        exit(1);
    }

    printf("Proxy listening on port 8001...\n");

    strcpy(g_route_table[0].prefix, "/");
    strcpy(g_route_table[0].backend.ip, "127.0.0.1");
    g_route_table[0].backend.port = 8000;
    g_route_table_size = 1;

    // 初始化后端连接池
    init_backend_pool();

    // 线程池 + 任务队列
    thread_pool_t* pool = thread_pool_create(20);
    queue_t* task_queue = queue_create();

    // 启动20个worker线程
    for (int i = 0; i < 20; i++) {
        thread_pool_add_worker(pool, worker_loop, (void*)task_queue);
    }

    // 主循环
    while (running) {
        int client_fd;
        struct sockaddr_in client_addr;
        socklen_t client_len = sizeof(client_addr);

        client_fd = accept(listen_fd,
                          (struct sockaddr*)&client_addr,
                          &client_len);

        if (client_fd >= 0) {
            LOG("Accepted client fd=%d from %s:%d",
                client_fd,
                inet_ntoa(client_addr.sin_addr),
                ntohs(client_addr.sin_port));

            queue_push(task_queue, client_fd);
        }
        else {
            if (errno == EINTR) {
                if (!running) {
                    break;
                }
                continue;
            }
            perror("accept");
            continue;
        }
    }
    
    close(listen_fd);
    
    for (int i = 0; i < 20; i++) {
        queue_push(task_queue, -1);
    }
    
    thread_pool_destroy(pool);
    queue_destroy(task_queue);
    
    // 清理后端连接池
    pthread_mutex_lock(&g_backend_pool_mutex);
    for (int i = 0; i < BACKEND_POOL_SIZE; i++) {
        if (g_backend_pool[i].is_valid) {
            close(g_backend_pool[i].fd);
            g_backend_pool[i].fd = -1;
            g_backend_pool[i].is_valid = 0;
        }
    }
    pthread_mutex_unlock(&g_backend_pool_mutex);
    
    return 0;
}

void* worker_loop(void* arg) {
    queue_t* task_queue = (queue_t*)arg;

    while (1) {
        int client_fd = queue_pop(task_queue);

        if (client_fd == -1) {
            break;
        }

        if (client_fd > 0) {
            LOG("Worker handling fd=%d", client_fd);
            handle_client(client_fd);
        }
    }

    return NULL;
}

void handle_client(int client_fd) {
    // 使用 keep-alive 超时
    set_socket_timeout(client_fd, KEEP_ALIVE_TIMEOUT, 5);
    
    int request_count = 0;

    while (1) {
        char* header_buffer = NULL;
        char* extra_data = NULL;
        int extra_len = 0;
        int header_len = 0;

        header_buffer = recv_http_header(client_fd, &extra_data, &extra_len, &header_len);

        if (header_buffer == NULL) {
            if (request_count > 0) {
                LOG("Keep-alive connection ended after %d requests fd=%d", request_count, client_fd);
            }
            break;
        }

        request_count++;
        LOG("Processing request #%d on fd=%d", request_count, client_fd);

        protocol_t proto = detect_protocol(header_buffer, header_len);

        if (proto == PROTO_WEBSOCKET) {
            handle_websocket(client_fd, header_buffer);
            free(header_buffer);
            break;
        } 
        else if (proto == PROTO_HTTP) {
            int keep_alive = handle_http(
                client_fd,
                header_buffer,
                extra_data,
                extra_len,
                header_len
            );

            free(header_buffer);

            if (!keep_alive) {
                LOG("Client requested connection close fd=%d", client_fd);
                break;
            }
            
            // 检查最大请求数
            if (request_count >= MAX_KEEP_ALIVE_REQUESTS) {
                LOG("Max keep-alive requests reached fd=%d", client_fd);
                break;
            }
            
            // 重置超时
            set_socket_timeout(client_fd, KEEP_ALIVE_TIMEOUT, 5);
        } 
        else {
            send_400(client_fd);
            free(header_buffer);
            break;
        }
    }

    close(client_fd);
    LOG("Closed client fd=%d after %d requests", client_fd, request_count);
}

// 修改 handle_http 使用连接池
int handle_http(int client_fd, char* header_buffer, char* extra_data, int extra_len, int header_len) {
    LOG("HTTP request processing start");
    http_request_t* request = NULL;
    int content_length = 0;
    int backend_fd;
    backend_t backend;
    
    // 解析请求
    request = parse_http_request(header_buffer, header_len);

    if (request == NULL) {
        if (extra_data) free(extra_data);
        send_400(client_fd);
        return 0;
    }
    
    int keep_alive = is_keep_alive(request);
    
    // 获取 Content-Length
    content_length = get_header_int(request, "Content-Length", 0);

    // 接收 body
    if (content_length > 0) {
        request->body = recv_http_body(
            client_fd,
            content_length,
            extra_data,
            extra_len
        );

        if (request->body == NULL) {
            if (extra_data) free(extra_data);
            send_400(client_fd);
            free_request(request);
            return 0;
        }
    }

    if (extra_data) free(extra_data);

    // 路由匹配
    backend = route_match(request->path);

    // 使用连接池获取后端连接
    backend_fd = get_backend_conn(&backend);

    if (backend_fd < 0) {
        LOG("Failed to get backend connection for %s:%d", backend.ip, backend.port);
        send_502(client_fd);
        free_request(request);
        return 0;
    }

    set_socket_timeout(backend_fd, 10, 5);

    // 修改头
    modify_headers(request, client_fd, &backend);

    // 转发请求
    char* req_data = serialize_http_request(request);
    int req_len = strlen(req_data);

    if (send_all(backend_fd, req_data, req_len) < 0) {
        LOG("Failed to send request to backend fd=%d", backend_fd);
        free(req_data);
        send_502(client_fd);
        release_backend_conn(&backend, backend_fd, 0);
        free_request(request);
        return 0;
    }

    if (request->body != NULL) {
        if (send_all(backend_fd, request->body, content_length) < 0) {
            LOG("Failed to send request body to backend fd=%d", backend_fd);
            free(req_data);
            send_502(client_fd);
            release_backend_conn(&backend, backend_fd, 0);
            free_request(request);
            return 0;
        }
    }

    free(req_data);

    // 转发响应并获取后端 keep-alive 状态
    int backend_keep_alive = forward_response(client_fd, backend_fd);

    // 归还或关闭后端连接
    release_backend_conn(&backend, backend_fd, backend_keep_alive > 0);
    
    free_request(request);
    LOG("HTTP request processing end (backend_keep_alive=%d)", backend_keep_alive);
    if (backend_keep_alive < 0) {
        return 0;
    }
    return keep_alive;
}

// 修改 modify_headers 不强制 Connection: close
void modify_headers(http_request_t *req, int client_fd, backend_t *backend) {
    char client_ip[64];
    get_client_ip(client_fd, client_ip);

    // 处理 X-Forwarded-For
    const char* old_xff = get_header(req, "X-Forwarded-For");
    char xff[256];
    if (old_xff) {
        snprintf(xff, sizeof(xff), "%s, %s", old_xff, client_ip);
    } else {
        snprintf(xff, sizeof(xff), "%s", client_ip);
    }
    remove_header(req, "X-Forwarded-For");
    add_header(req, "X-Forwarded-For", xff);

    // Host
    char host[128];
    snprintf(host, sizeof(host), "%s:%d", backend->ip, backend->port);
    remove_header(req, "Host");
    add_header(req, "Host", host);

    // 协议标识
    remove_header(req, "X-Forwarded-Proto");
    add_header(req, "X-Forwarded-Proto", "http");

    // 连接头处理 - 不强制关闭
    int client_keep_alive = is_keep_alive(req);
    remove_header(req, "Connection");
    remove_header(req, "Proxy-Connection");
    
    if (strcmp(req->version, "HTTP/1.0") == 0) {
        if (client_keep_alive) {
            add_header(req, "Connection", "Keep-Alive");
        }
        // HTTP/1.0 默认关闭，不添加 Connection 头
    } else if (strcmp(req->version, "HTTP/1.1") == 0) {
        if (!client_keep_alive) {
            add_header(req, "Connection", "close");
        }
        // HTTP/1.1 默认 keep-alive，不添加 Connection 头
    }
    
    // 移除其他 hop-by-hop 头
    remove_header(req, "Keep-Alive");
    remove_header(req, "TE");
    remove_header(req, "Trailer");
    remove_header(req, "Transfer-Encoding");
    remove_header(req, "Upgrade");
}

// 修改 forward_response 支持 chunked 和 keep-alive
int forward_response(int client_fd, int backend_fd) {
    char* header_buffer = NULL;
    char* extra_data = NULL;
    int extra_len = 0;
    int header_len = 0;

    // 1. 读取响应头
    header_buffer = recv_http_header(
        backend_fd,
        &extra_data,
        &extra_len,
        &header_len
    );

    if (!header_buffer) {
        LOG("Failed to read response header from backend fd=%d", backend_fd);
        return -1;
    }

    // 2. 解析响应
    http_response_t* resp = parse_http_response(header_buffer, header_len);
    if (!resp) {
        LOG("Failed to parse response header");
        free(header_buffer);
        if (extra_data) free(extra_data);
        return -1;
    }

    // 3. 确定传输模式
    const char* transfer_encoding = get_header((http_request_t*)resp, "Transfer-Encoding");
    int is_chunked = (transfer_encoding && strcasestr(transfer_encoding, "chunked") != NULL);
    
    const char* content_length_str = get_header((http_request_t*)resp, "Content-Length");
    int content_length = content_length_str ? atoi(content_length_str) : 0;
    
    const char* connection_header = get_header((http_request_t*)resp, "Connection");
    int connection_close = (connection_header && strcasecmp(connection_header, "close") == 0);

    // 判断后端是否支持 keep-alive
    int backend_keep_alive = 1;
    if (connection_close) {
        backend_keep_alive = 0;
    } else if (strcmp(resp->version, "HTTP/1.0") == 0) {
        const char* ka = get_header((http_request_t*)resp, "Keep-Alive");
        if (!ka) {
            backend_keep_alive = 0;
        }
    }

    LOG("Response: status=%d chunked=%d cl=%d close=%d keep_alive=%d",
        resp->status_code, is_chunked, content_length, connection_close, backend_keep_alive);

    // 4. 转发 header
    if (send_all(client_fd, header_buffer, header_len) < 0) {
        LOG("Failed to forward response header to client fd=%d", client_fd);
        free(header_buffer);
        if (extra_data) free(extra_data);
        free(resp);
        return -1;
    }

    // 5. 转发响应体
    int ret = 0;
    
    if (is_chunked) {
        // Chunked 传输
        LOG("Forwarding chunked response");
        
        if (extra_len > 0) {
            if (send_all(client_fd, extra_data, extra_len) < 0) {
                free(header_buffer);
                free(extra_data);
                free(resp);
                return -1;
            }
        }
        
        ret = read_chunked_body(backend_fd, client_fd);
        
    } else if (content_length > 0) {
        // Content-Length 方式
        LOG("Forwarding Content-Length: %d bytes", content_length);
        
        int total = 0;
        
        if (extra_len > 0) {
            int copy_len = extra_len > content_length ? content_length : extra_len;
            if (send_all(client_fd, extra_data, copy_len) < 0) {
                free(header_buffer);
                free(extra_data);
                free(resp);
                return -1;
            }
            total += copy_len;
        }

        char buf[4096];
        while (total < content_length) {
            int remain = content_length - total;
            int recv_size = remain > sizeof(buf) ? sizeof(buf) : remain;
            int n = recv(backend_fd, buf, recv_size, 0);
            if (n <= 0) {
                LOG("Failed to read body, total=%d/%d", total, content_length);
                break;
            }
            if (send_all(client_fd, buf, n) < 0) {
                break;
            }
            total += n;
        }
        
        LOG("Forwarded %d/%d bytes via Content-Length", total, content_length);
        
    } else if (connection_close) {
        // 读到连接关闭
        LOG("Reading until connection close");
        
        if (extra_len > 0) {
            if (send_all(client_fd, extra_data, extra_len) < 0) {
                free(header_buffer);
                free(extra_data);
                free(resp);
                return -1;
            }
        }

        char buf[4096];
        int n;
        while ((n = recv(backend_fd, buf, sizeof(buf), 0)) > 0) {
            if (send_all(client_fd, buf, n) < 0) break;
        }
        
    } else {
        // 无响应体（204 No Content 等）
        if (extra_len > 0) {
            send_all(client_fd, extra_data, extra_len);
        }
    }

    free(header_buffer);
    if (extra_data) free(extra_data);
    free(resp);
    if (ret < 0) {
        return -1;
    }
    return backend_keep_alive;
}

// 其余函数保持不变...
void set_socket_timeout(int fd, int recv_sec, int send_sec) {
    struct timeval tv;
    tv.tv_sec = recv_sec;
    tv.tv_usec = 0;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    tv.tv_sec = send_sec;
    tv.tv_usec = 0;
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
}

char* recv_http_header(int fd, char** extra_data, int* extra_len, int* header_len_out) {
    int buf_size = 4096;
    int total = 0;

    char* buffer = malloc(buf_size);
    if (!buffer) return NULL;

    while (1) {
        if (total + 1024 > buf_size) {
            buf_size *= 2;
            char* new_buf = realloc(buffer, buf_size);
            if (!new_buf) {
                free(buffer);
                return NULL;
            }
            buffer = new_buf;
        }

        int n = recv(fd, buffer + total, buf_size - total, 0);
        LOG("recv fd=%d bytes=%d", fd, n);

        if (n < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                LOG("recv timeout fd=%d", fd);
            } else {
                LOG("recv error fd=%d errno=%d", fd, errno);
            }
            free(buffer);
            return NULL;
        }

        if (n == 0) {
            LOG("client closed fd=%d", fd);
            free(buffer);
            return NULL;
        }

        total += n;

        for (int i = 0; i <= total - 4; i++) {
            if (memcmp(buffer + i, "\r\n\r\n", 4) == 0) {
                int header_len = i + 4;
                *header_len_out = header_len;
                *extra_len = total - header_len;

                if (*extra_len > 0) {
                    *extra_data = malloc(*extra_len);
                    memcpy(*extra_data, buffer + header_len, *extra_len);
                } else {
                    *extra_data = NULL;
                }
                return buffer;
            }
        }
    }
}

int is_keep_alive(http_request_t* req) {
    const char* conn = get_header(req, "Connection");
    if (conn && strcasestr(conn, "keep-alive")) {
        return 1;
    }
    if (conn && strcasecmp(conn, "close") == 0) {
        return 0;
    }
    if (strcmp(req->version, "HTTP/1.1") == 0) {
        return 1;
    }
    return 0;
}

protocol_t detect_protocol(char* buffer, int len) {
    if (!contains_double_crlf(buffer, len)) {
        return PROTO_UNKNOWN;
    }

    int line_end = find_crlf(buffer, 0, len);
    if (line_end < 0) {
        return PROTO_UNKNOWN;
    }

    char line[1024];
    int line_len = line_end;
    if (line_len >= sizeof(line)) {
        return PROTO_UNKNOWN;
    }

    memcpy(line, buffer, line_len);
    line[line_len] = '\0';

    char method[16];
    char path[256];
    char version[16];

    if (sscanf(line, "%15s %255s %15s", method, path, version) != 3) {
        return PROTO_UNKNOWN;
    }

    if (strncmp(version, "HTTP/", 5) != 0) {
        return PROTO_UNKNOWN;
    }

    char temp[len + 1];
    memcpy(temp, buffer, len);
    temp[len] = '\0';

    if (strcasestr(temp, "Upgrade: websocket") &&
        strcasestr(temp, "Connection: Upgrade")) {
        LOG("Protocol detected: WebSocket");
        return PROTO_WEBSOCKET;
    }

    LOG("Protocol detected: HTTP");
    return PROTO_HTTP;
}

http_request_t* parse_http_request(char* buffer, int header_len) {
    if (!buffer) return NULL;

    http_request_t* req = malloc(sizeof(http_request_t));
    if (!req) return NULL;
    memset(req, 0, sizeof(http_request_t));

    int pos = 0;
    int line_end = find_crlf(buffer, pos, header_len);
    if (line_end < 0) {
        free(req);
        return NULL;
    }

    char line[4096];
    int line_len = line_end - pos;
    memcpy(line, buffer + pos, line_len);
    line[line_len] = '\0';

    if (sscanf(line, "%15s %2047s %15s", req->method, req->path, req->version) != 3) {
        free(req);
        return NULL;
    }

    LOG("%s %s %s", req->method, req->path, req->version);

    pos = line_end + 2;

    while (pos < header_len) {
        line_end = find_crlf(buffer, pos, header_len);
        if (line_end < 0) break;
        if (line_end == pos) break;

        line_len = line_end - pos;
        memcpy(line, buffer + pos, line_len);
        line[line_len] = '\0';

        char* colon = memchr(line, ':', line_len);
        if (colon) {
            *colon = '\0';
            char* key = line;
            char* value = colon + 1;
            while (*value == ' ') value++;
            add_header(req, key, value);
        }
        pos = line_end + 2;
    }

    return req;
}

char* recv_http_body(int fd, int content_length, char* extra_data, int extra_len) {
    if (content_length <= 0) return NULL;

    char* body = malloc(content_length + 1);
    if (!body) return NULL;

    int total = 0;

    if (extra_data && extra_len > 0) {
        int copy_len = (extra_len > content_length) ? content_length : extra_len;
        memcpy(body, extra_data, copy_len);
        total += copy_len;
    }

    while (total < content_length) {
        int n = recv(fd, body + total, content_length - total, 0);
        if (n <= 0) {
            free(body);
            return NULL;
        }
        total += n;
    }

    body[content_length] = '\0';
    return body;
}

backend_t route_match(const char* request_path) {
    int best_len = 0;
    backend_t best_backend;
    memset(&best_backend, 0, sizeof(best_backend));

    for (int i = 0; i < g_route_table_size; i++) {
        const char* prefix = g_route_table[i].prefix;
        int prefix_len = strlen(prefix);

        if (strncmp(request_path, prefix, prefix_len) == 0) {
            if (prefix_len > best_len) {
                best_len = prefix_len;
                best_backend = g_route_table[i].backend;
            }
        }
    }

    LOG("Route matched: %s -> %s:%d", request_path, best_backend.ip, best_backend.port);
    return best_backend;
}

int connect_backend(backend_t* backend) {
    int sockfd = socket(AF_INET, SOCK_STREAM, 0);
    if (sockfd < 0) {
        perror("socket failed");
        return -1;
    }

    struct sockaddr_in backend_addr;
    memset(&backend_addr, 0, sizeof(backend_addr));
    backend_addr.sin_family = AF_INET;
    backend_addr.sin_port = htons(backend->port);

    if (inet_pton(AF_INET, backend->ip, &backend_addr.sin_addr) <= 0) {
        perror("invalid backend ip");
        close(sockfd);
        return -1;
    }

    if (connect(sockfd, (struct sockaddr*)&backend_addr, sizeof(backend_addr)) < 0) {
        perror("connect backend failed");
        close(sockfd);
        return -1;
    }

    LOG("Backend connected %s:%d fd=%d", backend->ip, backend->port, sockfd);
    return sockfd;
}

ssize_t send_all(int sockfd, const void *buf, size_t len) {
    size_t total = 0;
    while (total < len) {
        ssize_t n = send(sockfd, (const char*)buf + total, len - total, MSG_NOSIGNAL);
        if (n <= 0) {
            if (n == -1 && errno == EINTR) continue;
            if (n == -1 && errno == EAGAIN) continue;
            LOG("send failed fd=%d errno=%d", sockfd, errno);
            return -1;
        }
        total += n;
    }
    return (ssize_t)total;
}

http_response_t* parse_http_response(char* buffer, int header_len) {
    if (!buffer) return NULL;

    http_response_t* resp = malloc(sizeof(http_response_t));
    if (!resp) return NULL;
    memset(resp, 0, sizeof(http_response_t));

    int pos = 0;
    int line_end = find_crlf(buffer, pos, header_len);
    if (line_end < 0) {
        free(resp);
        return NULL;
    }

    char line[4096];
    int line_len = line_end - pos;
    memcpy(line, buffer + pos, line_len);
    line[line_len] = '\0';

    sscanf(line, "%15s %d %255[^\r\n]", resp->version, &resp->status_code, resp->status_text);
    
    LOG("%s %d %s", resp->version, resp->status_code, resp->status_text);

    pos = line_end + 2;

    while (pos < header_len) {
        line_end = find_crlf(buffer, pos, header_len);
        if (line_end < 0) break;
        if (line_end == pos) break;

        line_len = line_end - pos;
        memcpy(line, buffer + pos, line_len);
        line[line_len] = '\0';

        char* colon = memchr(line, ':', line_len);
        if (colon) {
            *colon = '\0';
            char* key = line;
            char* value = colon + 1;
            while (*value == ' ') value++;
            add_header((http_request_t*)resp, key, value);
        }
        pos = line_end + 2;
    }

    return resp;
}

queue_t* queue_create() {
    queue_t* q = malloc(sizeof(queue_t));
    if (!q) return NULL;
    q->head = q->tail = NULL;
    pthread_mutex_init(&q->mutex, NULL);
    pthread_cond_init(&q->cond, NULL);
    return q;
}

void queue_destroy(queue_t* q) {
    if (!q) return;
    node_t* node = q->head;
    while (node) {
        node_t* next = node->next;
        free(node);
        node = next;
    }
    pthread_mutex_destroy(&q->mutex);
    pthread_cond_destroy(&q->cond);
    free(q);
}

void queue_push(queue_t* q, int fd) {
    node_t* node = malloc(sizeof(node_t));
    if (!node) return;
    node->fd = fd;
    node->next = NULL;
    
    pthread_mutex_lock(&q->mutex);
    if (!q->head) {
        q->head = q->tail = node;
    } else {
        q->tail->next = node;
        q->tail = node;
    }
    pthread_cond_signal(&q->cond);
    pthread_mutex_unlock(&q->mutex);
}

int queue_pop(queue_t* q) {
    pthread_mutex_lock(&q->mutex);
    while (!q->head && running) {
        pthread_cond_wait(&q->cond, &q->mutex);
    }
    
    if (!q->head) {
        pthread_mutex_unlock(&q->mutex);
        return -1;
    }
    
    node_t* node = q->head;
    int fd = node->fd;
    q->head = q->head->next;
    if (!q->head) {
        q->tail = NULL;
    }
    free(node);
    pthread_mutex_unlock(&q->mutex);
    return fd;
}

thread_pool_t* thread_pool_create(int count) {
    thread_pool_t* pool = malloc(sizeof(thread_pool_t));
    if (!pool) return NULL;
    pool->threads = malloc(sizeof(pthread_t) * count);
    if (!pool->threads) {
        free(pool);
        return NULL;
    }
    pool->count = 0;
    return pool;
}

void thread_pool_destroy(thread_pool_t* pool) {
    if (!pool) return;
    for (int i = 0; i < pool->count; i++) {
        pthread_join(pool->threads[i], NULL);
    }
    free(pool->threads);
    free(pool);
}

void thread_pool_add_worker(thread_pool_t* pool, void* (*worker)(void*), void* arg) {
    if (!pool || pool->count >= 20) return;
    pthread_create(&pool->threads[pool->count], NULL, worker, arg);
    pool->count++;
}

void add_header(http_request_t* req, const char* key, const char* value) {
    if (!req || req->header_count >= MAX_HEADERS) return;
    strncpy(req->headers[req->header_count].key, key, sizeof(req->headers[req->header_count].key) - 1);
    strncpy(req->headers[req->header_count].value, value, sizeof(req->headers[req->header_count].value) - 1);
    req->header_count++;
}

const char* get_header(http_request_t* req, const char* key) {
    if (!req || !key) return NULL;
    for (int i = 0; i < req->header_count; i++) {
        if (strcasecmp(req->headers[i].key, key) == 0) {
            return req->headers[i].value;
        }
    }
    return NULL;
}

int get_header_int(http_request_t* req, const char* key, int default_val) {
    const char* value = get_header(req, key);
    if (!value) return default_val;
    return atoi(value);
}

void remove_header(http_request_t* req, const char* key) {
    if (!req || !key) return;
    for (int i = 0; i < req->header_count; i++) {
        if (strcasecmp(req->headers[i].key, key) == 0) {
            for (int j = i; j < req->header_count - 1; j++) {
                req->headers[j] = req->headers[j + 1];
            }
            req->header_count--;
            i--;
        }
    }
}

void free_request(http_request_t* req) {
    if (!req) return;
    if (req->body) free(req->body);
    free(req);
}

char* serialize_http_request(http_request_t* req) {
    if (!req) return NULL;
    
    int len = strlen(req->method) + strlen(req->path) + strlen(req->version) + 4;
    
    for (int i = 0; i < req->header_count; i++) {
        len += strlen(req->headers[i].key) + strlen(req->headers[i].value) + 4;
    }
    len += 2;
    len += 1;
    
    char* buf = malloc(len);
    if (!buf) return NULL;
    buf[0] = '\0';
    
    snprintf(buf, len, "%s %s %s\r\n", req->method, req->path, req->version);
    
    for (int i = 0; i < req->header_count; i++) {
        strcat(buf, req->headers[i].key);
        strcat(buf, ": ");
        strcat(buf, req->headers[i].value);
        strcat(buf, "\r\n");
    }
    strcat(buf, "\r\n");
    
    return buf;
}

void send_400(int fd) {
    const char* response = "HTTP/1.1 400 Bad Request\r\nContent-Length: 12\r\nConnection: close\r\n\r\nBad Request";
    send(fd, response, strlen(response), 0);
}

void send_502(int fd) {
    const char* response = "HTTP/1.1 502 Bad Gateway\r\nContent-Length: 12\r\nConnection: close\r\n\r\nBad Gateway";
    send(fd, response, strlen(response), 0);
}

void get_client_ip(int fd, char* ip) {
    struct sockaddr_in addr;
    socklen_t len = sizeof(addr);
    getpeername(fd, (struct sockaddr*)&addr, &len);
    inet_ntop(AF_INET, &addr.sin_addr, ip, 64);
}

int contains_double_crlf(char* buffer, int len) {
    for (int i = 0; i <= len - 4; i++) {
        if (memcmp(buffer + i, "\r\n\r\n", 4) == 0) {
            return 1;
        }
    }
    return 0;
}

static int find_crlf(char* buf, int start, int end) {
    for (int i = start; i < end - 1; i++) {
        if (buf[i] == '\r' && buf[i + 1] == '\n') {
            return i;
        }
    }
    return -1;
}

void handle_websocket(int client_fd, char* header_buffer) {
    int header_len = strlen(header_buffer);
    http_request_t* request = parse_http_request(header_buffer, header_len);
    if (!request) {
        send_400(client_fd);
        return;
    }

    backend_t backend = route_match(request->path);
    int backend_fd = connect_backend(&backend);
    if (backend_fd < 0) {
        free_request(request);
        send_502(client_fd);
        return;
    }

    set_socket_timeout(backend_fd, KEEP_ALIVE_TIMEOUT, KEEP_ALIVE_TIMEOUT);
    modify_headers(request, client_fd, &backend);
    add_header(request, "Connection", "Upgrade");
    add_header(request, "Upgrade", "websocket");

    char* req_data = serialize_http_request(request);
    if (!req_data) {
        close(backend_fd);
        free_request(request);
        send_502(client_fd);
        return;
    }

    if (send_all(backend_fd, req_data, strlen(req_data)) < 0) {
        free(req_data);
        close(backend_fd);
        free_request(request);
        send_502(client_fd);
        return;
    }
    free(req_data);
    free_request(request);

    char* resp_header = NULL;
    char* extra_data = NULL;
    int extra_len = 0;
    int resp_header_len = 0;
    resp_header = recv_http_header(backend_fd, &extra_data, &extra_len, &resp_header_len);
    if (!resp_header) {
        close(backend_fd);
        send_502(client_fd);
        return;
    }

    http_response_t* ws_resp = parse_http_response(resp_header, resp_header_len);
    if (!ws_resp || ws_resp->status_code != 101) {
        if (ws_resp) free(ws_resp);
        free(resp_header);
        if (extra_data) free(extra_data);
        close(backend_fd);
        send_502(client_fd);
        return;
    }
    free(ws_resp);

    if (send_all(client_fd, resp_header, resp_header_len) < 0) {
        free(resp_header);
        if (extra_data) free(extra_data);
        close(backend_fd);
        return;
    }
    free(resp_header);

    if (extra_data && extra_len > 0) {
        if (send_all(client_fd, extra_data, extra_len) < 0) {
            free(extra_data);
            close(backend_fd);
            return;
        }
    }
    if (extra_data) free(extra_data);

    tunnel_bidirectional(client_fd, backend_fd);
    close(backend_fd);
}

int tunnel_bidirectional(int fd1, int fd2) {
    char buf[8192];

    while (1) {
        fd_set readfds;
        FD_ZERO(&readfds);
        FD_SET(fd1, &readfds);
        FD_SET(fd2, &readfds);
        int maxfd = fd1 > fd2 ? fd1 : fd2;

        int rc = select(maxfd + 1, &readfds, NULL, NULL, NULL);
        if (rc <= 0) {
            if (rc < 0 && errno == EINTR) {
                continue;
            }
            break;
        }

        if (FD_ISSET(fd1, &readfds)) {
            int n = recv(fd1, buf, sizeof(buf), 0);
            if (n <= 0) break;
            if (send_all(fd2, buf, n) < 0) break;
        }

        if (FD_ISSET(fd2, &readfds)) {
            int n = recv(fd2, buf, sizeof(buf), 0);
            if (n <= 0) break;
            if (send_all(fd1, buf, n) < 0) break;
        }
    }

    return 0;
}
