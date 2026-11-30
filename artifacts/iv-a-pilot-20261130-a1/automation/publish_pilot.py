#!/usr/bin/env python3
"""Publish this completed pilot's derived results and compact raw evidence locally."""
import csv
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil

ROOT=Path('/home/ohdh95/graduate_work')
REPO=ROOT/'page-search'
RAW=ROOT/'results/raw/IV-A-PageSearch/iv-a-pilot-20261130-a1'
PROCESSED=ROOT/'results/processed/IV-A-PageSearch'/RAW.name
ART=REPO/'artifacts'/RAW.name
PAPER=Path('/home/ohdh95/CMM-H_기반_ANNS_분석')
SECTION=PAPER/'ispass_2027/07_page_search'
COHORT=SECTION/'iv_a_minimum_hypothesis_20261130'

def load(path):return json.loads(path.read_text())
def copy(source,target):target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,target)
def dump(path,value):path.write_text(json.dumps(value,indent=2,ensure_ascii=False)+'\n')
def number(value):return f'{float(value):.6f}'

assert load(RAW/'collection-status.json')['status']=='COLLECTION_COMPLETE'
assert len(load(PROCESSED/'equivalence.json'))==6
for backend in ['cmmh','ssd']:assert load(RAW/(backend+'-boot.json'))['status']=='closed'
ART.mkdir(exist_ok=False)
shutil.copytree(PROCESSED,ART/'processed')
shutil.copytree(RAW/'automation',ART/'automation',ignore=shutil.ignore_patterns('__pycache__'))
for f in RAW.glob('*.json'):
    if not f.name.startswith('slack-'):copy(f,ART/'environment'/f.name)
copy(RAW/'experiment-plan.md',ART/'experiment-plan.md')
shutil.copytree(RAW/'plans',ART/'plans')
raw_hashes={}
for backend in ['cmmh','ssd']:
    session=RAW/(backend+'-session-a1')
    for f in session.rglob('*'):
        if not f.is_file() or 'controller-source' in f.parts:continue
        rel=f.relative_to(RAW);raw_hashes[str(rel)]=dict(bytes=f.stat().st_size,sha256=hashlib.sha256(f.read_bytes()).hexdigest())
        if f.suffix in ['.csv','.bin'] or f.name=='guest-process.log':
            dest=ART/(str(rel)+'.gz');dest.parent.mkdir(parents=True,exist_ok=True)
            with gzip.GzipFile(filename=str(dest),mode='wb',mtime=0) as z:z.write(f.read_bytes())
        elif f.suffix in ['.json','.txt','.tsv']:copy(f,ART/rel)
    runtime=RAW/'runtime'/f'iv-a-pilot-{backend}-40-a1'
    for f in runtime.glob('*.json'):copy(f,ART/'environment'/backend/f.name)
dump(ART/'raw-files-sha256.json',dict(raw_root=str(RAW),files=raw_hashes))
dump(ART/'automation-sha256.json',{f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in (ART/'automation').glob('*.py')})
with (PROCESSED/'pilot-summary.csv').open() as f:rows=list(csv.DictReader(f))
with (PROCESSED/'pilot-comparisons.csv').open() as f:comparisons=list(csv.DictReader(f))
by={r['mode']:r for r in rows};hypotheses=load(PROCESSED/'hypotheses.json')

