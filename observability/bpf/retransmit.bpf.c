#include "shared.h"
#include "vmlinux.h"
#include <bpf/bpf_core_read.h>
#include <bpf/bpf_helpers.h>

char LICENSE[] SEC("license") = "GPL";
const volatile struct service_config service_mapping = {};

struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, CONNECTION_CAPACITY);
    __type(key, __u64);
    __type(value, struct connection_info);
} connections SEC(".maps");
struct {
    __uint(type, BPF_MAP_TYPE_RINGBUF);
    __uint(max_entries, RING_BYTES);
} events SEC(".maps");
struct {
    __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
    __uint(max_entries, COUNTER_COUNT);
    __type(key, __u32);
    __type(value, __u64);
} counts SEC(".maps");
static __u64 next_id;

static __always_inline void error_count(__u32 index) {
    __u64* count = bpf_map_lookup_elem(&counts, &index);
    if (count) {
        __sync_fetch_and_add(count, 1);
    }
}

static __always_inline void publish(struct connection_info* connection, __u64 now, __u32 type) {
    struct metric_event* event = bpf_ringbuf_reserve(&events, sizeof(*event), 0);
    if (!event) {
        error_count(RING_DROPS);
        return;
    }
    event->connection = *connection;
    event->time_ns = now;
    event->type = type;
    event->reserved = 0;
    bpf_ringbuf_submit(event, 0);
}

SEC("tracepoint/sock/inet_sock_set_state")
int connection_state(struct trace_event_raw_inet_sock_set_state* event) {
    if (event->protocol != 6 ||
        (event->newstate != TCP_CLOSE && event->newstate != TCP_TIME_WAIT)) {
        return 0;
    }
    __u64 key = (__u64)event->skaddr;
    struct connection_info* connection = bpf_map_lookup_elem(&connections, &key);
    if (connection) {
        publish(connection, bpf_ktime_get_ns(), EVENT_CLOSE);
        bpf_map_delete_elem(&connections, &key);
    }
    return 0;
}

SEC("tracepoint/tcp/tcp_retransmit_skb")
int retransmit(struct trace_event_raw_tcp_event_sk_skb* event) {
    __u64 now = bpf_ktime_get_ns();
    if (event->family != 2) {
        return 0;
    }
    int state = event->state;
    if (state != TCP_ESTABLISHED && state != TCP_FIN_WAIT1 && state != TCP_FIN_WAIT2 &&
        state != TCP_CLOSE_WAIT && state != TCP_LAST_ACK && state != TCP_CLOSING) {
        return 0;
    }
    __u64 key = (__u64)event->skaddr;
    struct connection_info* connection = bpf_map_lookup_elem(&connections, &key);
    if (!connection) {
        struct connection_info info = {};
        const struct sock* sk = event->skaddr;
        struct net* net = NULL;
        if (BPF_CORE_READ_INTO(&net, sk, __sk_common.skc_net.net) || !net ||
            BPF_CORE_READ_INTO(&info.netns, net, ns.inum)) {
            error_count(READ_ERRORS);
            return 0;
        }
        if (info.netns != service_mapping.rps_netns &&
            info.netns != service_mapping.service_netns) {
            return 0;
        }
        if (bpf_probe_read_kernel(&info.local_ip, sizeof(info.local_ip), event->saddr) ||
            bpf_probe_read_kernel(&info.remote_ip, sizeof(info.remote_ip), event->daddr)) {
            error_count(READ_ERRORS);
            return 0;
        }
        info.local_port = event->sport;
        info.remote_port = event->dport;
        if (info.netns == service_mapping.rps_netns && info.local_ip == service_mapping.rps_ip &&
            info.local_port == service_mapping.rps_port) {
            info.direction = 0;
        } else if (info.netns == service_mapping.rps_netns &&
                   info.local_ip == service_mapping.rps_ip &&
                   info.remote_ip == service_mapping.service_ip &&
                   info.remote_port == service_mapping.service_port) {
            info.direction = 1;
        } else if (info.netns == service_mapping.service_netns &&
                   info.local_ip == service_mapping.service_ip &&
                   info.remote_ip == service_mapping.rps_ip &&
                   info.local_port == service_mapping.service_port) {
            info.direction = 2;
        } else {
            return 0;
        }
        info.id = __sync_fetch_and_add(&next_id, 1) + 1;
        /* Never evict a live identity: pointer reuse is handled by the state hook. */
        bpf_map_update_elem(&connections, &key, &info, BPF_NOEXIST);
        connection = bpf_map_lookup_elem(&connections, &key);
        if (!connection) {
            error_count(CONNECTION_ERRORS);
            return 0;
        }
    }
    publish(connection, now, EVENT_RETRANSMIT);
    return 0;
}
