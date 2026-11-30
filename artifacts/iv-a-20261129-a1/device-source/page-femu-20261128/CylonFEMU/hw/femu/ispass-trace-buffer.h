/* ISPASS diagnostic trace. Bounded, append-only; disabled by default.
 * Shared verbatim by Cylon V1.1/V2 and DiskANN. No I/O on append.
 * Lifecycle operations require a single controller. Event writers may race
 * stop; epoch checking prevents a stale producer from entering a new window.
 */
#ifndef ISPASS_TRACE_BUFFER_H
#define ISPASS_TRACE_BUFFER_H
#include <stdint.h>
#include <stdio.h>
#include <inttypes.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sched.h>
#include <errno.h>
#include <unistd.h>
#include <sys/syscall.h>

enum {
    ISP_QUERY_START = 1, ISP_QUERY_END, ISP_BEAM_START, ISP_BEAM_END,
    ISP_PAGE_ACCESS, ISP_CXL_ENQUEUED, ISP_CXL_DEQUEUED,
    ISP_MISS_DETECTED, ISP_NAND_ISSUED,
    ISP_NAND_SERVICE_START, ISP_NAND_COMPLETED, ISP_COMPLETION_OBSERVED,
    ISP_PAGE_READY, ISP_REQUEST_WAIT_END, ISP_CALLBACK_RETURN,
    ISP_MERGED_REQUEST, ISP_FILL_CREATED, ISP_QUEUE_SNAPSHOT,
    ISP_GUEST_LOAD_COMPLETED
};
enum { ISP_SEARCH = 1, ISP_HELPER, ISP_CXL_READ, ISP_CXL_WRITE };
#define ISP_UNKNOWN UINT64_MAX
/* These are QEMU_CLOCK_REALTIME model coordinates, NOT MONOTONIC_RAW.
 * A reservation may start in the future (or precede FTL dispatch). */
typedef struct IspassNandSchedule {
    uint64_t command_ns, start_ns, end_ns;
    int32_t channel_id, lun_id;
    uint32_t valid;
} IspassNandSchedule;
static inline void ispass_set_schedule(IspassNandSchedule *s, uint64_t command,
                                      uint64_t start, uint64_t end, int ch, int lun)
{
    if (!s) return;
    s->command_ns = command;
    s->start_ns = start;
    s->end_ns = end;
    s->channel_id = ch;
    s->lun_id = lun;
    s->valid = 1;
}
typedef struct IspassEvent {
    uint64_t time_ns, query_id, query_row, iteration_id;
    uint64_t request_id, node_id, page_id, aux;
    uint32_t event_type, read_type;
    int32_t worker_id;
    uint32_t merged_request;
    uint64_t parent_miss_id, fill_id;
    uint64_t model_time_ns, model_command_ns, model_start_ns, model_end_ns;
    uint64_t model_observed_ns;
    uint64_t cxl_queue_depth, pending_fills;
    uint32_t thread_id, process_id, producer_thread_id, scheduled_event;
    int32_t channel_id, lun_id;
} IspassEvent;

static inline uint32_t ispass_thread_id(void)
{
#ifdef __cplusplus
    static thread_local uint32_t cached;
#else
    static __thread uint32_t cached;
#endif
    if (!cached) cached = (uint32_t)syscall(SYS_gettid);
    return cached;
}
static inline IspassEvent ispass_event_init(void)
{
    IspassEvent e;
    memset(&e, 0, sizeof(e));
    e.query_id = e.query_row = e.iteration_id = e.request_id = ISP_UNKNOWN;
    e.node_id = e.page_id = e.parent_miss_id = e.fill_id = ISP_UNKNOWN;
    e.model_time_ns = e.model_command_ns = e.model_start_ns = e.model_end_ns = ISP_UNKNOWN;
    e.model_observed_ns = ISP_UNKNOWN;
    e.cxl_queue_depth = e.pending_fills = ISP_UNKNOWN;
    e.worker_id = e.channel_id = e.lun_id = -1;
    e.thread_id = ispass_thread_id();
    e.process_id = (uint32_t)getpid();
    return e;
}

typedef struct IspassBuffer {
    IspassEvent *events;
    uint64_t capacity, epoch, next, dropped, writers, clock_errors;
    int enabled;
} IspassBuffer;

