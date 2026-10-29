#include "service.h"
#include "reactor.h"
#include "logger.h"
#include "fault.h"
#include <arpa/inet.h>
#include <errno.h>
#include <pthread.h>
#include <stdlib.h>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <unistd.h>

#define ACCEPT_BUDGET 64
#define HANDOFF_BUDGET 64

typedef struct pending_client {
    int fd;
    struct sockaddr_in peer;
    struct pending_client* next;
} pending_client_t;

struct service;
typedef struct {
    struct service* service;
    int id;
    pthread_t thread;
    int started;
    int mutex_ready;
    pthread_mutex_t mutex;
    pending_client_t* head;
    pending_client_t* tail;
    int notify_fd;
    atomic_int load;
    reactor_t* reactor;
} worker_t;

typedef struct service {
    const rps_server_config_t* config;
    server_shared_t shared;
    worker_t* workers;
    int prepared;
    int next_worker;
    int listener;
    int signal_fd;
    int status_fd;
    int epfd;
} service_t;

static int notify(int fd) {
    uint64_t value = 1;
    ssize_t result;
    do {
        result = write(fd, &value, sizeof(value));
    } while (result < 0 && errno == EINTR);
    /* A full counter is already readable; notifications are not queue entries. */
    return result == sizeof(value) || (result < 0 && errno == EAGAIN) ? 0 : -1;
}

static void consume_notification(int fd) {
    uint64_t value;
    while (read(fd, &value, sizeof(value)) < 0 && errno == EINTR) {
    }
}

static void fail_service(service_t* service, const char* reason) {
    LOG_ERROR("SERVICE", "%s errno=%d", reason, errno);
    atomic_store(&service->shared.failed, true);
    atomic_store(&service->shared.stopping, true);
    if (service->status_fd >= 0) {
        notify(service->status_fd);
    }
}

static void reject_reserved(worker_t* worker, int fd) {
    close(fd);
    atomic_fetch_sub(&worker->load, 1);
    quota_release(&worker->service->shared.clients);
}

static pending_client_t* pop_client(worker_t* worker) {
    pthread_mutex_lock(&worker->mutex);
    pending_client_t* client = worker->head;
    if (client) {
        worker->head = client->next;
        if (!worker->head) {
            worker->tail = NULL;
        }
    }
    pthread_mutex_unlock(&worker->mutex);
    return client;
}

static void drain_pending(worker_t* worker) {
    for (int i = 0; i < HANDOFF_BUDGET; i++) {
        pending_client_t* client = pop_client(worker);
        if (!client) {
            return;
        }
        if (atomic_load(&worker->service->shared.stopping)) {
            reject_reserved(worker, client->fd);
        } else {
            reactor_attach(worker->reactor, client->fd, &client->peer);
        }
        free(client);
    }
    pthread_mutex_lock(&worker->mutex);
    int pending = worker->head != NULL;
    pthread_mutex_unlock(&worker->mutex);
    if (pending && notify(worker->notify_fd) < 0) {
        fail_service(worker->service, "handoff re-notification failed");
    }
}

static void worker_control(void* context, uint64_t token) {
    worker_t* worker = context;
    if (token == CONTROL_NOTIFY) {
        consume_notification(worker->notify_fd);
        drain_pending(worker);
    }
}

static void cleanup_worker(worker_t* worker) {
    /* Producers check stopping under this same queue lock before committing ownership. */
    if (worker->mutex_ready) {
        pending_client_t* client;
        while ((client = pop_client(worker))) {
            reject_reserved(worker, client->fd);
            free(client);
        }
    }
    reactor_destroy(worker->reactor);
    worker->reactor = NULL;
    assert(atomic_load(&worker->load) == 0);
}

static void* worker_main(void* context) {
    worker_t* worker = context;
    log_set_worker_id(worker->id);
    LOG_INFO("WORKER", "started");
    while (!atomic_load(&worker->service->shared.stopping)) {
        if (reactor_poll(worker->reactor, worker_control, worker) < 0) {
            fail_service(worker->service, "worker event loop failed");
            break;
        }
    }
    cleanup_worker(worker);
    LOG_INFO("WORKER", "stopped");
    return NULL;
}

static worker_t* choose_worker(service_t* service) {
    int count = service->config->reactor_threads;
    int best = service->next_worker;
    int minimum = atomic_load(&service->workers[best].load);
    for (int i = 1; i < count; i++) {
        int candidate = (service->next_worker + i) % count;
        int load = atomic_load(&service->workers[candidate].load);
        if (load < minimum) {
            best = candidate;
            minimum = load;
        }
    }
    service->next_worker = (best + 1) % count;
    return &service->workers[best];
}

