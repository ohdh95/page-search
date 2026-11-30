#ifndef FEMU_ISPASS_TRACE_H
#define FEMU_ISPASS_TRACE_H
#include "qemu/osdep.h"
#include "qom/object.h"
#include "ispass-trace-buffer.h"
struct FemuCtrl;
typedef struct IspassRequestTrace {
    uint64_t epoch, request_id, enqueued_ns, miss_ns;
    uint64_t parent_miss_id, fill_id, enqueue_depth;
    IspassNandSchedule model;
    uint32_t read_type, producer_thread_id, merged_request;
} IspassRequestTrace;
void femu_ispass_trace_init(Object *obj);
void femu_ispass_trace_finalize(Object *obj);
void femu_ispass_trace_register(ObjectClass *oc);
void femu_ispass_trace_prepare(struct FemuCtrl *n, IspassRequestTrace *trace, bool read);
void femu_ispass_trace_dequeued(struct FemuCtrl *n, IspassRequestTrace *trace, uint64_t lpn);
void femu_ispass_trace_miss(struct FemuCtrl *n, IspassRequestTrace *trace, uint64_t lpn);
void femu_ispass_trace_issued(struct FemuCtrl *n, IspassRequestTrace *trace, uint64_t lpn);
void femu_ispass_trace_service(struct FemuCtrl *n, const IspassRequestTrace *r, uint64_t lpn);
void femu_ispass_trace_completed(struct FemuCtrl *n, const IspassRequestTrace *r,
                                uint64_t lpn, uint64_t observed_model_ns);
void femu_ispass_trace_event(struct FemuCtrl *n, const IspassRequestTrace *r,
                            uint64_t lpn, uint32_t type);
void femu_ispass_trace_pending(struct FemuCtrl *n, const IspassRequestTrace *r,
                              uint64_t lpn, uint64_t count);
void femu_ispass_trace_new_fill(IspassRequestTrace *r);
void femu_ispass_trace_join(struct FemuCtrl *n, IspassRequestTrace *r,
                            const IspassRequestTrace *parent, uint64_t lpn);
#endif
