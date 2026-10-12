CC = gcc
CFLAGS = -Wall -Wextra -Werror -O2 -std=c11
LDFLAGS = -pthread
TARGET = rps
SRCS = main.c config.c proxy.c
OBJS = $(SRCS:.c=.o)

all: $(TARGET)

$(TARGET): $(OBJS)
	$(CC) $(CFLAGS) -o $@ $(OBJS) $(LDFLAGS)

%.o: %.c
	$(CC) $(CFLAGS) -c $< -o $@

test: all
	python3 tests/test_integration.py
	@if nm -u $(TARGET) | grep -Eq '[[:space:]](select|pselect|poll|ppoll|epoll_[[:alnum:]_]+)(@|$$)'; then \
		echo "error: I/O multiplexing symbol found"; \
		exit 1; \
	fi

sanitize-test:
	$(MAKE) clean
	$(MAKE) CFLAGS="-Wall -Wextra -Werror -O1 -g -std=c11 -fsanitize=address,undefined -fno-omit-frame-pointer" LDFLAGS="-pthread -fsanitize=address,undefined"
	ASAN_OPTIONS=detect_leaks=1 python3 tests/test_integration.py

clean:
	rm -f $(OBJS) $(TARGET)

.PHONY: all test sanitize-test clean
