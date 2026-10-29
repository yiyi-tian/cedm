CC = gcc
CFLAGS = -Wall -Wextra -Werror -O2 -std=c11
LDFLAGS = -pthread
SRC_DIR = src
INCLUDE_DIR = include
BUILD_DIR = build
CPPFLAGS += -I$(INCLUDE_DIR)
TARGET = $(BUILD_DIR)/rps
SRCS = $(addprefix $(SRC_DIR)/, main.c config.c proxy.c)
OBJS = $(SRCS:$(SRC_DIR)/%.c=$(BUILD_DIR)/%.o)
DEPS = $(OBJS:.o=.d)

all: rps

rps: $(TARGET)

$(TARGET): $(OBJS)
	$(CC) $(CFLAGS) -o $@ $(OBJS) $(LDFLAGS)

$(BUILD_DIR)/%.o: $(SRC_DIR)/%.c | $(BUILD_DIR)
	$(CC) $(CPPFLAGS) $(CFLAGS) -MMD -MP -c $< -o $@

$(BUILD_DIR):
	mkdir -p $@

-include $(DEPS)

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
	rm -rf $(BUILD_DIR)
	# Remove artifacts left by the previous build layout.
	rm -f $(notdir $(SRCS:.c=.o)) rps

.PHONY: all rps test sanitize-test clean
