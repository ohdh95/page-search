"""Native windows are values, not fabricated cumulative generations."""
import json
from pathlib import Path


def save(path, value):
    with Path(path).open('x') as out:
        json.dump(value, out, indent=2, ensure_ascii=False, allow_nan=False)
        out.write('\n')


def nonnegative(value, name):
    if type(value) is not int or value < 0:
        raise ValueError('invalid native counter: '+name)
    return value


def normalize(backend, raw, queries, raw_file, configuration_verified):
    if type(queries) is not int or queries < 1:
        raise ValueError('positive query count required')
    if backend == 'cmmh':
        demand=nonnegative(raw['path']['mapped_nand_reads'],'mapped_nand_reads')
        prefetch=nonnegative(raw['prefetch']['nand_reads'],'prefetch.nand_reads')
        total=nonnegative(raw['total_nand_reads'],'total_nand_reads')
        if total!=demand+prefetch or raw['degree']!=0 or prefetch or raw['path']['skip_ftl_bypasses'] or raw['path']['unmapped_read_alloc_writes']:
            raise ValueError('Cylon native window mismatch, bypass, Next-N or unmapped allocation')
        if raw['pending']['pending'] or raw['prefetch']['scheduled']!=raw['prefetch']['completed'] or raw['prefetch']['scheduled']!=prefetch:
            raise ValueError('native window not drained')
        semantics='native_read_and_reset_window'
    elif backend == 'ssd':
        if raw['schema']!='page-femu-nand/v1':raise ValueError('unsupported FEMU counter schema')
        for key in ['demand','gc_reads','programs','gc_programs','erases','unmapped_reads','nvme_reads','nvme_writes','prefetch','dropped']:
            nonnegative(raw[key],key)
        if any(raw[k] for k in ['gc_reads','programs','gc_programs','erases','unmapped_reads','nvme_writes','prefetch','dropped']):
            raise ValueError('FEMU read-only window includes writes, GC, unmapped reads, prefetch or dropped trace')
        if raw['device_data_cache'] is not False:raise ValueError('FEMU device cache enabled')
        demand=total=raw['demand'];prefetch=0;semantics='native_explicit_reset_window'
    else:raise ValueError('unknown native backend')
    return dict(backend=backend,counter_semantics=semantics,count_point='model_issue',query_count=queries,
        nand_reads_total=total,nand_reads_per_query=total/queries,demand_reads=demand,device_prefetch_reads=prefetch,
        helper_origin_reads=None,main_origin_reads=None,refetch_reads=None,raw_counter_file=str(raw_file),
        configuration_verified=configuration_verified,generation=None,no_reset_during_search=True)


class Adapter:
    """Transport supplied by authenticated ResearchHost. All operations are gated."""
    def __init__(self, host):
        self.host=host;self.backend=host.backend;self.active=False;self.trace_active=False;self.tag=14000000

    def read(self, directory, name):
        if self.backend=='cmmh':
            self.tag+=1
            value=self.host.C.window_stats(self.host.q,self.host.runtime,'v2',self.tag,Path(directory)/name,quiesced=True)
            raw=value['raw'] # window_stats already preserves raw .txt and .json.
        else:
            raw=json.loads(self.host.q.command('qom-get',self.host.property('page-femu')))
            save(Path(directory)/(name+'.json'),raw)
        return raw

    def begin(self, directory):
        if self.active or self.trace_active:raise RuntimeError('cannot reset an active measurement')
        self.read(directory,'discard-before-cold')
        if self.backend=='cmmh':
            receipt=self.host.C.clear(quiesced=True)
            with (Path(directory)/'cold-control.txt').open('xb') as f:f.write(receipt)
        else:
            self.host.q.command('qom-set',dict(self.host.property('page-femu'),value='reset'))
        raw=self.read(directory,'counter-zero')
        value=normalize(self.backend,raw,1,Path(directory)/'counter-zero.json',True)
        if value['nand_reads_total'] or (self.backend=='cmmh' and raw['resident_pages']):
            raise ValueError('counter/cache not cold and zero')
        self.active=True
        return value

    def start_trace(self, directory, capacity=2000000):
        if not self.active or self.trace_active:raise RuntimeError('trace start outside measured gate')
        path=(Path(directory)/'device-trace.csv').resolve()
        if path.exists():raise FileExistsError(path)
        if self.backend=='cmmh':
            result=self.host.C.trace(self.host.q,'start',path,capacity,quiesced=True)
        else:
            self.host.q.command('qom-set',dict(self.host.property('page-femu'),value='start:'+str(path)))
            result=json.loads(self.host.q.command('qom-get',self.host.property('page-femu')))
        save(Path(directory)/'trace-start.json',result);self.trace_active=True

    def end(self,directory,queries):
        if not self.active:raise RuntimeError('no measured window to end')
        # Workload is parked at MEASURED; stop trace before any counter-control I/O.
        if self.trace_active:
            if self.backend=='cmmh':result=self.host.C.trace(self.host.q,'stop',quiesced=True)
            else:
                self.host.q.command('qom-set',dict(self.host.property('page-femu'),value='stop'))
                result=json.loads(self.host.q.command('qom-get',self.host.property('page-femu')))
            save(Path(directory)/'trace-stop.json',result);self.trace_active=False
        raw=self.read(directory,'native-counter-raw')
        value=normalize(self.backend,raw,queries,Path(directory)/'native-counter-raw.json',True)
        save(Path(directory)/'nand-window.json',value);self.active=False
        return value