static inline const char *ispass_event_name(uint32_t type)
{
    switch (type) {
    case ISP_QUERY_START: return "query_start";
    case ISP_QUERY_END: return "query_end";
    case ISP_BEAM_START: return "beam_iteration_start";
    case ISP_BEAM_END: return "beam_iteration_end";
    case ISP_PAGE_ACCESS: return "page_access";
    case ISP_CXL_ENQUEUED: return "cxl_enqueued";
    case ISP_CXL_DEQUEUED: return "cxl_dequeued";
    case ISP_MISS_DETECTED: return "miss_detected";
    case ISP_NAND_ISSUED: return "nand_issued";
    case ISP_NAND_SERVICE_START: return "nand_service_start";
    case ISP_NAND_COMPLETED: return "nand_completed";
    case ISP_COMPLETION_OBSERVED: return "completion_observed";
    case ISP_PAGE_READY: return "page_ready";
    case ISP_REQUEST_WAIT_END: return "request_wait_end";
    case ISP_CALLBACK_RETURN: return "callback_return";
    case ISP_MERGED_REQUEST: return "merged_request";
    case ISP_FILL_CREATED: return "fill_created";
    case ISP_QUEUE_SNAPSHOT: return "queue_snapshot";
    case ISP_GUEST_LOAD_COMPLETED: return "guest_load_completed";
    default: return "unknown";
    }
}
static inline const char *ispass_read_name(uint32_t type)
{
    switch (type) {
    case ISP_SEARCH: return "search";
    case ISP_HELPER: return "helper_load";
    case ISP_CXL_READ: return "cxl_demand_read";
    case ISP_CXL_WRITE: return "cxl_write_fetch";
    default: return "none";
    }
}
static inline uint64_t ispass_now_ns(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC_RAW, &ts) != 0) return 0;
    return (uint64_t)ts.tv_sec * UINT64_C(1000000000) + ts.tv_nsec;
}
static inline uint64_t ispass_active_epoch(const IspassBuffer *b)
{
    uint64_t epoch = __atomic_load_n(&b->epoch, __ATOMIC_SEQ_CST);
    return __atomic_load_n(&b->enabled, __ATOMIC_SEQ_CST) ? epoch : 0;
}
static inline void ispass_stop(IspassBuffer *b)
{
    __atomic_store_n(&b->enabled, 0, __ATOMIC_SEQ_CST);
    while (__atomic_load_n(&b->writers, __ATOMIC_SEQ_CST)) sched_yield();
}
/* No producer may retain b itself beyond its owner's lifetime. */
static inline void ispass_destroy(IspassBuffer *b)
{
    ispass_stop(b);
    free(b->events);
    b->events = NULL;
    b->capacity = 0;
}
static inline int ispass_start(IspassBuffer *b, uint64_t capacity)
{
    IspassEvent *events;
    if (__atomic_load_n(&b->enabled, __ATOMIC_SEQ_CST)) return EBUSY;
    if (!capacity || capacity > SIZE_MAX / sizeof(*events)) return EINVAL;
    if (__atomic_load_n(&b->epoch, __ATOMIC_SEQ_CST) == UINT64_MAX) return EOVERFLOW;
    events = (IspassEvent *)calloc((size_t)capacity, sizeof(*events));
    if (!events) return ENOMEM;
    /* Pre-touch every host page before the measurement window. */
    for (size_t i = 0; i < (size_t)capacity * sizeof(*events); i += 4096)
        ((volatile unsigned char *)events)[i] = 0;
    ispass_stop(b);
    free(b->events);
    b->events = events;
    b->capacity = capacity;
    __atomic_store_n(&b->next, 0, __ATOMIC_SEQ_CST);
    __atomic_store_n(&b->dropped, 0, __ATOMIC_SEQ_CST);
    __atomic_store_n(&b->clock_errors, 0, __ATOMIC_SEQ_CST);
    __atomic_add_fetch(&b->epoch, 1, __ATOMIC_SEQ_CST);
    __atomic_store_n(&b->enabled, 1, __ATOMIC_SEQ_CST);
    return 0;
}
static inline int ispass_append(IspassBuffer *b, uint64_t epoch, IspassEvent event)
{
    uint64_t slot;
    if (!epoch || !__atomic_load_n(&b->enabled, __ATOMIC_SEQ_CST)) return 0;
    __atomic_add_fetch(&b->writers, 1, __ATOMIC_SEQ_CST);
    if (!__atomic_load_n(&b->enabled, __ATOMIC_SEQ_CST) ||
        epoch != __atomic_load_n(&b->epoch, __ATOMIC_SEQ_CST)) {
        __atomic_sub_fetch(&b->writers, 1, __ATOMIC_SEQ_CST);
        return 0;
    }
    if (!event.time_ns) {
        __atomic_add_fetch(&b->clock_errors, 1, __ATOMIC_RELAXED);
    }
    slot = __atomic_fetch_add(&b->next, 1, __ATOMIC_RELAXED);
    if (slot < b->capacity) b->events[slot] = event;
    else __atomic_add_fetch(&b->dropped, 1, __ATOMIC_RELAXED);
    __atomic_sub_fetch(&b->writers, 1, __ATOMIC_SEQ_CST);
    return slot < b->capacity;
}
/* Caller must stop the buffer and quiesce its event producers before export. */
static inline int ispass_write_csv_ex(FILE *f, const IspassBuffer *b, const char *domain,
                                      const char *engine)
{
    uint64_t count = __atomic_load_n(&b->next, __ATOMIC_SEQ_CST);
    uint64_t dropped = __atomic_load_n(&b->dropped, __ATOMIC_SEQ_CST);
    uint64_t clock_errors = __atomic_load_n(&b->clock_errors, __ATOMIC_SEQ_CST);
    if (__atomic_load_n(&b->enabled, __ATOMIC_SEQ_CST)) return EBUSY;
    if (count > b->capacity) count = b->capacity;
    if (fprintf(f, "# {\"schema\":\"ispass-events-v2\",\"clock_domain\":\"%s\","
                   "\"engine\":\"%s\","
                   "\"clock\":\"CLOCK_MONOTONIC_RAW\",\"epoch\":%" PRIu64 ","
                   "\"model_clock\":\"QEMU_CLOCK_REALTIME\","
                   "\"model_clock_comparable_to_timestamp\":false,"
                   "\"channel_transfer_modeled\":false,"
                   "\"capacity\":%" PRIu64 ",\"recorded\":%" PRIu64 ","
                   "\"dropped\":%" PRIu64 ",\"clock_errors\":%" PRIu64 ","
                   "\"complete\":%s,\"unknown_u64\":%" PRIu64 "}\n",
                domain, engine, b->epoch, b->capacity, count, dropped, clock_errors,
                dropped || clock_errors ? "false" : "true", (uint64_t)ISP_UNKNOWN) < 0) return EIO;
    if (fprintf(f, "sequence,timestamp_ns,query_id,query_row,iteration_id,request_id,"
                   "node_id,page_id,aux,event_type,read_type,worker_id,"
                   "parent_miss_id,fill_id,merged_request,thread_id,process_id,producer_thread_id,"
                   "model_time_ns,model_command_ns,model_start_ns,model_end_ns,model_observed_ns,scheduled_event,"
                   "channel_id,lun_id,cxl_queue_depth,pending_fills\n") < 0) return EIO;
    for (uint64_t i = 0; i < count; ++i) {
        const IspassEvent *e = &b->events[i];
        if (fprintf(f, "%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ","
                       "%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%"
                       PRIu64 ",%s,%s,%" PRId32 ",%" PRIu64 ",%" PRIu64 ",%u,%u,%u,%u,"
                       "%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%u,%d,%d,"
                       "%" PRIu64 ",%" PRIu64 "\n",
                    i, e->time_ns, e->query_id, e->query_row, e->iteration_id,
                    e->request_id, e->node_id, e->page_id, e->aux,
                    ispass_event_name(e->event_type), ispass_read_name(e->read_type),
                    e->worker_id, e->parent_miss_id, e->fill_id, e->merged_request,
                    e->thread_id, e->process_id, e->producer_thread_id,
                    e->model_time_ns, e->model_command_ns, e->model_start_ns, e->model_end_ns, e->model_observed_ns,
                    e->scheduled_event, e->channel_id, e->lun_id,
                    e->cxl_queue_depth, e->pending_fills) < 0) return EIO;
    }
    return fflush(f) == 0 ? 0 : EIO;
}
static inline int ispass_write_csv(FILE *f, const IspassBuffer *b, const char *domain)
{
    return ispass_write_csv_ex(f, b, domain, "unspecified");
}
#endif
