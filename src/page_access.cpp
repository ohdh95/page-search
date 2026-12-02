#include "page_access.h"
#include "search_instrumentation.h"
#include <cstring>
#include <limits>
#include <set>
#include <pthread.h>
#include <sys/prctl.h>
#include <system_error>

PageAccessMode parse_page_mode(const std::string &s) {
  if(s=="sync-load")return PageAccessMode::SyncLoad;
  if(s=="helper-prefetch")return PageAccessMode::HelperPrefetch;
  if(s=="helper-immediate-wait")return PageAccessMode::HelperImmediateWait;
  if(s=="late-load")return PageAccessMode::LateLoad;
  if(s=="late-prepare")return PageAccessMode::LatePrepare;
  if(s=="parallel-load")return PageAccessMode::ParallelLoad;
  if(s=="parallel-prefetch")return PageAccessMode::ParallelPrefetch;
  throw std::invalid_argument("unknown IV-A page mode: "+s);
}
const char *page_mode_name(PageAccessMode mode) {
  switch(mode) {
    case PageAccessMode::SyncLoad:return "sync-load";
    case PageAccessMode::HelperPrefetch:return "helper-prefetch";
    case PageAccessMode::HelperImmediateWait:return "helper-immediate-wait";
    case PageAccessMode::LateLoad:return "late-load";
    case PageAccessMode::LatePrepare:return "late-prepare";
    case PageAccessMode::ParallelLoad:return "parallel-load";
    case PageAccessMode::ParallelPrefetch:return "parallel-prefetch";
  }
  throw std::logic_error("invalid page access mode");
}
bool page_mode_is_parallel(PageAccessMode m) {
  return m==PageAccessMode::ParallelLoad || m==PageAccessMode::ParallelPrefetch;
}
bool page_mode_has_helper(PageAccessMode m) {
  return m==PageAccessMode::HelperPrefetch || m==PageAccessMode::HelperImmediateWait || page_mode_is_parallel(m);
}
size_t page_mode_helper_count(PageAccessMode m,size_t width) {
  if(!width || width>128)throw std::invalid_argument("page width must be in 1..128");
  return page_mode_is_parallel(m)?width:page_mode_has_helper(m)?1:0;
}
__attribute__((noinline)) uint8_t page_demand_touch(const volatile uint8_t *p) noexcept { return *p; }

PageAccessReader::PageAccessReader(std::shared_ptr<diskann::CmmhIndexBacking> b,PageAccessMode m,int cpu,Touch touch)
 :PageAccessReader(std::move(b),m,page_mode_has_helper(m)?std::vector<int>{cpu}:std::vector<int>{},std::move(touch)) {}
