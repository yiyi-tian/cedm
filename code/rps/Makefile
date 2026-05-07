CC = gcc
CFLAGS = -Wall -O2 -g -pthread -I .

TARGET = gateway

# 所有源文件
SRCS = \
main.c \
core/queue.c \
core/thread_pool.c \
core/worker.c \
http/http_handler.c \
http/http_parser.c \
http/http_utils.c \
net/socket_utils.c \
proxy/router.c \
proxy/backend.c \
proxy/forward.c \
config/route_table.c

# 生成对象文件
OBJS = $(SRCS:.c=.o)

all: $(TARGET)

$(TARGET): $(OBJS)
	$(CC) $(CFLAGS) -o $@ $^

# 编译规则
%.o: %.c
	$(CC) $(CFLAGS) -c $< -o $@

clean:
	rm -f $(OBJS) $(TARGET)

run: $(TARGET)
	./$(TARGET)