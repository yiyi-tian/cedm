CC = gcc
CLANG = clang
CFLAGS = -O2 -g -Wall -Wextra -Werror

all: build/collector
build:
	mkdir -p $@
build/vmlinux.h: | build
	bpftool btf dump file /sys/kernel/btf/vmlinux format c > $@.tmp
	mv $@.tmp $@
build/retransmit.bpf.o: bpf/retransmit.bpf.c src/shared.h build/vmlinux.h
	$(CLANG) -g -O2 -target bpf -Ibuild -Isrc -c $< -o $@
build/retransmit.skel.h: build/retransmit.bpf.o
	bpftool gen skeleton $< > $@.tmp
	mv $@.tmp $@
build/collector: src/collector.c src/shared.h build/retransmit.skel.h
	$(CC) $(CFLAGS) -Ibuild -Isrc $< -o $@ $$(pkg-config --cflags --libs libbpf)
test:
	python3 -m unittest discover -s tests -v
clean:
	rm -rf build
.PHONY: all test clean
