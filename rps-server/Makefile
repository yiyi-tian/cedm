CC = gcc
CFLAGS = -Wall -Wextra -Wpedantic -O2 -g -std=c11
LDLIBS = -pthread
CFLAGS += -pthread
OBJECTS = main.o service.o reactor.o protocol.o backend_pool.o config.o logger.o

all: rps
rps: $(OBJECTS)
	$(CC) $(CFLAGS) -o $@ $^ $(LDFLAGS) $(LDLIBS)
$(OBJECTS): common.h
main.o service.o: service.h
service.o reactor.o: reactor.h
service.o reactor.o backend_pool.o: runtime.h fault.h
reactor.o protocol.o: protocol.h
reactor.o backend_pool.o: backend_pool.h
main.o reactor.o config.o: config.h
main.o service.o reactor.o config.o logger.o: logger.h

test: rps
	python3 tests/test_http_protocol.py
	python3 tests/test_websocket_integration.py
	python3 tests/test_websocket_flow.py
	python3 tests/test_compatibility.py
	python3 tests/test_epoll.py
	python3 tests/test_curl_smoke.py
	@nm -u rps | grep -q 'epoll_wait'
	@if nm -u rps | grep -Eq '[[:space:]](select|pselect|poll|ppoll)(@|$$)'; then \
		echo "error: non-epoll multiplexing found"; exit 1; \
	fi

clean:
	rm -f $(OBJECTS) rps rps-test
.PHONY: all test clean

rps-test: $(OBJECTS:.o=.c) $(wildcard *.h)
	$(CC) $(CFLAGS) -DRPS_TESTING -o $@ $(OBJECTS:.o=.c) $(LDFLAGS) $(LDLIBS)

test-multi: rps rps-test
	python3 tests/test_multireactor.py
.PHONY: test-multi
