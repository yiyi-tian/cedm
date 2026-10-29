#ifndef RPS_REACTOR_H
#define RPS_REACTOR_H

#include "runtime.h"
#include <netinet/in.h>
#include <stdint.h>

typedef struct reactor reactor_t;
enum { CONTROL_LISTENER = 1, CONTROL_NOTIFY = 2, CONTROL_SIGNAL = 3, CONTROL_STATUS = 4 };

typedef void (*reactor_control_fn)(void* context, uint64_t token);
reactor_t* reactor_create(const rps_server_config_t* config, server_shared_t* shared,
                          atomic_int* load);
int reactor_add_control(reactor_t* reactor, int fd, uint64_t token);
/* Consumes fd and its pre-reserved client/load slots, including on failure. */
void reactor_attach(reactor_t* reactor, int fd, const struct sockaddr_in* peer);
int reactor_poll(reactor_t* reactor, reactor_control_fn control, void* context);
void reactor_destroy(reactor_t* reactor);

#endif
