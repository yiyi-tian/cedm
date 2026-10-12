CC = gcc
CFLAGS = -Wall -Wextra -O2 -std=c11
LDFLAGS = -pthread
TARGET = rps
SRCS = main.c thread_pool.c config.c backend_pool.c protocol.c logger.c
OBJS = $(SRCS:.c=.o)
TEST_TARGET = tests/test_websocket_tunnel
TEST_OBJS = tests/protocol_test.o

all: $(TARGET)

$(TARGET): $(OBJS)
	$(CC) $(CFLAGS) -o $@ $(OBJS) $(LDFLAGS)

%.o: %.c
	$(CC) $(CFLAGS) -c $< -o $@

$(TEST_OBJS): protocol.c protocol.h common.h
	$(CC) $(CFLAGS) -ffunction-sections -fdata-sections -c protocol.c -o $@

$(TEST_TARGET): tests/test_websocket_tunnel.c $(TEST_OBJS)
	$(CC) $(CFLAGS) -Wl,--gc-sections -o $@ tests/test_websocket_tunnel.c $(TEST_OBJS) $(LDFLAGS)

test: all $(TEST_TARGET)
	./$(TEST_TARGET)
	python3 tests/test_websocket_integration.py
	python3 tests/test_http_protocol.py
	@if nm -u $(TARGET) | grep -Eq '[[:space:]](select|pselect|poll|ppoll|epoll_[[:alnum:]_]+)(@|$$)'; then \
		echo "error: I/O multiplexing symbol found in $(TARGET)"; \
		exit 1; \
	fi

clean:
	rm -f $(OBJS) $(TARGET) $(TEST_OBJS) $(TEST_TARGET)

.PHONY: all test clean
