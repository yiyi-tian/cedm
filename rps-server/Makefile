CC = gcc
CFLAGS = -Wall -Wextra -Wpedantic -O2 -g -std=c11
LDLIBS = -pthread
CFLAGS += -pthread
SRC_DIR = src
INCLUDE_DIR = include
BUILD_DIR = build
CPPFLAGS += -I$(INCLUDE_DIR)
SOURCES = $(addprefix $(SRC_DIR)/, main.c service.c reactor.c protocol.c backend_pool.c config.c logger.c)
OBJECTS = $(SOURCES:$(SRC_DIR)/%.c=$(BUILD_DIR)/%.o)
DEPS = $(OBJECTS:.o=.d)
TARGET = $(BUILD_DIR)/rps
TEST_TARGET = $(BUILD_DIR)/rps-test

all: rps

rps: $(TARGET)

$(TARGET): $(OBJECTS)
	$(CC) $(CFLAGS) -o $@ $^ $(LDFLAGS) $(LDLIBS)

$(BUILD_DIR)/%.o: $(SRC_DIR)/%.c | $(BUILD_DIR)
	$(CC) $(CPPFLAGS) $(CFLAGS) -MMD -MP -c $< -o $@

$(BUILD_DIR):
	mkdir -p $@

-include $(DEPS)

test: rps
	python3 tests/test_http_protocol.py
	python3 tests/test_websocket_integration.py
	python3 tests/test_websocket_flow.py
	python3 tests/test_compatibility.py
	python3 tests/test_epoll.py
	python3 tests/test_curl_smoke.py
	@nm -u $(TARGET) | grep -q 'epoll_wait'
	@if nm -u $(TARGET) | grep -Eq '[[:space:]](select|pselect|poll|ppoll)(@|$$)'; then \
		echo "error: non-epoll multiplexing found"; exit 1; \
	fi

clean:
	rm -rf $(BUILD_DIR)
	# Remove artifacts left by the previous build layout.
	rm -f $(notdir $(SOURCES:.c=.o)) rps rps-test

rps-test: $(TEST_TARGET)

$(TEST_TARGET): $(SOURCES) $(wildcard $(INCLUDE_DIR)/*.h) | $(BUILD_DIR)
	$(CC) $(CPPFLAGS) $(CFLAGS) -DRPS_TESTING -o $@ $(SOURCES) $(LDFLAGS) $(LDLIBS)

test-multi: rps rps-test
	python3 tests/test_multireactor.py

.PHONY: all rps rps-test test test-multi clean
