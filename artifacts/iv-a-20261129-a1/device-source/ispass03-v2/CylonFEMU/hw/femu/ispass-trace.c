#include "qemu/osdep.h"
#include "nvme.h"
#include "ispass-trace.h"
#include "ispass-trace-buffer.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/timer.h"

struct IspassCylonTrace {
    IspassBuffer buffer;
    uint64_t next_request_id;
    FILE *output;
};

void femu_ispass_trace_init(Object *obj)
{
    FEMU(obj)->ispass_trace = g_new0(struct IspassCylonTrace, 1);
}

static int trace_finish(struct IspassCylonTrace *t)
{
    int rc = 0;
    ispass_stop(&t->buffer);
    if (t->output) {
        rc = ispass_write_csv_ex(t->output, &t->buffer, "host", "v2");
        if (fclose(t->output) != 0) rc = EIO;
        t->output = NULL;
    }
    return rc;
}

void femu_ispass_trace_finalize(Object *obj)
{
    struct IspassCylonTrace *t = FEMU(obj)->ispass_trace;
    if (!t) return;
    if (trace_finish(t)) warn_report("ISPASS trace final export failed");
    ispass_destroy(&t->buffer);
    g_free(t);
    FEMU(obj)->ispass_trace = NULL;
}

static char *trace_status(Object *obj, Error **errp)
{
    struct IspassCylonTrace *t = FEMU(obj)->ispass_trace;
    uint64_t count = __atomic_load_n(&t->buffer.next, __ATOMIC_SEQ_CST);
    return g_strdup_printf("{\"schema\":\"ispass-trace-control-v1\","
        "\"enabled\":%s,\"epoch\":%" PRIu64 ",\"capacity\":%" PRIu64 ","
        "\"attempted\":%" PRIu64 ",\"dropped\":%" PRIu64 ","
        "\"clock_errors\":%" PRIu64 ",\"clock_domain\":\"host\","
        "\"clock\":\"CLOCK_MONOTONIC_RAW\",\"query_mapping\":\"not-collected\"}",
        ispass_active_epoch(&t->buffer) ? "true" : "false", t->buffer.epoch,
        t->buffer.capacity, count,
        __atomic_load_n(&t->buffer.dropped, __ATOMIC_SEQ_CST),
        __atomic_load_n(&t->buffer.clock_errors, __ATOMIC_SEQ_CST));
}

/* QMP qom-set: property=ispass-trace; value=start:CAPACITY:/absolute/file.csv
 * Then value=stop exports the buffered window. The caller must quiesce search
 * and pending/helper work at boundaries; this property does NOT reset caches,
 * counters, timing state, or drain requests.
 */
static void trace_control(Object *obj, const char *value, Error **errp)
{
    FemuCtrl *n = FEMU(obj);
    struct IspassCylonTrace *t = n->ispass_trace;
    g_auto(GStrv) parts = NULL;
    char *end;
    unsigned long long capacity;
    int rc;
    if (!strcmp(value, "stop")) {
        if (!t->output) {
            error_setg(errp, "ISPASS trace has no open window");
            return;
        }
        rc = trace_finish(t);
        if (rc) error_setg_errno(errp, rc, "ISPASS trace export failed");
        else if (t->buffer.dropped || t->buffer.clock_errors)
            error_setg(errp, "ISPASS trace incomplete: inspect CSV metadata");
        return;
    }
    if (!DEVICE(n)->realized || !n->ssd || n->femu_mode != FEMU_CXLSSD_MODE) {
        error_setg(errp, "ISPASS trace requires a realized CXLSSD");
        return;
    }
    if (n->prefetch_degree || n->cxl_skip_ftl) {
        error_setg(errp, "ISPASS 0.3 requires Next-N=0 and cxl_skip_ftl=0");
        return;
    }
    parts = g_strsplit(value, ":", 3);
    if (g_strv_length(parts) != 3 || strcmp(parts[0], "start") ||
        parts[2][0] != '/') {
        error_setg(errp, "Use start:CAPACITY:/absolute/new.csv or stop");
        return;
    }
    errno = 0;
    capacity = strtoull(parts[1], &end, 10);
    if (errno || end == parts[1] || *end || !capacity || capacity > 10000000) {
        error_setg(errp, "ISPASS capacity must be 1..10000000 events");
        return;
    }
    if (t->output || ispass_active_epoch(&t->buffer)) {
        error_setg(errp, "Stop/export the preceding ISPASS trace first");
        return;
    }
    t->output = fopen(parts[2], "wx");
    if (!t->output) {
        error_setg_errno(errp, errno, "Cannot create new ISPASS CSV");
        return;
    }
    rc = ispass_start(&t->buffer, capacity);
    if (rc) {
        fclose(t->output);
        t->output = NULL; /* Preserve the empty failed-start artifact. */
        error_setg_errno(errp, rc, "Cannot allocate ISPASS trace");
    }
}