PageAccessReader::PageAccessReader(std::shared_ptr<diskann::CmmhIndexBacking> b,PageAccessMode m,std::vector<int> cpus,Touch touch)
 :backing_(std::move(b)),mode_(m),touch_(std::move(touch)) {
  ctx_=reinterpret_cast<IOContext>(this); // Opaque token, never passed to libaio.
  if(!backing_ || !backing_->active_bytes() || cpus.size()>128 ||
     (page_mode_is_parallel(m)?cpus.empty():cpus.size()!=(page_mode_has_helper(m)?1u:0u)))
    throw std::invalid_argument("IV-A backing/helper configuration");
  std::set<int> pinned;
  for(int cpu:cpus)if(cpu < -1 || cpu >= CPU_SETSIZE || (cpu>=0 && !pinned.insert(cpu).second))
    throw std::invalid_argument("IV-A helper CPUs must be distinct and valid");
  if(!touch_)touch_=page_demand_touch;
  jobs_.resize(cpus.size());affinities_.resize(cpus.size());helper_clocks_.resize(cpus.size());helper_query_start_.resize(cpus.size());
  try {
    for(size_t i=0;i<cpus.size();++i)helpers_.emplace_back(&PageAccessReader::worker,this,i,cpus[i]);
    std::unique_lock<std::mutex> lock(mutex_);
    done_.wait(lock,[&]{return ready_==helper_count();});
    if(startup_error_)std::rethrow_exception(startup_error_);
    for(size_t i=0;i<helpers_.size();++i){
      const int err=pthread_getcpuclockid(helpers_[i].native_handle(),&helper_clocks_[i]);
      if(err)throw std::system_error(err,std::generic_category(),"helper CPU clock");
    }
  } catch(...) {shutdown();throw;}
}
PageAccessReader::~PageAccessReader(){shutdown();}
void PageAccessReader::shutdown() noexcept {
  {std::lock_guard<std::mutex> lock(mutex_);stopping_=true;}
  work_.notify_all();
  for(auto &helper:helpers_)if(helper.joinable())helper.join(); // Drain every issued job.
}
void PageAccessReader::open(const std::string &p) {
  if(opened_)throw std::logic_error("IV-A reader already open");
  backing_->require_staged_file(p);opened_=true;
}
void PageAccessReader::close(){if(pending_)wait_beam(ctx_,batch_size_);registered_=opened_=false;stats_=nullptr;}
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
void PageAccessReader::deregister_thread(){if(pending_)wait_beam(ctx_,batch_size_);registered_=false;}
void PageAccessReader::deregister_all_threads(){deregister_thread();}
const char *PageAccessReader::memory_address(uint64_t offset,uint64_t bytes) const {
  if(offset>backing_->active_bytes() || bytes>backing_->active_bytes()-offset)
    throw std::out_of_range("IV-A address outside index");
  return backing_->data()+offset;
}
void PageAccessReader::set_query_stats(IOContext &ctx,diskann::QueryStats *stats){
  validate(ctx);if(pending_)throw std::logic_error("query ends with pending batch");
  if(stats_ && stats)throw std::logic_error("overlapping queries");
  if(stats_){stats_->helper_cpu_us=0;stats_->helper_cpu_per_thread_us.assign(helper_count(),0);}
  for(size_t i=0;i<helper_count();++i){
    timespec ts{};
    if(clock_gettime(helper_clocks_[i],&ts))throw std::runtime_error("helper CPU clock failed");
    const uint64_t now=uint64_t(ts.tv_sec)*1000000000+ts.tv_nsec;
    if(stats_){
      const double us=(now-helper_query_start_[i])/1000.0;
      stats_->helper_cpu_per_thread_us[i]=us;stats_->helper_cpu_us+=us;
    }
    if(stats)helper_query_start_[i]=now;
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
  if(pending_ || buffered_ || pages.empty() || pages.size()>128 || (page_mode_is_parallel(mode_) && pages.size()>helper_count()))
    throw std::logic_error("IV-A one nonempty batch at a time; parallel batch must fit helper pool");
  std::set<uint64_t> distinct;
  for(const auto &p:pages){
    // LateLoad performs bookkeeping only, and may describe an individual
    // record in a page. Other preparation policies still require page start.
    if(p.offset%4096 || !p.bytes || p.begin>=4096 || p.bytes>4096-p.begin ||
       (p.begin && mode_!=PageAccessMode::LateLoad))
      throw std::invalid_argument("invalid page/record range for access mode");
    memory_address(p.offset,p.begin+p.bytes);
    if(page_mode_is_parallel(mode_) && !distinct.insert(p.offset).second)
      throw std::invalid_argument("parallel frontier pages must be distinct");
  }
  // Build all potentially throwing metadata before publishing this generation.
  const size_t active=page_mode_is_parallel(mode_)?pages.size():1;
  std::vector<Job> next(active);
  for(size_t i=0;i<active;++i){
    next[i].pages=page_mode_is_parallel(mode_)?std::vector<MemoryPage>{pages[i]}:pages;
    next[i].beam=stats_?stats_->beam_id:0;next[i].trace=stats_ && bool(stats_->trace);
  }
  {std::lock_guard<std::mutex> lock(mutex_);
    if(stopping_ || issued_!=completed_ || issued_==std::numeric_limits<uint64_t>::max())
      throw std::logic_error("IV-A mailbox unavailable");
    ++issued_;batch_size_=pages.size();active_=active;remaining_=helper_count()?active:0;
    for(size_t i=0;i<active;++i){next[i].ticket=issued_;if(helper_count())jobs_[i]=std::move(next[i]);else job_=std::move(next[i]);}
    pending_=true;
  }
  if(helper_count())work_.notify_all();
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
  std::exception_ptr error;
  for(size_t i=0;i<(helper_count()?active_:1);++i){
    auto &j=helper_count()?jobs_[i]:job_;
    touches_+=j.touches;
    if(stats_){stats_->page_touch_count+=j.touches;if(stats_->trace)stats_->trace->append(j.events);}
    if(j.error && !error)error=j.error;
    j.events.clear();j.touches=0;j.cpu_ns=0;j.error=nullptr;
  }
  if(error){pending_=false;std::rethrow_exception(error);}
}
void PageAccessReader::wait_beam(IOContext &ctx,int count){
  validate(ctx);
  if(!pending_ || count!=static_cast<int>(batch_size_))throw std::logic_error("IV-A wrong or stale completion");
  if(helper_count()){
    std::unique_lock<std::mutex> lock(mutex_);done_.wait(lock,[&]{return completed_==issued_;});
    lock.unlock();pending_=false;collect();
  } else if(mode_==PageAccessMode::LatePrepare){execute(job_);completed_=issued_;collect();}
  else completed_=issued_; // SyncLoad already prepared; LateLoad does no touch.
  pending_=false;
}
void PageAccessReader::drain_pending(IOContext &ctx) noexcept {
  if(pending_)try{wait_beam(ctx,batch_size_);}catch(...){pending_=false;}
}
void PageAccessReader::worker(size_t id,int cpu) noexcept {
  std::exception_ptr startup;
  try{
    const auto name=page_mode_is_parallel(mode_)?"ps-read-"+std::to_string(id):std::string("ps-prefetch");
    prctl(PR_SET_NAME,name.c_str(),0,0,0);
    if(cpu>=0){cpu_set_t mask;CPU_ZERO(&mask);CPU_SET(cpu,&mask);
      int err=pthread_setaffinity_np(pthread_self(),sizeof(mask),&mask);
      if(err)throw std::system_error(err,std::generic_category(),"page helper affinity");}
    affinities_[id]=diskann::current_cpu_affinity();
  }catch(...){startup=std::current_exception();}
  {std::lock_guard<std::mutex> lock(mutex_);if(startup && !startup_error_)startup_error_=startup;++ready_;}
  done_.notify_all();if(startup)return;
  uint64_t seen=0;
  for(;;){
    {std::unique_lock<std::mutex> lock(mutex_);work_.wait(lock,[&]{return stopping_ || jobs_[id].ticket>seen;});
      if(jobs_[id].ticket<=seen && stopping_)return;
      seen=jobs_[id].ticket;}
    execute(jobs_[id]); // No shared mutex held while a demand load blocks.
    {std::lock_guard<std::mutex> lock(mutex_);if(--remaining_==0)completed_=seen;}
    done_.notify_one();
  }
}