readme=f'''# IV-A 최소 가설 검증 — 재현

Run `{RAW.name}`. 요청 문서 [IV-A Minimum Hypothesis Test](experiment-plan.md)에 따라 새6조건을 각10,000쿼리1회 실행했다. [결과](RESULT.md). 기존 성능/trace 관측값은 재사용하지 않았다.

BIGANN360M Starling BNF, uint8/128/R31/256B/PQ32, L300/W4/K10/σ1/T1. NAND4KiB/40µs/8ch×8LUN, Next-N0. CMM-H는96GiB, DRAM96GiB, 4915MiB 16-way FIFO, FTL bypass OFF. SSD는 FEMU NVMe/O_DIRECT/Linux AIO, 장치 data cache 및 host FIFO OFF. Main vCPU0와 H4 vCPU1–4를 host 물리 코어2–6으로 고정하고 FTL/poller와 분리했다. Cell별 cold/zero 시작이며 query stream 중 reset하지 않았다. Guest/native 상세 trace는 모두 OFF다.

실행 순서는 CMM-H late-prepare→sync-load→parallel-load→parallel-prefetch, VM종료 후 SSD sync→async다. CMM-H4조건은 하나의 backing 주소/generation/PFN샘플을 유지했다. Native Controller는 [33492d1](https://github.com/ohdh95/page-search/commit/33492d1493370f03e6e40b1296cff0a8614ae1b2), binary SHA256 `644190fae83fb1882e9163cae53e9ffb6428228e3a64fea2d6879f53ae02189b`. 검색 binary는 앞선 build-native를 재빌드 없이 사용했으며 embedded source_revision은 `1d15b22-dirty`다. Pinned33492d1의 검색 소스는 이 빌드와 동일하고 실제 source/binary hash로 식별한다. 검색 코드·장치 binary는 바꾸지 않았다. 실제 device source/patch/binary, launch, CPU/NUMA/PFN 및 input provenance는 session/environment 기록에 있다.

`automation/`은 이번 새 output/runtime/guest 경로로 복사한 bootstrap, 실행 orchestration 및 n=1 후처리다. 같은 연구서버의 준비된 환경과 전용 tmux를 전제로 한다. 기존 연구서버 제어 모듈은 SHA로 검증하는 외부 의존성이다. 원래 날짜의 실행 경로는 증거이며 완료된 경로를 재사용하지 않는다. 새 cohort/path로 복사하고 기존 source/binary/dependency 조건을 확인한 후 준비된 ordinary-user tmux에서 `run_pilot.py`를 실행한다. 필요한 sudo는 이 VM의 CPU pinning으로 제한했으며 인증을 자동 갱신하지 않았다. 두 VM은 완료 후 정상 종료했다.

Pinned `scripts/run_native_iv_a.py --phase performance --execute`를 backend별로 호출한다. 각 config의 repetitions=1, query_count=10000이고 `plans/`에는 SSD2/CMM-H4 cell dry-run 결과가 있다. 후처리는 `python3 automation/analyze_pilot.py --raw <새raw경로> --output <새processed경로>`이다. 기존3회 전용 `report_native_iv_a.py`의 조건은 변경하지 않는다.

GitHub에 보존한 `*_queries.csv.gz`, Top-K `*.bin.gz`, guest log는 원본을 gzip으로 압축한 것이다. `gzip -dc FILE.gz > FILE`로 복원한다. [원본 SHA manifest](raw-files-sha256.json), `summary.json`, native raw counter/window/zero, gates, metadata, placement, source hashes로 검산한다. 전체 controller 소스 snapshot과 부팅/staging 원본 로그는 `{RAW}`에 보존했다. 대형 graph/OS hash를 새로 읽지 않았다.

본 성능은 구성당 n=1이므로 반복SD는null/빈칸이며 오차막대가 없다. 평균은 한 실행 안10k query의 평균이다. Remaining에는memory stall이 포함된다. LatePrepare의 늦은준비는 공통wait구간에 기록되어 wait열에 포함된다. Preparation+wait는 노출된비용이며 순수NAND시간이 아니다. Helper CPU는 guest thread CPU이며 물리host CPU나 순수계산시간으로 해석하지 않는다.
'''
(ART/'README.md').write_text(readme)
text=['# IV-A 최소 가설 검증 결과','',f'**새 본 성능6/6회 수집·검산 완료.** Run `{RAW.name}`. 각10,000쿼리1회, 상세trace OFF. 이전 결과를 합치지 않았다. [조건·재현](README.md).','',
      '| Backend | Mode | Mean ms | NAND/query | Recall@10 % | Prepare/submit ms | Wait ms | Remaining ms | Main CPU ms | Helper CPU ms |',
      '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|']
for r in rows:
    text.append('| '+ ' | '.join([r['backend'],r['mode'],*[number(r[k]) for k in ['latency_ms','nand_reads_per_query','recall_percent','prepare_submit_ms','wait_ms','remaining_ms','main_cpu_ms','helper_cpu_ms']]])+' |')
text+=['','| 비교 | Test / baseline | 지연 감소율 % | NAND 변화율 % | Prepare+wait 변화 ms | Remaining 변화 ms |',
       '|---|---:|---:|---:|---:|---:|']
for c in comparisons:
    text.append('| '+c['baseline']+' → '+c['test']+' | '+' | '.join(number(c[k]) for k in ['test_normalized','latency_reduction_percent','nand_change_percent','prepare_wait_change_ms','remaining_change_ms'])+' |')
text+=['','감소율은 `(baseline−test)/baseline×100`이며 음수는 지연 증가다. NAND 변화율은 `(test−baseline)/baseline×100`이다. 반복SD/통계적 유의성은 산출하지 않았다.','',
       '## 가설의 예비 판단','']
for c in comparisons:
    h=c['hypothesis'];direction=hypotheses[h]['direction_supported']
    label='예상 방향을 지지하는 관측' if direction else '예상 방향을 확인하지 못한 관측'
    text.append(f'- **{h}: {label}.** {c["baseline"]}→{c["test"]} 지연 감소율 {float(c["latency_reduction_percent"]):.3f}%, NAND 변화 {float(c["nand_change_percent"]):.3f}%, 준비+대기 변화 {float(c["prepare_wait_change_ms"]):.6f}ms.')