void femu_ispass_trace_register(ObjectClass *oc)
{
    object_class_property_add_str(oc, "ispass-trace", trace_status, trace_control);
}

void femu_ispass_trace_prepare(FemuCtrl *n, IspassRequestTrace *r, bool read)
{
    struct IspassCylonTrace *t = n->ispass_trace;
    memset(r, 0, sizeof(*r));
    r->epoch = ispass_active_epoch(&t->buffer);
    if (!r->epoch) return;
    r->request_id = __atomic_add_fetch(&t->next_request_id, 1, __ATOMIC_RELAXED);
    r->read_type = read ? ISP_CXL_READ : ISP_CXL_WRITE;
    r->parent_miss_id = r->fill_id = ISP_UNKNOWN;
    r->producer_thread_id = ispass_thread_id();
    r->enqueue_depth = n->cxl_req ? femu_ring_count(n->cxl_req) : ISP_UNKNOWN;
    /* Immediately before publication, not after: the consumer may finish first.
     * Only successfully dequeued requests are exported as cxl_enqueued.
     */
    r->enqueued_ns = ispass_now_ns();
}

static void trace_emit_extra(FemuCtrl *n, const IspassRequestTrace *r,
                       uint64_t lpn, uint32_t event_type, uint64_t now,
                       uint64_t model_time, uint64_t pending)
{
    if (!r->epoch || ispass_active_epoch(&n->ispass_trace->buffer) != r->epoch) return;
    IspassEvent e = ispass_event_init();
    e.time_ns = now;
    e.query_id = e.query_row = e.iteration_id = e.node_id = ISP_UNKNOWN;
    e.request_id = r->request_id;
    e.page_id = lpn;
    e.event_type = event_type;
    e.read_type = r->read_type;
    e.worker_id = -1;
    e.parent_miss_id = r->parent_miss_id;
    e.fill_id = r->fill_id;
    e.merged_request = r->merged_request;
    e.producer_thread_id = r->producer_thread_id;
    e.model_time_ns = model_time;
    if (event_type == ISP_NAND_SERVICE_START)
        e.model_observed_ns = qemu_clock_get_ns(QEMU_CLOCK_REALTIME);
    else if (event_type == ISP_COMPLETION_OBSERVED)
        e.model_observed_ns = model_time;
    e.pending_fills = pending;
    e.cxl_queue_depth = n->cxl_req ? femu_ring_count(n->cxl_req) : ISP_UNKNOWN;
    if (event_type == ISP_CXL_ENQUEUED) {
        /* Export is deferred to dequeue, but identify the original producer. */
        e.thread_id = r->producer_thread_id;
        e.cxl_queue_depth = r->enqueue_depth;
    }
    if (r->model.valid) {
        e.model_command_ns = r->model.command_ns;
        e.model_start_ns = r->model.start_ns;
        e.model_end_ns = r->model.end_ns;
        e.channel_id = r->model.channel_id;
        e.lun_id = r->model.lun_id;
    }
    e.scheduled_event = event_type == ISP_NAND_SERVICE_START;
    ispass_append(&n->ispass_trace->buffer, r->epoch, e);
}

