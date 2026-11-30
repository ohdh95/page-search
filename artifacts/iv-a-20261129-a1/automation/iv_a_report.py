#!/usr/bin/env python3
"""Validate complete IV-A evidence and derive per-run statistics/PDFs. No publishing."""
from iv_a_device import ROOT,OUT,save
from pathlib import Path
import csv,json,statistics,math,shutil
from collections import defaultdict
import sys
sys.path.insert(0,str(ROOT/'page-search/scripts'))
import analyze_iv_a as A
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

DEST=ROOT/'results/processed/IV-A-PageSearch/iv-a-20261129-a1'
NAMES={'ssd-async':'SSD-Async','ssd-sync':'SSD-Sync','sync-load':'CMM-H-Load',
       'helper-prefetch':'CMM-H-Prefetch','helper-immediate-wait':'CMM-H-HelperWait','late-load':'CMM-H-LateLoad'}
MODES=list(NAMES)

def write_csv(path,rows):
    assert rows
    with path.open('w') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)

def stats(values):
    return dict(mean=statistics.mean(values),sd=statistics.stdev(values) if len(values)>1 else None,min=min(values),max=max(values))

def main():
    all_runs=[json.loads(p.read_text()) for p in (OUT/'runs').glob('*/summary.json')]
    primary=[s for s in all_runs if s['phase'] in ['E2','E3','E3-control']]
    groups=defaultdict(list)
    for s in primary:groups[(s['W'],s['mode'])].append(s)
    required=[(1,m) for m in MODES]+[(4,m) for m in ['sync-load','helper-prefetch','ssd-async']]
    assert all(len(groups[k])==3 and {s['repetition'] for s in groups[k]}=={1,2,3} for k in required),'incomplete primary matrix'
    assert all(len(v)==3 for v in groups.values()),'duplicate or partial supplemental condition'
    e4=[s for s in all_runs if s['phase']=='E4']
    assert len(e4)==9 and len({(s['mode'],s['trace_first']) for s in e4})==9,'incomplete sampled traces'
    for W in [1,4]:
        modes={s['mode'] for s in all_runs if s['phase']=='E1' and s['W']==W}
        assert set(MODES+['late-prepare'])<=modes,'incomplete real-index smoke tests'
    decision=json.loads((OUT/'w4-control-decision.json').read_text())
    assert json.loads((OUT/'supplement-followup.json').read_text())['status']=='complete'
    if decision['needed']:
        assert len(groups[4,'helper-immediate-wait'])==len(groups[4,'ssd-sync'])==3
    variability=json.loads((OUT/'variability-review.json').read_text())
    variance_plan=json.loads((OUT/'variance-check-plan.json').read_text())
    ssd_variability=json.loads((OUT/'ssd-variability-review.json').read_text())
    variability['conditions']+=ssd_variability['conditions']
    variance_plan+=json.loads((OUT/'ssd-variance-check-plan.json').read_text())
    diagnostic=[s for s in all_runs if s['phase']=='variability-check']
    expected_variance={(s['W'],s['mode'],s['repetition']) for s in variance_plan}
    assert len(diagnostic)==len(variance_plan) and {(s['W'],s['mode'],s['repetition']) for s in diagnostic}==expected_variance,'incomplete variability checks'
    e0=[]
    for path in (OUT/'e0').glob('*/summary.json'):
        value=json.loads(path.read_text());assert value['status']=='PASS'
        times=[json.loads(l) for l in (path.parent/'timings.jsonl').read_text().splitlines()]
        for r,t in zip(value['results'],times):
            assert r['case']==t['case']
            e0.append(dict(repetition=path.parent.name,case=r['case'],first_touch_nand_reads=r['first_touch_nand_reads'],different_line_nand_reads=r['different_line_nand_reads'],prepare_us=t['prepare_ns']/1000,probe_us=t['different_line_probe_ns']/1000,status='PASS'))
    assert len(e0)==9,'three E0 repetitions required'
    DEST.mkdir(parents=True,exist_ok=True);fig=DEST/'figures';fig.mkdir(exist_ok=True)
    rows=[];equiv=[];refs={};metadata=[]
    for s in sorted(all_runs,key=lambda s:(s['W'],s['query_count'],s['label'])):
        key=(s['W'],s['query_count']);ref=refs.setdefault(key,s['stem'])
        check=A.summarize(Path(s['stem']),compare=Path(ref));m,queries=A.read(s['stem'])
        assert m['trace_enabled']==bool(s.get('trace_count'))
        assert m['search_cpu_affinities']==['0'] and m['helper_cpu_affinities']==(['1'] if m['H'] else [])
        assert m['source_revision'] in ['724fbb8','bc35203']
        equiv.append(dict(label=s['label'],W=s['W'],queries=s['query_count'],mode=s['mode'],reference=Path(ref).parent.name,topk_bit_exact=True,work_digest_equal=True,phase_sum_valid=True))
        metadata.append(dict(label=s['label'],backend=s['backend'],source_revision=m['source_revision'],query_count=m['query_count'],W=m['W'],H=m['H'],trace_enabled=m['trace_enabled'],mapping_allocated_bytes=m['mapping_allocated_bytes'],sector_scratch_bytes=m['sector_scratch_bytes'],last_pages_bytes=m['last_pages_bytes']))
        if s not in primary:continue
        assert not m['trace_enabled'] and s['query_count']==10000
        ph=s['phase_mean_us'];cpu=s['cpu_mean_us'];lat=s['latency_us'];work=s['work_mean']
        assert abs(sum(ph.values())-lat['mean'])<.001
        rows.append(dict(dataset='BIGANN360M-BNF',W=s['W'],L=300,K=10,use_ratio=1,mode=s['mode'],repeat=s['repetition'],query_count=10000,
            recall10_pct=s['recall_percent'],mean_latency_us=lat['mean'],p50_us=lat['p50'],p95_us=lat['p95'],p99_us=lat['p99'],
            logical_pages_per_query=work['logical_page_requests'],nand_reads_per_query=s['nand']['total_per_query'],
            exact_cmps_per_query=work['exact_distance_count'],pq_cmps_per_query=work['pq_distance_count'],target_nodes_per_query=work['seed_expand_count'],
            remaining_nodes_per_query=work['remaining_node_count'],extra_expand_per_query=work['extra_expand_count'],
            prepare_submit_us=ph['prepare_or_submit_us'],remaining_us=ph['previous_page_us'],wait_us=ph['wait_us'],target_us=ph['seed_expand_us'],cached_us=ph['cached_node_us'],other_us=ph['other_us'],
            main_cpu_us=cpu['main'],helper_cpu_us=cpu['helper'],total_cpu_us=cpu['total'],trace_enabled=False,
            device_cache_mib=4915 if s['backend']=='cmmh' else 0,source_commit=m['source_revision'],raw_directory=str(Path(s['stem']).parent)))
    write_csv(DEST/'runs.csv',rows);write_csv(DEST/'equivalence.csv',equiv);write_csv(DEST/'e0.csv',e0);write_csv(DEST/'metadata.csv',metadata)
    diagnostic_rows=[dict(label=s['label'],W=s['W'],mode=s['mode'],repetition=s['repetition'],query_count=s['query_count'],
        mean_latency_us=s['latency_us']['mean'],p99_us=s['latency_us']['p99'],recall10_pct=s['recall_percent'],
        nand_reads_per_query=s['nand']['total_per_query'],main_cpu_us=s['cpu_mean_us']['main'],helper_cpu_us=s['cpu_mean_us']['helper'],
        separate_backing_session=True,included_in_primary_statistics=False,raw_directory=str(Path(s['stem']).parent))
        for s in sorted(diagnostic,key=lambda s:(s['W'],s['mode'],s['repetition']))]
    if diagnostic_rows:write_csv(DEST/'variability_repeats.csv',diagnostic_rows)
    aggregates={};aggrows=[]
    metrics=[k for k in rows[0] if k.endswith(('_us','_per_query','_pct'))]
    for key,group in sorted(groups.items()):
        selected=[r for r in rows if (r['W'],r['mode'])==key]
        data={k:stats([r[k] for r in selected]) for k in metrics};aggregates[key]=data
        row=dict(W=key[0],mode=key[1],repetitions=len(selected))
        row.update({k+'_'+suffix:value for k,values in data.items() for suffix,value in values.items()});aggrows.append(row)
    write_csv(DEST/'aggregated.csv',aggrows)
    overlaps=[]
    for s in sorted(e4,key=lambda s:(s['trace_first'],s['mode'])):
        ov=s['guest_overlap'];ids={r['query_id'] for r in ov['rounds']};assert ids==set(range(s['trace_first'],s['trace_first']+16))
        overlaps.append(dict(mode=s['mode'],trace_first=s['trace_first'],traced_queries=len(ids),load_union_us=ov['load_union_ns']/1000,
             overlap_us=ov['load_remaining_overlap_ns']/1000,overlap_us_per_traced_query=ov['load_remaining_overlap_ns']/1000/len(ids),
             overlap_pct=100*ov['overlap_fraction'] if ov['overlap_fraction'] is not None else None,
             clock_domain='guest steady clock; not NAND-pure-compute overlap'))
    write_csv(DEST/'overlap.csv',overlaps)
    comparisons=[]
    pairs=[('ssd-sync','ssd-async'),('sync-load','helper-prefetch'),('helper-immediate-wait','helper-prefetch'),('late-load','helper-prefetch'),('sync-load','helper-immediate-wait')]
    for W in [1,4]:
        for base,test in pairs:
            if (W,base) not in aggregates or (W,test) not in aggregates:continue
            a,b=aggregates[W,base],aggregates[W,test]
            comparisons.append(dict(W=W,baseline=base,test=test,latency_reduction_pct=(1-b['mean_latency_us']['mean']/a['mean_latency_us']['mean'])*100,
                 speedup=a['mean_latency_us']['mean']/b['mean_latency_us']['mean'],nand_change_pct=(b['nand_reads_per_query']['mean']/a['nand_reads_per_query']['mean']-1)*100,
                 guest_cpu_change_pct=(b['total_cpu_us']['mean']/a['total_cpu_us']['mean']-1)*100))
    write_csv(DEST/'comparisons.csv',comparisons)
    # CPU domains remain separate; each host value covers the external gate window.
    host=[]
    for s in primary:
        d=json.loads((Path(s['stem']).parent/'host-cpu-delta.json').read_text())
        runtime=Path(json.loads((Path(s['stem']).parent/'STATUS.json').read_text())['runtime'])
        affinity=json.loads((runtime/'pinning.json').read_text())['affinities']
        buckets=defaultdict(float)
        for t in d['threads']:
            cpus=affinity.get(str(t['thread_id']),[])
            bucket='FTL' if cpus==[12] else 'poller' if len(cpus)==1 and 13<=cpus[0]<=20 else 'vCPU' if len(cpus)==1 else 'other'
            buckets[bucket]+=t['cpu_time_ns']/1e6
        host.append(dict(label=s['label'],W=s['W'],mode=s['mode'],repeat=s['repetition'],**{k+'_ms_per_query':buckets[k]/10000 for k in ['vCPU','FTL','poller','other']},
            process_cpu_ms_per_query=d['process_cpu_time_ns']/1e6/10000,process_and_thread_totals_not_added=True,
            complete_boundary_thread_coverage=d['complete_boundary_thread_coverage'],guest_cpu_not_added=True))
    write_csv(DEST/'host_cpu.csv',host)
    plt.rcParams.update({'font.size':9,'pdf.fonttype':42,'ps.fonttype':42,'axes.spines.top':False,'axes.spines.right':False})
    # Explicitly schematic: no invented timing measurements.
    f,axes=plt.subplots(3,1,figsize=(7.2,4.8),layout='constrained')
    diagrams=[('SSD-Async',[('Search',0,3,'Remaining'),('Search',3,1,'Wait'),('Search',4,1.5,'Target'),('I/O',0,4,'Async read')]),
        ('CMM-H-Load',[('Search',0,4,'Sync load'),('Search',4,3,'Remaining'),('Search',7,1.5,'Target')]),
        ('CMM-H-Prefetch (H=1)',[('Search',0,.3,'Post'),('Search',.3,3,'Remaining'),('Search',3.3,.7,'Wait'),('Search',4,1.5,'Target'),('Helper',.3,3.7,'Demand load')])]
    color={'Remaining':'#6baed6','Wait':'#c6dbef','Target':'#74c476','Sync load':'#fdae6b','Async read':'#fdae6b','Demand load':'#fdae6b','Post':'#969696'}
    for ax,(title,parts) in zip(axes,diagrams):
        lanes=list(dict.fromkeys(p[0] for p in parts))
        for lane,x,width,label in parts:
            y=lanes.index(lane);ax.barh(y,width,left=x,color=color[label],height=.58)
            if width>.4:ax.text(x+width/2,y,label,ha='center',va='center',fontsize=8)
        ax.set_yticks(range(len(lanes)),lanes);ax.invert_yaxis();ax.set_xlim(0,9);ax.set_xticks([]);ax.set_title(title,loc='left',fontsize=10)
    f.suptitle('Page Search execution order (schematic; not measured durations)',fontsize=11);f.savefig(fig/'execution_order.pdf');plt.close(f)
    phases=['prepare_submit_us','remaining_us','wait_us','target_us','cached_us','other_us']
    labels=['Prepare/submit','Remaining (elapsed)','Wait','Target (elapsed)','Cached','Other']
    colors=['#fdae6b','#6baed6','#bcbddc','#74c476','#d9d9d9','#969696']
    f,axes=plt.subplots(1,2,figsize=(11,4.6),layout='constrained')
    for ax,W in zip(axes,[1,4]):
        modes=[m for m in MODES if (W,m) in aggregates];x=np.arange(len(modes));bottom=np.zeros(len(modes))
        for phase,label,color_ in zip(phases,labels,colors):
            heights=np.array([aggregates[W,m][phase]['mean']/1000 for m in modes]);ax.bar(x,heights,bottom=bottom,label=label,color=color_);bottom+=heights
        ax.errorbar(x,bottom,yerr=[aggregates[W,m]['mean_latency_us']['sd']/1000 for m in modes],fmt='none',color='black',capsize=3)
        ax.set_xticks(x,[NAMES[m].replace('CMM-H-','CMM-H\n').replace('SSD-','SSD\n') for m in modes],rotation=20,ha='right');ax.set_ylabel('Mean search latency (ms/query)');ax.set_title(f'W={W}, T=1; mean ± sample SD of 3 runs')
    axes[0].legend(fontsize=8,ncol=2);f.savefig(fig/'latency_breakdown.pdf');plt.close(f)
    f,axes=plt.subplots(1,2,figsize=(9,3.7),layout='constrained')
    for ax,field,ylabel in zip(axes,['nand_reads_per_query','total_cpu_us'],['Model-issued NAND reads/query','Guest main + helper CPU (ms/query)']):
        modes=[m for m in MODES if (1,m) in aggregates];scale=1000 if field=='total_cpu_us' else 1
        ax.bar(np.arange(len(modes)),[aggregates[1,m][field]['mean']/scale for m in modes],yerr=[aggregates[1,m][field]['sd']/scale for m in modes],capsize=3,color='#6baed6')
        ax.set_xticks(range(len(modes)),[NAMES[m] for m in modes],rotation=30,ha='right');ax.set_ylabel(ylabel);ax.set_title('W=1; three runs')
    f.savefig(fig/'nand_and_guest_cpu.pdf');plt.close(f)
    f,ax=plt.subplots(figsize=(7,3.8),layout='constrained')
    for j,mode in enumerate(['sync-load','helper-prefetch','helper-immediate-wait']):
        values=[r['overlap_pct'] for r in sorted(overlaps,key=lambda r:r['trace_first']) if r['mode']==mode]
        ax.bar(np.arange(3)+(j-1)*.24,values,width=.24,label=NAMES[mode])
    ax.set_xticks(range(3),['Early: 0–15','Middle: 4992–5007','Late: 9984–9999']);ax.set_ylabel('Guest load–remaining overlap (%)');ax.set_ylim(0,100);ax.legend(fontsize=8)
    f.savefig(fig/'guest_overlap.pdf');plt.close(f)
    def fmt(key,metric,scale=1):
        v=aggregates[key][metric];return f'{v["mean"]/scale:.3f} ± {v["sd"]/scale:.3f}'
    text=['# IV-A Page Search 실험 결과','',
          'BIGANN360M Starling BNF에서 동일한 검색 작업을 수행하는 SSD-Async, CMM-H-Load, 고정 H1 CMM-H-Prefetch와 대조군을 비교했다. 본 측정은 trace OFF, 조건당 같은 10,000쿼리 순서 3회다.',
          '',f'실행 ID: `iv-a-20261129-a1`. 본 측정 {len(primary)}회, 별도 전체 순서 trace 9회, 실제 인덱스 smoke 및 E0 3회를 수집·검산했다. 선택 실험 DEEP180M은 수행하지 않았다.',
          '', '## 환경과 검증','',
          '- uint8 128D, R31, 256B record, 16 records/page, PQ32, L300/K10/T1, use_ratio=1, mem_L0/node cache0/SQ·reorder OFF.',
          '- CMM-H: 96GiB, guest DRAM96GiB, 16vCPU, 4,915MiB 16-way FIFO, Next-N0/FTL bypass OFF, 4KiB NAND40µs, 8ch×8LUN.',
          '- SSD: FEMU NVMe, 같은 NAND geometry·40µs, O_DIRECT+Linux AIO, 추가 host FIFO0. sector_scratch/last_pages는 유지한다.',
          '- Main guestCPU0→hostCPU2, helper guestCPU1→hostCPU3. 서로 다른 물리 코어, 같은 NUMA. FTL12/poller13–20 분리.',
          '- 실행 코드 `bc35203` (독립 E1 기준은 `724fbb8`), CTest10/10 PASS. AIO res/res2와 short read를 검사한다. 검색 공통 루프는 최초 구현과 같다.',
          '- BNF 파일의 기존 seal/hash와 inode를 확인하고 원본 그래프의384개 레코드/partition sample을 대조했다. 큰 입력의 전체 해시는 다시 계산하지 않았다.',
          '- E1은 query별 Top-K/거리 bit-exact, 작업량/digest 및 16-query 논리 이벤트 순서 비교. 본 측정도 같은 W별 query 작업량·Top-K를 재검산했다.',
          '- 선택 모드 late-prepare도 W1/W4 실제32-query 동등성을 확인했다. 이 모드의10k 성능 실험은 수행하지 않았다.',
          '- 그래프 backing/PFN은 세션 내 유지하고 검색 객체·helper는 각 cell에서 새로 만든다. 각 cell 시작에만 cache/EPT를 cold로 만들며 쿼리 중간에는 초기화하지 않는다.',
          '- 백엔드는 CMM-H 후 SSD 순서다. 각 백엔드 내부에서 모드 순서를 교대했다. 두 장치의 캐시 구조·물리 LPN 배치는 동일하지 않다.',
          '- W4에서도 CMM-H helper는1개이며 한 batch의 새 페이지를 순차적으로 읽는다. SSD-Async는 여러 I/O를 동시에 발행하므로 W4의 읽기 병렬성이 같다고 해석하지 않는다.',
          '', '## E0: 바이트 접근 검증','',
          '| 조건 | 첫 NAND / 다른 line 추가 NAND | 준비 시간 µs (3회 평균) | probe µs (3회 평균) |','|---|---:|---:|---:|']
    for case in ['main','helper','dram']:
        e=[r for r in e0 if r['case']==case];text.append(f'| {case} | {e[0]["first_touch_nand_reads"]} / {e[0]["different_line_nand_reads"]} | {statistics.mean(r["prepare_us"] for r in e):.3f} | {statistics.mean(r["probe_us"] for r in e):.3f} |')
    text+=['','PFN/NUMA, 별도 CPU, 첫 접근의40µs NAND 모델 이벤트를 함께 확인했다. 준비 시간에는 호출/헬퍼 전달 비용도 포함된다. 페이지 전체가 CPU cache에 들어갔다는 증거는 아니다.']
    text+=['','## 페이지 보관 공간','',
           '실행 metadata의 T1 할당량이다. 추가 SSD host FIFO는0이며, 아래 scratch 및 이전 페이지 보관 공간은 유지한다. PQ/후보 scratch/그래프 backing을 합친 전체 RSS를 뜻하지 않는다.','',
           '| Backend | W | sector_scratch B | last_pages B | Partition mapping B |',
           '|---|---:|---:|---:|---:|']
    for backend in ['cmmh','ssd']:
        for W in [1,4]:
            sizes={(m['sector_scratch_bytes'],m['last_pages_bytes'],m['mapping_allocated_bytes']) for m in metadata if m['backend']==backend and m['W']==W}
            assert len(sizes)==1
            values=next(iter(sizes));text.append(f'| {backend} | {W} | '+' | '.join(map(str,values))+' |')
    for W in [1,4]:
        text+=['',f'## W={W} 전체 성능','', '평균 ± 반복 간 sample SD. CPU는 guest thread CPU clock 측정값이다. P50/P95와 전체 작업량은 [CSV](artifacts/iv-a-20261129-a1/aggregated.csv)에 있다.','',
              '| Mode | Recall@10 % | Mean ms | P99 ms | Logical pages/query | NAND reads/query | Main CPU ms | Helper CPU ms |',
              '|---|---:|---:|---:|---:|---:|---:|---:|']
        for mode in MODES:
            key=(W,mode)
            if key not in aggregates:continue
            a=aggregates[key]
            text.append(f'| {NAMES[mode]} | {a["recall10_pct"]["mean"]:.3f} | {fmt(key,"mean_latency_us",1000)} | {fmt(key,"p99_us",1000)} | {a["logical_pages_per_query"]["mean"]:.3f} | {fmt(key,"nand_reads_per_query")} | {fmt(key,"main_cpu_us",1000)} | {fmt(key,"helper_cpu_us",1000)} |')
    text+=['','동일한 W에서 모든 모드의 query별 작업량은 일치한다. 아래는 본 측정의 query당 평균이다.','',
           '| W | Exact distances | PQ distances | Target | Remaining | Extra expand |',
           '|---:|---:|---:|---:|---:|---:|']
    for W in [1,4]:
        a=aggregates[W,'sync-load'];text.append('| '+str(W)+' | '+' | '.join(f'{a[k]["mean"]:.3f}' for k in ['exact_cmps_per_query','pq_cmps_per_query','target_nodes_per_query','remaining_nodes_per_query','extra_expand_per_query'])+' |')
    text+=['','## 비교와 해석','','양수 latency reduction은 개선, 양수 NAND/CPU change는 비용 증가다.','',
          '| W | Baseline → Test | Latency reduction % | NAND change % | Guest CPU change % |','|---:|---|---:|---:|---:|']
    for c in comparisons:text.append(f'| {c["W"]} | {NAMES[c["baseline"]]} → {NAMES[c["test"]]} | {c["latency_reduction_pct"]:.2f} | {c["nand_change_pct"]:.3f} | {c["guest_cpu_change_pct"]:.2f} |')
    if decision['needed']:
        text+=['','W1/W4의 Load→Prefetch 개선율 차이가10%p를 넘거나 부호가 바뀌면 W4 대조군을 추가한다는 기준을 적용했다. W4 HelperWait 3회는 별도 backing 세션, SSD-Sync 3회는 SSD-Async와 교대하여 수집했다. CMM-H 세션 간 PFN 동일성은 보장하지 않으므로 W4 추가 대조는 이 차이를 포함한다. 주 인과 대조는 동일 backing을 사용한 W1 HelperWait→Prefetch다.']
    else:
        text+=['','W1/W4 개선율 차이가10%p 이내이고 부호가 같아 W4 HelperWait/SSD-Sync 추가10k 대조군은 생략했다. 이 두 모드의 W4 실제32-query E1 검증은 수행했다.']
    for W in [1,4]:
        c=next(c for c in comparisons if c['W']==W and c['baseline']=='sync-load')
        text+=['',f'W={W}에서 Load 대비 Prefetch의 검색 지연 개선율은 {c["latency_reduction_pct"]:.2f}% (양수: 감소)이며, NAND 읽기 변화는 {c["nand_change_pct"]:+.3f}%다. 같은 query의 작업량과 결과가 같으므로 탐색량 변화로 설명할 수는 없다. 접근 시점·캐시 축출·재접근과 helper 실행 비용은 함께 고려해야 한다.']
    text+=['','## 반복 변동과 추가 확인','',
           '원래 3회의 값은 느린 실행도 모두 포함했다. 원래 조건별 평균 지연의 sample CV가5%를 넘으면 같은 설정으로10k 반복을2회 추가한다는 기준을 적용했다. 추가 반복은 별도 backing 세션이므로 원래3회 통계와 합치지 않았다. 모드 순서는 교대했으나 시간에 따른 호스트/에뮬레이터 변동을 완전히 제거하지 못한다.',
           '', '| W | Mode | 원래 r1/r2/r3 ms | Sample CV % | 추가 r4/r5 ms |',
           '|---:|---|---|---:|---|']
    for condition in variability['conditions']:
        W,mode=condition['W'],condition['mode']
        original=' / '.join(f'{x/1000:.3f}' for x in condition['mean_latency_us'])
        extra=[r for r in diagnostic_rows if r['W']==W and r['mode']==mode]
        values=' / '.join(f'{r["mean_latency_us"]/1000:.3f}' for r in extra) or '기준 미해당'
        text.append(f'| {W} | {NAMES[mode]} | {original} | {condition["cv_percent"]:.2f} | {values} |')
    if diagnostic_rows:
        text+=['',f'추가 확인 {len(diagnostic_rows)}회도 query별 결과/작업량 동등성과 실제 NAND counter를 검산했다. 상세값은 [variability_repeats.csv](artifacts/iv-a-20261129-a1/variability_repeats.csv)에 있다.']
        if all(s['backend']=='cmmh' for s in diagnostic):
            nand_values=sorted({s['nand']['total_per_query'] for s in diagnostic})
            text+=['','추가 반복의 NAND 읽기는 '+', '.join(f'{v:.4f}' for v in nand_values)+'회/query다. 최초 W1 세션의221.8224회/query와 작은 차이가 있으며, 별도 세션의 backing/PFN 배치를 동일하다고 가정하지 않는다. 추가 반복에서는 느려진 r3 수준의 지연 증가가 재현되지 않았다.']
    text+=['','W1 HelperWait r3는 앞선 약22.06ms에서26.01ms로, LateLoad r3도 약19.00ms에서32.14ms로 증가했다. 검색 결과·작업량·NAND 수는 같았다. HelperWait 구간의 host runqueue 지연은 이 증가를 설명할 만큼 크지 않았고, 사후 확인한 thermal throttling counter는0이었다. 변화 전후의 CPU 주파수 기준 자료가 없어 원인을 특정하지 않는다. 이 변동은 평균 기반 개선율의 불확실성이며, 큰 차이를 곧바로 파이프라인의 인과 효과로 해석하지 않는다.']
    text+=['','## 실행 구간과 중첩','','[지연 breakdown PDF](artifacts/iv-a-20261129-a1/figures/latency_breakdown.pdf) · [실행 순서 개념도 PDF](artifacts/iv-a-20261129-a1/figures/execution_order.pdf) · [NAND/CPU PDF](artifacts/iv-a-20261129-a1/figures/nand_and_guest_cpu.pdf) · [Guest overlap PDF](artifacts/iv-a-20261129-a1/figures/guest_overlap.pdf).','',
          '각 query에서 prepare/submit + remaining + cached + wait + target + other = total로 검산했다. Remaining/target 경과 시간에는 직접 접근 대기도 포함된다. 중첩된 load나 helper CPU를 wall-time stack에 더하지 않았다.', '',
          'W1 경과 시간 breakdown (µs/query, 반복 평균):','',
          '| Mode | Prepare/submit | Remaining | Wait | Target | Cached | Other |',
          '|---|---:|---:|---:|---:|---:|---:|']
    for mode in MODES:
        a=aggregates[1,mode];text.append('| '+NAMES[mode]+' | '+' | '.join(f'{a[k]["mean"]:.3f}' for k in phases)+' |')
    text+=['',
          '| Mode | 창 시작 query | Overlap µs/traced query | Load–remaining overlap % |','|---|---:|---:|---:|']
    for o in overlaps:text.append(f'| {NAMES[o["mode"]]} | {o["trace_first"]} | {o["overlap_us_per_traced_query"]:.3f} | {o["overlap_pct"]:.2f} |')
    text+=['','각 trace는 cold에서 시작한 전체10k 순서를 그대로 실행하고 해당16개만 기록했다. 비율은 load 구간 합집합과 remaining의 교집합을 전체 샘플에 합산하여 계산했다. 성능 표에는 이 trace 실행 지연을 사용하지 않았다.',
          '', '## 측정 범위와 한계','',
          '- CMM-H NAND 계측은 고정 Cylon V2 빌드의 read-and-reset window API다. 시작0/종료 interval counter를 검증했으며 검색 도중 reset은 없다. 노출되지 않는 hardware generation을 합성하지 않았다.',
          '- NAND 수는 모델이 발행한 읽기다. 논리 page touch/I/O 수로 대체하지 않았다. Main/helper 기원별 attribution 및 재읽기 분해는 null이며, demand 분류만으로 추론하지 않는다.',
          '- Guest overlap은 load 호출–remaining 경과 시간의 중첩이다. host NAND와 guest clock을 보정하지 않았으므로 NAND 서비스–순수 CPU 연산 중첩은 N/A다. SSD submit–wait 구간도 실제 SSD 서비스 시간으로 해석하지 않는다.',
          '- E1의 독립 host device trace는 NAND 이벤트 수와40µs service를 검증한다. E4는 guest sampled trace와 전체 stream NAND window만 수집했다.',
          '- 고정 Cylon host trace ring은 최대10M 이벤트다. E1에서 NAND 읽기당 약14개 이벤트가 기록되어, 10k 전체 stream은 이 한도를 넘을 것으로 예상된다. 따라서 전체 host trace를 수집했다고 주장하지 않으며, E4의 host NAND–guest 연산 정밀 결합은 미수행이다.',
          '- Trace 이벤트 기록 자체가 실행 구간과 중첩 비율에 영향을 줄 수 있다. Overlap 수치는 계측된16-query 창의 값이며 trace-OFF 본 측정에서 은닉된 시간을 직접 추정하는 값이 아니다.',
          '- Guest main/helper CPU와 host vCPU/FTL/poller 비용은 별도 [host_cpu.csv](artifacts/iv-a-20261129-a1/host_cpu.csv)로 보고한다. 두 domain을 더하지 않는다. Host 값은 외부 gate 경계와 tick 해상도의 영향을 받는다.',
          '- Guest CPU는 VM 내부 thread CPU clock의 계상값이다. EPT fault 중 guest thread가 scheduler에서 잠드는 AIO와 같은 방식으로 처리된다고 가정하지 않는다. 이 값을 순수 거리 계산 시간이나 실제 CMM-H에서 필요한 물리 CPU 비용으로 환산하지 않는다.',
          '- Host thread 역할은 이름 대신 검증된 TID/affinity 매핑으로 구분했다. Poller가 vCPU 이름을 상속할 수 있다. Host 비용에는 idle polling도 포함되며 idle baseline을 뺀 값이 아니다.',
          '- 동일10k 쿼리의3회 반복을 독립30k 표본으로 취급하지 않는다. 3회만으로 광범위한 통계적 일반화를 하지 않는다.',
          '- 실제 CMM-H prefetch API를 시험한 결과가 아니다. 별도 helper demand load로 선행 읽기 실행 방식을 모사한 Cylon 모델 결과다. SSD보다 보편적으로 빠르다는 주장이나 PCIe 인터페이스만의 인과 주장은 하지 않는다.',
          '- Channel transfer latency는0으로 설정되어 있으며 실제 PCIe/CXL 전송량·대역폭을 측정하지 않았다. SSD와 CMM-H의 절대 지연 차이를 물리 링크 특성 하나에 귀속하지 않는다.',
          '- 준비/계측 연결 오류와 controller 전환 기록은 보존했다. 실패한 partial run은 본 통계에 포함하지 않았다. 호스트 재부팅·kernel/firmware 변경·자동 sudo 갱신은 수행하지 않았다.',
          '', '## 재현 및 원자료','',
          '구현은 저장소 README와 [장치 실행 규약](docs/DEVICE_RUNS.md)을 따른다. 실제 실행 명령·계획·CPU/PFN/장치 로그와 counter 원자료는 아래 경로에 보존했다. VM/입력 파일은 저장소에 포함하지 않는다.',
          '',f'- 원자료: `{OUT}`.',f'- 후처리: `{DEST}`.',
          '- 표: [runs.csv](artifacts/iv-a-20261129-a1/runs.csv), [aggregated.csv](artifacts/iv-a-20261129-a1/aggregated.csv), [equivalence.csv](artifacts/iv-a-20261129-a1/equivalence.csv), [overlap.csv](artifacts/iv-a-20261129-a1/overlap.csv).',
          '- Source/input/build provenance와 gate controller snapshot은 [artifacts](artifacts/iv-a-20261129-a1)에 보존한다.',
          '- 후처리 명령: `python3 -B /home/ohdh95/graduate_work/scripts/iv_a_report.py`. 단일 backend 수집은 인증·준비된 VM에서 `python3 -B scripts/iv_a_collect.py cmmh --session` 또는 `ssd --session`이다.',
          '', '논문 IV-A에서는 실제 API를 모사한 helper라는 범위, 동일 작업량 검증, 준비/대기 은닉과 NAND 비용의 차이를 함께 설명한다. 위 표와 개념도·breakdown을 우선 사용하고, 기존 초록/결론에서 PCIe 전송 일반론으로 이 결과를 확대하지 않는다.','']
    (DEST/'result.md').write_text('\n'.join(text))
    save(DEST/'validation.json',dict(status='PASS',primary_runs=len(primary),diagnostic_repeats=len(diagnostic_rows),diagnostic_repeats_pooled=False,traced_full_stream_runs=len(e4),e0_repetitions=3,equivalent_runs=len(equiv),required_matrix_complete=True,pooling_independent_30k=False,nand_origin_known=False,clock_calibrated=False,publication_status_record=str(OUT/'publication.json')))
    print('REPORT_VALIDATED',DEST,flush=True)

if __name__=='__main__':main()