text+=['','H2는 H1보다 지연 개선율이 작은지를 기준으로 판단했다. LatePrepare와 SyncLoad 모두 명시적인 읽기–연산 중첩 OFF다. H3는 H4와 병렬 읽기방식을 유지하고 wait위치만 바꾼 비교다. 기대와 다른 수치도 그대로 제시하며, phase/NAND 차이로 관측 범위를 설명한다.','']
extra=load(PROCESSED/'supplementary-total-change.json')
text.append(f'참고로 SyncLoad→ParallelPrefetch 지연 감소율은 {extra["latency_reduction_percent"]:.3f}%다. 이 차이에는 읽기 병렬화·helper CPU 자원·대기위치 효과가 함께 포함되어 overlap 단독 효과가 아니다.')
text+=['','## 검증과 한계','',
       '여섯 조건 모두 query별 Top-K ID/거리 bits, logical page requests, exact/PQ·target/remaining/extra 작업량과 algorithm digest, Recall이 일치했다. Backend간 input provenance도 동일하다. CPU/NUMA/device 설정·cold/zero·정상40µs·CMM-H retained backing/PFN샘플 검사도 통과했다. 원자료 및 검증 기록은 각 session에 보존했다.',
       '이번 실행에는 guest/native trace가 없으므로 새로운 NAND 동시성 또는 load–remaining 중첩률을 보고하지 않는다. 대기 위치와 phase breakdown에 근거한 n=1 예비 판단이며, 반복 변동성·통계적 유의성·실제 중첩시간·SSD대CMM-H 절대우위·인터페이스만의 인과효과를 입증하지 않는다. 모델발행 NAND수는 논리page수나 CXL miss rate가 아니다. 일반 demand load의 명시적인 비동기 발행/완료 분리 문제와 Cylon+ EPT fault 제약을 구분한다. Helper는 실제 SW Prefetch API의 구현이 아닌 실행방식 모사다.',
       'LatePrepare의 wait열에는 늦은 페이지 준비가 포함된다. Remaining wall time은 메모리 stall을 포함하고, helper CPU는 wall-time stack에 더하지 않았다. 전체PFN walk가 아니라 backing의 샘플검증이다.',
       '', '[구성별 CSV](processed/pilot-summary.csv) · [비교 CSV](processed/pilot-comparisons.csv) · [동일성 검증](processed/equivalence.json) · [가설 판정](processed/hypotheses.json) · [provenance](processed/provenance.json)',
       '', '[정규화 지연 PDF](processed/figures/pilot-normalized-latency.pdf) · [지연 breakdown PDF](processed/figures/pilot-latency-breakdown.pdf).',
       '', '이번 성능 수집은 중단이나 재실행 없이 완료됐다. collection-status와 원본 controller/bootstrap 로그, 두 VM의 clean-close 기록을 보존했다. Slack 전달 증거는 로컬 raw cohort에 보존한다.']
(ART/'RESULT.md').write_text('\n'.join(text)+'\n')
for folder in ['data','figures']:(COHORT/folder).mkdir(exist_ok=False)
for f in PROCESSED.glob('*'):
    if f.is_file():copy(f,COHORT/'data'/f.name)
for f in (PROCESSED/'figures').glob('*.pdf'):copy(f,COHORT/'figures'/f.name)
canonical=(ART/'RESULT.md').read_text().replace('processed/figures/','figures/').replace('processed/','data/')
(COHORT/'RESULT.md').write_text(canonical+f'\n전체 session/환경 자료: [{ART}]({ART}).\n')
for parent in [PAPER,SECTION]:
    rel=COHORT.relative_to(parent)
    note=f'<!-- iv-a-minimum-20261130:begin -->\n**2026-11-30 IV-A 최소 가설 실험6/6회 완료:** SSD2모드·CMM-H4모드 각10k쿼리1회, trace OFF로 새 측정. 결과·작업량·Recall 및 장치/CPU/backing 검사 통과. 이전 수치 재사용 없이 n=1 예비판단과 PDF2개를 정리했다. [방법]({rel}/README.md) · [결과]({rel}/RESULT.md).\n<!-- iv-a-minimum-20261130:end -->'
    for name in ['README.md','RESULT.md']:
        p=parent/name;s=p.read_text();s,count=re.subn(r'<!-- iv-a-minimum-20261130:begin -->.*?<!-- iv-a-minimum-20261130:end -->',lambda _:note,s,flags=re.S)
        assert count==1;p.write_text(s)
print(ART)
