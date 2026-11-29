#include "page_access.h"
#include "search_instrumentation.h"
#include <cstring>
#include <limits>
#include <pthread.h>
#include <sys/prctl.h>
#include <system_error>

PageAccessMode parse_page_mode(const std::string &s) {
  if(s=="sync-load")return PageAccessMode::SyncLoad;
  if(s=="helper-prefetch")return PageAccessMode::HelperPrefetch;
  if(s=="helper-immediate-wait")return PageAccessMode::HelperImmediateWait;
  if(s=="late-load")return PageAccessMode::LateLoad;
  if(s=="late-prepare")return PageAccessMode::LatePrepare;
  throw std::invalid_argument("unknown IV-A page mode: "+s);
}
const char *page_mode_name(PageAccessMode mode) {
  switch(mode) {
    case PageAccessMode::SyncLoad:return "sync-load";
    case PageAccessMode::HelperPrefetch:return "helper-prefetch";
    case PageAccessMode::HelperImmediateWait:return "helper-immediate-wait";
    case PageAccessMode::LateLoad:return "late-load";
    case PageAccessMode::LatePrepare:return "late-prepare";
  }
  throw std::logic_error("invalid page access mode");
}
bool page_mode_has_helper(PageAccessMode m) {
  return m==PageAccessMode::HelperPrefetch || m==PageAccessMode::HelperImmediateWait;
}
__attribute__((noinline)) uint8_t page_demand_touch(const volatile uint8_t *p) noexcept { return *p; }

