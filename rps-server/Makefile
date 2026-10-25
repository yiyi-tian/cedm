CC = gcc
CFLAGS = -Wall -Wextra -Wpedantic -O2 -g -std=c11
OBJECTS = main.o reactor.o protocol.o backend_pool.o config.o logger.o

all: rps
rps: $(OBJECTS)
	$(CC) $(CFLAGS) -o $@ $^ $(LDFLAGS)
$(OBJECTS): common.h
main.o reactor.o: reactor.h
reactor.o protocol.o: protocol.h
reactor.o backend_pool.o: backend_pool.h
main.o reactor.o config.o: config.h
main.o reactor.o config.o logger.o: logger.h

test: rps
	python3 tests/test_http_protocol.py
	python3 tests/test_websocket_integration.py
	python3 tests/test_websocket_flow.py
	python3 tests/test_compatibility.py
	python3 tests/test_epoll.py
	python3 tests/test_curl_smoke.py
	@nm -u rps | grep -q 'epoll_wait'
	@if nm -u rps | grep -Eq '[[:space:]](pthread_create|select|pselect|poll|ppoll)(@|$$)'; then \
		echo "error: thread creation or non-epoll multiplexing found"; exit 1; \
	fi

clean:
	rm -f $(OBJECTS) rps thread_pool.o tests/protocol_test.o tests/test_websocket_tunnel
.PHONY: all test clean