static void trace_emit(FemuCtrl *n, const IspassRequestTrace *r,
                       uint64_t lpn, uint32_t type, uint64_t now)
{
    trace_emit_extra(n, r, lpn, type, now, ISP_UNKNOWN, ISP_UNKNOWN);
}

void femu_ispass_trace_dequeued(FemuCtrl *n, IspassRequestTrace *r, uint64_t lpn)
{
    if (!r->epoch || ispass_active_epoch(&n->ispass_trace->buffer) != r->epoch) return;
    uint64_t now = ispass_now_ns();
    trace_emit(n, r, lpn, ISP_CXL_ENQUEUED, r->enqueued_ns);
    trace_emit(n, r, lpn, ISP_CXL_DEQUEUED, now);
}

void femu_ispass_trace_miss(FemuCtrl *n, IspassRequestTrace *r, uint64_t lpn)
{
    if (!r->epoch || ispass_active_epoch(&n->ispass_trace->buffer) != r->epoch) return;
    r->miss_ns = ispass_now_ns();
    trace_emit(n, r, lpn, ISP_MISS_DETECTED, r->miss_ns);
}

void femu_ispass_trace_issued(FemuCtrl *n, IspassRequestTrace *r, uint64_t lpn)
{
    if (!r->epoch || ispass_active_epoch(&n->ispass_trace->buffer) != r->epoch) return;
    trace_emit(n, r, lpn, ISP_NAND_ISSUED, ispass_now_ns());
}

void femu_ispass_trace_new_fill(IspassRequestTrace *r)
{
    if (!r->epoch) return;
    /* Each request ID is device-unique across windows; reloading the same
     * LPN creates a different fill. No separate allocation/lock is needed. */
    r->parent_miss_id = r->fill_id = r->request_id;
}

void femu_ispass_trace_service(FemuCtrl *n, const IspassRequestTrace *r, uint64_t lpn)
{
    if (!r->epoch || !r->model.valid) return;
    trace_emit_extra(n, r, lpn, ISP_NAND_SERVICE_START, ispass_now_ns(),
                     r->model.start_ns, ISP_UNKNOWN);
}

void femu_ispass_trace_completed(FemuCtrl *n, const IspassRequestTrace *r,
                                uint64_t lpn, uint64_t observed_model_ns)
{
    if (!r->epoch || !r->model.valid) return;
    uint64_t now = ispass_now_ns();
    trace_emit_extra(n, r, lpn, ISP_NAND_COMPLETED, now,
                     r->model.end_ns, ISP_UNKNOWN);
    trace_emit_extra(n, r, lpn, ISP_COMPLETION_OBSERVED, now,
                     observed_model_ns, ISP_UNKNOWN);
}

void femu_ispass_trace_event(FemuCtrl *n, const IspassRequestTrace *r,
                            uint64_t lpn, uint32_t type)
{
    if (!r->epoch) return;
    trace_emit(n, r, lpn, type, ispass_now_ns());
}

void femu_ispass_trace_pending(FemuCtrl *n, const IspassRequestTrace *r,
                              uint64_t lpn, uint64_t count)
{
    if (!r->epoch) return;
    trace_emit_extra(n, r, lpn, ISP_QUEUE_SNAPSHOT, ispass_now_ns(), ISP_UNKNOWN, count);
}

void femu_ispass_trace_join(FemuCtrl *n, IspassRequestTrace *r,
                            const IspassRequestTrace *parent, uint64_t lpn)
{
    if (!r->epoch) return;
    r->merged_request = 1;
    if (parent->epoch == r->epoch) {
        r->parent_miss_id = parent->parent_miss_id;
        r->fill_id = parent->fill_id;
        r->model = parent->model;
    }
    /* Unknown parent means a window boundary cut an in-flight fill. The
     * checker rejects it; never manufacture a parent or another NAND read. */
    femu_ispass_trace_event(n, r, lpn, ISP_MERGED_REQUEST);
}
