#define _POSIX_C_SOURCE 200809L
#include "shared.h"

/* The generated skeleton embeds service_config; keep this after shared.h. */
#include "retransmit.skel.h"
#include <arpa/inet.h>
#include <bpf/bpf.h>
#include <bpf/libbpf.h>
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static volatile sig_atomic_t stopping;

static void stop(int signal_number) {
    (void)signal_number;
    stopping = 1;
}

static int number(const char* text, unsigned long limit, unsigned int* result) {
    char* end;
    errno = 0;
    unsigned long value = strtoul(text, &end, 10);
    if (errno || end == text || *end || !value || value > limit) {
        return -1;
    }
    *result = (unsigned int)value;
    return 0;
}

static unsigned long long clock_ns(clockid_t clock) {
    struct timespec value;
    if (clock_gettime(clock, &value)) {
        perror("clock_gettime");
        exit(1);
    }
    return (unsigned long long)value.tv_sec * 1000000000ULL + value.tv_nsec;
}

static int receive_event(void* context, void* data, size_t size) {
    (void)context;
    if (size != sizeof(struct metric_event)) {
        return -EINVAL;
    }
    const struct metric_event* event = data;
    const struct connection_info* connection = &event->connection;
    char local[INET_ADDRSTRLEN], remote[INET_ADDRSTRLEN];
    inet_ntop(AF_INET, &connection->local_ip, local, sizeof(local));
    inet_ntop(AF_INET, &connection->remote_ip, remote, sizeof(remote));
    printf("{\"type\":\"%s\",\"time_ns\":%llu,\"connection_id\":\"%llu\","
           "\"netns\":%u,\"local_ip\":\"%s\",\"local_port\":%u,"
           "\"remote_ip\":\"%s\",\"remote_port\":%u,\"direction\":%u}\n",
           event->type == EVENT_CLOSE ? "close" : "retransmit", event->time_ns, connection->id,
           connection->netns, local, connection->local_port, remote, connection->remote_port,
           connection->direction);
    return 0;
}

int main(int argc, char** argv) {
    if (argc != 7) {
        fprintf(
            stderr,
            "usage: collector RPS_NETNS SERVICE_NETNS RPS_IP SERVICE_IP RPS_PORT SERVICE_PORT\n");
        return 1;
    }
    struct service_config config = {0};
    unsigned int rps_port, service_port;
    if (number(argv[1], 0xffffffffUL, &config.rps_netns) ||
        number(argv[2], 0xffffffffUL, &config.service_netns) || number(argv[5], 65535, &rps_port) ||
        number(argv[6], 65535, &service_port) || inet_pton(AF_INET, argv[3], &config.rps_ip) != 1 ||
        inet_pton(AF_INET, argv[4], &config.service_ip) != 1 ||
        config.rps_netns == config.service_netns) {
        fprintf(stderr, "invalid service mapping\n");
        return 1;
    }
    config.rps_port = rps_port;
    config.service_port = service_port;
    struct sigaction action = {.sa_handler = stop};
    sigemptyset(&action.sa_mask);
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGTERM, &action, NULL);
    int result = 1;
    struct ring_buffer* ring = NULL;
    int cpus = libbpf_num_possible_cpus();
    if (cpus <= 0) {
        return 1;
    }
    unsigned long long* values = calloc((size_t)cpus, sizeof(*values));
    struct retransmit_bpf* object = retransmit_bpf__open();
    if (!values || !object) {
        goto cleanup;
    }
    object->rodata->service_mapping = config;
    /* Optional internal test limits exercise bounded-resource failures. */
    const char* ring_size = getenv("CEDM_TEST_RING_BYTES");
    const char* capacity = getenv("CEDM_TEST_CONNECTION_CAPACITY");
    unsigned int value;
    if (ring_size) {
        if (number(ring_size, RING_BYTES, &value) || value < 4096 || (value & (value - 1))) {
            goto cleanup;
        }
        bpf_map__set_max_entries(object->maps.events, value);
    }
    if (capacity) {
        if (number(capacity, CONNECTION_CAPACITY, &value)) {
            goto cleanup;
        }
        bpf_map__set_max_entries(object->maps.connections, value);
    }
    if (retransmit_bpf__load(object)) {
        goto cleanup;
    }
    ring = ring_buffer__new(bpf_map__fd(object->maps.events), receive_event, NULL, NULL);
    if (!ring) {
        goto cleanup;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    unsigned long long start = clock_ns(CLOCK_MONOTONIC);
    printf("{\"type\":\"start\",\"time_ns\":%llu,\"wall_ns\":%llu}\n", start,
           clock_ns(CLOCK_REALTIME));
    object->links.connection_state = bpf_program__attach(object->progs.connection_state);
    if (!object->links.connection_state) {
        goto cleanup;
    }
    object->links.retransmit = bpf_program__attach(object->progs.retransmit);
    if (!object->links.retransmit) {
        goto cleanup;
    }
    unsigned long long next_health = start;
    while (!stopping) {
        int polled = ring_buffer__poll(ring, 100);
        if (polled < 0 && polled != -EINTR) {
            goto cleanup;
        }
        unsigned long long now = clock_ns(CLOCK_MONOTONIC);
        if (now < next_health) {
            continue;
        }
        unsigned long long errors[COUNTER_COUNT] = {0};
        for (unsigned int index = 0; index < COUNTER_COUNT; index++) {
            if (bpf_map_lookup_elem(bpf_map__fd(object->maps.counts), &index, values)) {
                goto cleanup;
            }
            for (int cpu = 0; cpu < cpus; cpu++) {
                errors[index] += values[cpu];
            }
        }
        printf("{\"type\":\"health\",\"time_ns\":%llu,\"read_errors\":%llu,"
               "\"ring_drops\":%llu,\"connection_errors\":%llu}\n",
               now, errors[0], errors[1], errors[2]);
        next_health = now + 1000000000ULL;
    }
    /* Freeze producers before draining: clean shutdown must not discard queued events. */
    bpf_link__destroy(object->links.retransmit);
    object->links.retransmit = NULL;
    bpf_link__destroy(object->links.connection_state);
    object->links.connection_state = NULL;
    if (ring_buffer__consume(ring) < 0) {
        goto cleanup;
    }
    unsigned long long final_errors[COUNTER_COUNT] = {0};
    for (unsigned int index = 0; index < COUNTER_COUNT; index++) {
        if (bpf_map_lookup_elem(bpf_map__fd(object->maps.counts), &index, values)) {
            goto cleanup;
        }
        for (int cpu = 0; cpu < cpus; cpu++) {
            final_errors[index] += values[cpu];
        }
    }
    printf("{\"type\":\"health\",\"time_ns\":%llu,\"read_errors\":%llu,"
           "\"ring_drops\":%llu,\"connection_errors\":%llu}\n",
           clock_ns(CLOCK_MONOTONIC), final_errors[0], final_errors[1], final_errors[2]);
    result = 0;
cleanup:
    ring_buffer__free(ring);
    retransmit_bpf__destroy(object);
    free(values);
    return result;
}
