#ifndef RPS_FAULT_H
#define RPS_FAULT_H

/* Fault injection exists only in the separately compiled test executable. */
#ifdef RPS_TESTING
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
static inline int test_fail(const char* point) {
    const char* selected = getenv("RPS_TEST_FAIL_POINT");
    if (!selected || strcmp(selected, point)) {
        return 0;
    }
    const char* after = getenv("RPS_TEST_FAIL_AFTER");
    unsigned target = after ? (unsigned)strtoul(after, NULL, 10) : 0;
    static atomic_uint hits;
    return atomic_fetch_add(&hits, 1) == target;
}
#else
static inline int test_fail(const char* point) {
    (void)point;
    return 0;
}
#endif
#endif