static void dispatch_client(service_t* service, int fd, const struct sockaddr_in* peer) {
    if (!quota_reserve(&service->shared.clients)) {
        close(fd);
        return;
    }
    worker_t* worker = choose_worker(service);
    atomic_fetch_add(&worker->load, 1);
    if (service->config->reactor_threads == 1) {
        reactor_attach(worker->reactor, fd, peer);
        return;
    }
    pending_client_t* client = test_fail("handoff_alloc") ? NULL : malloc(sizeof(*client));
    if (!client) {
        LOG_ERROR("ACCEPT", "handoff allocation failed fd=%d", fd);
        reject_reserved(worker, fd);
        return;
    }
    *client = (pending_client_t){.fd = fd, .peer = *peer};
    pthread_mutex_lock(&worker->mutex);
    if (atomic_load(&service->shared.stopping)) {
        pthread_mutex_unlock(&worker->mutex);
        reject_reserved(worker, fd);
        free(client);
        return;
    }
    if (worker->tail) {
        worker->tail->next = client;
    } else {
        worker->head = client;
    }
    worker->tail = client;
    pthread_mutex_unlock(&worker->mutex);
    /* Ownership has transferred. On notification failure, shutdown drains the queue. */
    if (notify(worker->notify_fd) < 0) {
        fail_service(service, "handoff notification failed");
    }
}

