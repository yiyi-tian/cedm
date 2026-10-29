#ifndef METRICS_SHARED_H
#define METRICS_SHARED_H

struct service_config {
    unsigned int rps_netns;
    unsigned int service_netns;
    unsigned int rps_ip;
    unsigned int service_ip;
    unsigned short rps_port;
    unsigned short service_port;
};

struct connection_info {
    unsigned long long id;
    unsigned int netns;
    unsigned int local_ip;
    unsigned int remote_ip;
    unsigned short local_port;
    unsigned short remote_port;
    unsigned int direction;
};

struct metric_event {
    struct connection_info connection;
    unsigned long long time_ns;
    unsigned int type;
    unsigned int reserved;
};

enum { EVENT_RETRANSMIT = 1, EVENT_CLOSE = 2 };
enum { READ_ERRORS, RING_DROPS, CONNECTION_ERRORS, COUNTER_COUNT };
#define CONNECTION_CAPACITY 4096
#define RING_BYTES (8 * 1024 * 1024)
#endif