PageAccessReader::PageAccessReader(std::shared_ptr<diskann::CmmhIndexBacking> b,PageAccessMode m,int cpu,Touch touch)
 :backing_(std::move(b)),mode_(m),touch_(std::move(touch)) {
  ctx_=reinterpret_cast<IOContext>(this); // Opaque token, never passed to libaio.
  if(!backing_ || !backing_->active_bytes() || cpu < -1 || cpu >= CPU_SETSIZE)
    throw std::invalid_argument("IV-A backing/CPU configuration");
  if(!touch_)touch_=page_demand_touch;
  if(helper_count()) {
    helper_=std::thread(&PageAccessReader::worker,this,cpu);
    std::unique_lock<std::mutex> lock(mutex_);
    done_.wait(lock,[&]{return ready_;});
    if(startup_error_){lock.unlock();shutdown();std::rethrow_exception(startup_error_);}
    const int err=pthread_getcpuclockid(helper_.native_handle(),&helper_clock_);
    if(err){lock.unlock();shutdown();throw std::system_error(err,std::generic_category(),"helper CPU clock");}
  }
}
PageAccessReader::~PageAccessReader(){shutdown();}
void PageAccessReader::shutdown() noexcept {
  {std::lock_guard<std::mutex> lock(mutex_);stopping_=true;}
  work_.notify_all();
  if(helper_.joinable())helper_.join(); // Any issued batch is drained first.
}
void PageAccessReader::open(const std::string &p) {
  if(opened_)throw std::logic_error("IV-A reader already open");
  backing_->require_staged_file(p);opened_=true;
}
void PageAccessReader::close(){if(pending_)wait_beam(ctx_,job_.pages.size());registered_=opened_=false;stats_=nullptr;}
void PageAccessReader::register_thread(){
  if(!opened_ || (registered_ && owner_!=std::this_thread::get_id()))
    throw std::logic_error("IV-A requires exactly one search context");
  owner_=std::this_thread::get_id();registered_=true;
}
IOContext &PageAccessReader::get_ctx(){validate(ctx_);return ctx_;}
void PageAccessReader::validate(IOContext &ctx) const {
  if(!opened_ || !registered_ || ctx!=ctx_ || owner_!=std::this_thread::get_id())
    throw std::logic_error("invalid IV-A search context");
}
void PageAccessReader::deregister_thread(){if(pending_)wait_beam(ctx_,job_.pages.size());registered_=false;}
void PageAccessReader::deregister_all_threads(){deregister_thread();}
const char *PageAccessReader::memory_address(uint64_t offset,uint64_t bytes) const {
  if(offset>backing_->active_bytes() || bytes>backing_->active_bytes()-offset)
    throw std::out_of_range("IV-A address outside index");
  return backing_->data()+offset;
}
void PageAccessReader::set_query_stats(IOContext &ctx,diskann::QueryStats *stats){
  validate(ctx);if(pending_)throw std::logic_error("query ends with pending batch");
  if(stats_ && stats)throw std::logic_error("overlapping queries");
  if(helper_count()){
    timespec ts{};
    if(clock_gettime(helper_clock_,&ts))throw std::runtime_error("helper CPU clock failed");
    const uint64_t now=uint64_t(ts.tv_sec)*1000000000+ts.tv_nsec;
    if(stats_)stats_->helper_cpu_us=(now-helper_query_start_)/1000.0;
    if(stats)helper_query_start_=now;
  }
  stats_=stats;
}
int PageAccessReader::submit_reqs(std::vector<AlignedRead> &r,IOContext &ctx){
  validate(ctx);
  if(pending_ || buffered_ || stats_)throw std::logic_error("IV-A buffered reads are initialization-only");
  for(const auto &q:r)if(!q.buf || !q.len)throw std::invalid_argument("invalid initialization read");
  for(const auto &q:r)std::memcpy(q.buf,memory_address(q.offset,q.len),q.len);
  buffered_=true;return static_cast<int>(r.size());
}
void PageAccessReader::get_events(IOContext &ctx,int){validate(ctx);if(!buffered_)throw std::logic_error("no initialization read");buffered_=false;}
void PageAccessReader::read(std::vector<AlignedRead>&r,IOContext&ctx,bool){auto n=submit_reqs(r,ctx);get_events(ctx,n);}
int PageAccessReader::prepare_beam(const std::vector<MemoryPage> &pages,IOContext &ctx){
  validate(ctx);
  if(pending_ || buffered_ || pages.empty() || pages.size()>128)
    throw std::logic_error("IV-A one nonempty batch at a time");
  for(const auto &p:pages){
    if(p.offset%4096 || !p.bytes || p.bytes>4096 || p.begin)
      throw std::invalid_argument("IV-A requires whole-page metadata and page-start touch");
    memory_address(p.offset,p.bytes);
  }
  Job next;next.pages=pages;next.beam=stats_?stats_->beam_id:0;next.trace=stats_ && bool(stats_->trace);
  {std::lock_guard<std::mutex> lock(mutex_);
    if(stopping_ || issued_!=completed_ || issued_==std::numeric_limits<uint64_t>::max())
      throw std::logic_error("IV-A mailbox unavailable");
    next.ticket=++issued_;job_=std::move(next);pending_=true;
  }
  if(helper_count())work_.notify_one();
  else if(mode_==PageAccessMode::SyncLoad){execute(job_);completed_=issued_;collect();}
  return static_cast<int>(pages.size());
}
void PageAccessReader::execute(Job &j) noexcept {
  auto event=[&](const char *name,int64_t page=-1,int64_t target=-1,int64_t slot=-1){
    if(j.trace)j.events.push_back({j.beam,diskann::monotonic_ns(),syscall(SYS_gettid),name,page,target,j.ticket,sched_getcpu(),slot});
  };
  const auto cpu=diskann::thread_cpu_ns();
  try {
    for(const auto &p:j.pages){
      event(helper_count()?"helper_read_start":"main_read_start",p.offset/4096-1,p.target_id,p.slot);
      touch_(reinterpret_cast<const volatile uint8_t*>(memory_address(p.offset,1)));++j.touches;
      event(helper_count()?"helper_read_end":"main_read_end",p.offset/4096-1,p.target_id,p.slot);
    }
    event("batch_done");
  } catch(...){j.error=std::current_exception();}
  j.cpu_ns=diskann::thread_cpu_ns()-cpu;
}
void PageAccessReader::collect(){
  touches_+=job_.touches;
  if(stats_){
    stats_->page_touch_count+=job_.touches;
    // Query-boundary CPU clock snapshots include mailbox/wakeup overhead too.
    if(stats_->trace)stats_->trace->append(job_.events);
  }
  auto error=job_.error;job_.events.clear();job_.touches=0;job_.cpu_ns=0;
  if(error){pending_=false;std::rethrow_exception(error);}
}
void PageAccessReader::wait_beam(IOContext &ctx,int count){
  validate(ctx);
  if(!pending_ || count!=static_cast<int>(job_.pages.size()))throw std::logic_error("IV-A wrong or stale completion");
  if(helper_count()){
    std::unique_lock<std::mutex> lock(mutex_);done_.wait(lock,[&]{return completed_==issued_;});
    lock.unlock();collect();
  } else if(mode_==PageAccessMode::LatePrepare){execute(job_);completed_=issued_;collect();}
  else completed_=issued_; // SyncLoad already prepared; LateLoad does no touch.
  pending_=false;
}
void PageAccessReader::drain_pending(IOContext &ctx) noexcept {
  if(pending_)try{wait_beam(ctx,job_.pages.size());}catch(...){pending_=false;}
}
void PageAccessReader::worker(int cpu) noexcept {
  try{
    prctl(PR_SET_NAME,"ps-prefetch",0,0,0);
    if(cpu>=0){cpu_set_t mask;CPU_ZERO(&mask);CPU_SET(cpu,&mask);
      int err=pthread_setaffinity_np(pthread_self(),sizeof(mask),&mask);
      if(err)throw std::system_error(err,std::generic_category(),"prefetch helper affinity");}
    affinities_.push_back(diskann::current_cpu_affinity());
  }catch(...){startup_error_=std::current_exception();}
  {std::lock_guard<std::mutex> lock(mutex_);ready_=true;}
  done_.notify_all();if(startup_error_)return;
  for(;;){
    {std::unique_lock<std::mutex> lock(mutex_);work_.wait(lock,[&]{return stopping_ || issued_!=completed_;});
      if(issued_==completed_ && stopping_)return;}
    execute(job_); // No mailbox mutex held during loads.
    {std::lock_guard<std::mutex> lock(mutex_);completed_=issued_;}
    done_.notify_one();
  }
}