static void accept_ready(service_t* service) {
    for (int i = 0; i < ACCEPT_BUDGET && !atomic_load(&service->shared.stopping); i++) {
        struct sockaddr_in peer;
        socklen_t length = sizeof(peer);
        int fd = accept4(service->listener, (struct sockaddr*)&peer, &length,
                         SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (fd < 0) {
            if (errno == EINTR) {
                i--;
                continue;
            }
            if (errno != EAGAIN && errno != EWOULDBLOCK) {
                LOG_ERROR("ACCEPT", "accept failed errno=%d", errno);
            }
            return;
        }
        dispatch_client(service, fd, &peer);
    }
}

static void service_control(void* context, uint64_t token) {
    service_t* service = context;
    if (token == CONTROL_LISTENER) {
        accept_ready(service);
    } else if (token == CONTROL_SIGNAL) {
        struct signalfd_siginfo info;
        ssize_t result;
        do {
            result = read(service->signal_fd, &info, sizeof(info));
        } while (result < 0 && errno == EINTR);
        if (result == sizeof(info)) {
            LOG_INFO("SERVICE", "received signal %u", info.ssi_signo);
            atomic_store(&service->shared.stopping, true);
        } else if (result >= 0 || errno != EAGAIN) {
            fail_service(service, "signal read failed");
        }
    } else if (token == CONTROL_STATUS) {
        consume_notification(service->status_fd);
    }
}

static int register_control(service_t* service, int fd, uint64_t token) {
    if (service->config->reactor_threads == 1) {
        return reactor_add_control(service->workers[0].reactor, fd, token);
    }
    struct epoll_event event = {.events = EPOLLIN, .data.u64 = token};
    return epoll_ctl(service->epfd, EPOLL_CTL_ADD, fd, &event);
}

static int prepare_workers(service_t* service) {
    int count = service->config->reactor_threads;
    service->workers = calloc((size_t)count, sizeof(*service->workers));
    if (!service->workers) {
        return -1;
    }
    for (int i = 0; i < count; i++) {
        worker_t* worker = &service->workers[i];
        worker->service = service;
        worker->id = i;
        worker->notify_fd = -1;
        atomic_init(&worker->load, 0);
        service->prepared++;
        if (pthread_mutex_init(&worker->mutex, NULL)) {
            return -1;
        }
        worker->mutex_ready = 1;
        worker->reactor = reactor_create(service->config, &service->shared, &worker->load);
        if (!worker->reactor) {
            return -1;
        }
        if (count > 1) {
            worker->notify_fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
            if (worker->notify_fd < 0 ||
                reactor_add_control(worker->reactor, worker->notify_fd, CONTROL_NOTIFY) < 0) {
                return -1;
            }
        }
    }
    if (count == 1) {
        log_set_worker_id(0);
        return 0;
    }
    for (int i = 0; i < count; i++) {
        worker_t* worker = &service->workers[i];
        int error = test_fail("thread_create")
                        ? EAGAIN
                        : pthread_create(&worker->thread, NULL, worker_main, worker);
        if (error) {
            errno = error;
            return -1;
        }
        worker->started = 1;
    }
    return 0;
}

int service_run(const rps_server_config_t* config) {
    service_t service = {
        .config = config, .listener = -1, .signal_fd = -1, .status_fd = -1, .epfd = -1};
    atomic_init(&service.shared.stopping, false);
    atomic_init(&service.shared.failed, false);
    quota_init(&service.shared.clients, config->queue_capacity);
    quota_init(&service.shared.websockets, config->max_websocket_connections);
    quota_init(&service.shared.backends, config->backend_pool_size);
    sigset_t signals;
    sigemptyset(&signals);
    sigaddset(&signals, SIGINT);
    sigaddset(&signals, SIGTERM);
    service.signal_fd = signalfd(-1, &signals, SFD_NONBLOCK | SFD_CLOEXEC);
    service.status_fd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    if (config->reactor_threads > 1) {
        service.epfd = epoll_create1(EPOLL_CLOEXEC);
    }
    if (service.signal_fd < 0 || service.status_fd < 0 ||
        (config->reactor_threads > 1 && service.epfd < 0) || prepare_workers(&service) < 0) {
        goto failure;
    }
    service.listener = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    int option = 1;
    struct sockaddr_in address = {.sin_family = AF_INET,
                                  .sin_port = htons((uint16_t)config->listen_port)};
    if (service.listener < 0 || inet_pton(AF_INET, config->listen_ip, &address.sin_addr) != 1 ||
        setsockopt(service.listener, SOL_SOCKET, SO_REUSEADDR, &option, sizeof(option)) < 0 ||
        bind(service.listener, (struct sockaddr*)&address, sizeof(address)) < 0 ||
        listen(service.listener, 1024) < 0 ||
        register_control(&service, service.listener, CONTROL_LISTENER) < 0 ||
        register_control(&service, service.signal_fd, CONTROL_SIGNAL) < 0 ||
        register_control(&service, service.status_fd, CONTROL_STATUS) < 0) {
        goto failure;
    }
    LOG_INFO("SERVICE", "listening %s:%d reactor_threads=%d", config->listen_ip,
             config->listen_port, config->reactor_threads);
    while (!atomic_load(&service.shared.stopping)) {
        if (config->reactor_threads == 1) {
            if (reactor_poll(service.workers[0].reactor, service_control, &service) < 0) {
                goto failure;
            }
        } else {
            struct epoll_event events[8];
            int count = epoll_wait(service.epfd, events, 8, 200);
            if (count < 0) {
                if (errno == EINTR) {
                    continue;
                }
                goto failure;
            }
            for (int i = 0; i < count && !atomic_load(&service.shared.stopping); i++) {
                service_control(&service, events[i].data.u64);
            }
        }
    }
    goto cleanup;
failure:
    fail_service(&service, "service initialization/run failed");
cleanup:
    if (service.listener >= 0) {
        close(service.listener);
    }
    atomic_store(&service.shared.stopping, true);
    for (int i = 0; i < service.prepared; i++) {
        if (service.workers[i].notify_fd >= 0) {
            notify(service.workers[i].notify_fd);
        }
    }
    for (int i = 0; i < service.prepared; i++) {
        worker_t* worker = &service.workers[i];
        if (worker->started) {
            pthread_join(worker->thread, NULL);
        } else {
            cleanup_worker(worker);
        }
        if (worker->notify_fd >= 0) {
            close(worker->notify_fd);
        }
        if (worker->mutex_ready) {
            pthread_mutex_destroy(&worker->mutex);
        }
    }
    free(service.workers);
    if (service.epfd >= 0) {
        close(service.epfd);
    }
    if (service.signal_fd >= 0) {
        close(service.signal_fd);
    }
    if (service.status_fd >= 0) {
        close(service.status_fd);
    }
    int clients = atomic_load(&service.shared.clients.used);
    int websockets = atomic_load(&service.shared.websockets.used);
    int backends = atomic_load(&service.shared.backends.used);
    LOG_INFO("SERVICE", "shutdown quotas clients=%d websockets=%d backends=%d", clients, websockets,
             backends);
    assert(!clients && !websockets && !backends);
    LOG_INFO("RPS", "Server shutdown complete");
    return atomic_load(&service.shared.failed) ? -1 : 0;
}
