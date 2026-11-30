#!/usr/bin/env python3
"""Finish the explicitly authorized IV-A run after all measurement gates pass.

Only --publish commits/pushes. This controller never renews sudo, changes host
settings, kills an unrelated process, or substitutes partial data for a result.
"""
from iv_a_device import ROOT,OUT,save,NOTICE,attach,remote
from iv_a_collect import variance_plan
from pathlib import Path
import argparse,contextlib,datetime,hashlib,json,os,re,shutil,subprocess,sys,time

REPO=ROOT/'page-search'
DEST=ROOT/'results/processed/IV-A-PageSearch/iv-a-20261129-a1'
PAPER=Path('/home/ohdh95/CMM-H_기반_ANNS_분석')
EXP=PAPER/'ispass_2027/07_page_search/iv_a_single_helper_20261129'
ART=Path('artifacts/iv-a-20261129-a1')
URL='https://github.com/ohdh95/page-search/blob/main/result.md'

def command(args,cwd=ROOT):
    return subprocess.check_output(args,cwd=cwd,text=True,stderr=subprocess.STDOUT)

def git(*args):return command(['git',*args],REPO).rstrip('\n')

def check_publication_whitespace(cached=False):
    # CSV's standard CRLF is valid. Frozen device patches, the original user
    # plan (Markdown hard breaks), and filefrag output retain original bytes.
    exclusions=[str(ART/'device-source'),str(ART/'environment/iv-a-ssd-40-a1/filefrag.txt'),'docs/IV-A_EXPERIMENT_PLAN.md']
    return command(['git','-c','core.whitespace=cr-at-eol','diff',*(['--cached'] if cached else []),'--check','--','.',
                    *[':(exclude)'+p for p in exclusions]],REPO)

def run_script(name,log_name,args=()):
    with (OUT/log_name).open('x') as log:
        subprocess.run([sys.executable,'-B',str(ROOT/'scripts'/name),*args],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,check=True)

def documents(commit,validation):
    history=OUT/'document-history-before-final';history.mkdir(exist_ok=True)
    for name in ['README.md','RESULT.md']:
        if not (history/name).exists():shutil.copy2(EXP/name,history/name)
    shutil.copytree(REPO/ART,EXP/ART,dirs_exist_ok=True)
    result=(DEST/'result.md').read_text()
    result=result.replace('(docs/','(https://github.com/ohdh95/page-search/blob/'+commit+'/docs/')
    result+=f'\nGitHub 게시 commit: [{commit}](https://github.com/ohdh95/page-search/commit/{commit}).\n'
    (EXP/'RESULT.md').write_text(result)
    readme=f'''# IV-A: CMM-H Page Search 읽기–검색 처리 중첩

BIGANN360M Starling BNF에서 동일한 Page Search 경로의 SSD 비동기 I/O,
CMM-H 동기 page-start load, 고정 H1 선행 load를 비교한다. 동일 작업량에서
대기 위치 변경이 지연·NAND 읽기·CPU 계상값에 주는 영향을 확인하는 실험이다.
실제 CMM-H prefetch API를 구현한 결과가 아니라 Cylon의 helper demand load 모사다.

실행 ID `iv-a-20261129-a1`; 필수 측정·검산·GitHub 게시 완료.
결과와 한계는 [RESULT.md](RESULT.md), 코드는 [게시 commit](https://github.com/ohdh95/page-search/commit/{commit})에 있다.
원래3회 통계와 변동 확인 추가 반복은 구분한다. 과거 구현 검증은
`validation-summary.json` 및 workspace의 `document-history-before-final`에 보존했다.

## 환경과 입력

- BIGANN360M, uint8 128D, R31, 256B record, 16/page, PQ32, 동일 BNF graph/partition.
- L300/K10/T1, use_ratio1, W1/W4, H0 또는 고정 H1. node cache0/mem_L0/SQ·reorder OFF.
- 동일10,000query 및 GT, query 순서 seed2026082401. 파일 출처·기존 seal/hash와384-record 대조는 [input provenance]({ART}/environment/input-provenance.json).
- CMM-H96GiB, guest DRAM96GiB,16vCPU,4,915MiB16-wayFIFO. NAND4KiB40µs,8ch×8LUN, Next-N0/bypass OFF.
- SSD는 같은 NAND geometry의 FEMU NVMe, 추가 host FIFO0, O_DIRECT+libaio. sector_scratch/last_pages 유지.
- main guest0→host2, helper guest1→host3, 서로 다른 물리 코어/동일 NUMA. FTL12/pollers13–20 분리.
- 실제 ANN 측정 build `bc35203`, 독립 E1 기준 `724fbb8`, 공통 검색 루프는 최초 `2422e16`과 동일. CTest10/10 PASS.
- QEMU source/binary hash·patch·launch 및 CPU/PFN 검증은 [environment]({ART}/environment)와 [device-source]({ART}/device-source).
- 각 실행 시작에만 cache/EPT를 cold로 준비. 세션 내 backing/PFN 유지, 검색 객체/helper는 매 실행 새로 생성. backend 순서는 CMM-H 후 SSD.
- CMM-H counter는 고정 빌드의 read-and-reset window. 시작0/종료window를 저장하며 query stream 중 reset하지 않는다. 노출되지 않는 generation/origin은 합성하지 않는다.

## 재현

기능 검증은 저장소에서 다음 명령으로 재현한다.

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j4
ctest --test-dir build --output-on-failure
```

실제 장치 실행에는 위 환경의 준비된 VM·입력 및 host control 모듈이 필요하다.
자동화는 [automation]({ART}/automation), host 의존성은 [manifest]({ART}/automation-manifest.json),
원래 계획은 [실험 계획](https://github.com/ohdh95/page-search/blob/{commit}/docs/IV-A_EXPERIMENT_PLAN.md)에 있다.
새 실행은 별도 run ID/출력 디렉터리와 검증된 host 준비를 사용해야 한다.
현재 raw 디렉터리를 재사용하여 측정을 덮어쓰지 않는다.

실제 수집 순서는 E0 3회 → CMM-H E1/W1/W4/E4 → LatePrepare E1 및
필요한 대조/변동 반복 → 소유 VM의 FEMU SSD 전환·BNF staging·검증 → SSD E1/W1/W4 및 변동 반복이다.
E4는 전체10k 순서를 유지하고0/4992/9984에서16query씩 별도 실행으로 기록한다.

```bash
# 인증 및 PFN/CPU/장치 준비가 끝난 해당 VM에만 연결
python3 -B scripts/iv_a_collect.py cmmh --session
# 자동 후속: iv_a_supplement.py, iv_a_ssd_followup.py
# 모든 필수 수집 후 (대형 입력 재해시 없이) 결과 재생성
python3 -B scripts/iv_a_report.py
python3 -B scripts/iv_a_prepare_publication.py
```

원자료: `{OUT}`. 후처리: `{DEST}`.
gate/실행 명령/장치 counter/CPU/PFN/실패 로그는 원자료에서 보존한다.
PDF/CSV/JSON은 [{ART}]({ART})에 게시했다. QPS·독립30k 표본·host/guest 보정 전 NAND–순수계산 중첩 주장은 하지 않는다.
선택 DEEP180M 및 cache-set conflict/origin attribution 실험은 수행하지 않았다.
'''
    (EXP/'README.md').write_text(readme)
    from zoneinfo import ZoneInfo
    date=datetime.datetime.now(ZoneInfo('Asia/Seoul')).strftime('%Y-%m-%d %H:%M %Z')
    line=f'**{date} IV-A 실제 장치 실험·분석·게시 완료:** 본 측정{validation["primary_runs"]}회, 별도 전체 순서 trace9회, 변동 확인{validation["diagnostic_repeats"]}회와 E0/E1을 검산했다. 느린 반복도 보존하고 추가 반복은 분리 보고했다. [방법](ispass_2027/07_page_search/iv_a_single_helper_20261129/README.md) · [결과](ispass_2027/07_page_search/iv_a_single_helper_20261129/RESULT.md) · [GitHub]({URL}).'
    for name in ['README.md','RESULT.md']:
        path=PAPER/name;text=path.read_text()
        text,n=re.subn(r'^\*\*2026-11-29 IV-A 실제 장치 실험 진행 중:.*$',lambda _:line,text,count=1,flags=re.M)
        assert n==1,'canonical root status marker missing'
        path.write_text(text)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--publish',action='store_true');args=parser.parse_args()
    os.sched_setaffinity(0,{24});os.environ['OPENBLAS_NUM_THREADS']='1'
    path=OUT/'finalization-status.json'
    assert not path.exists(),'a finalizer already has recorded state; inspect before resuming'
    state=dict(status='waiting_for_collection',controller_pid=os.getpid(),publish_authorized=args.publish)
    save(path,state)
    def phase(name):state['status']=name;save(path,state);print(name,flush=True)
    try:
        while True:
            for name in ['cmmh-collection.json','supplement-followup.json','ssd-followup.json']:
                value=json.loads((OUT/name).read_text())
                if value['status']=='stopped':raise RuntimeError('predecessor stopped: '+name)
                pid=value.get('controller_pid')
                if value['status'] not in ['collection_complete','complete','all_required_collection_complete'] and pid:
                    proc=Path('/proc')/str(pid)
                    assert proc.exists() and (proc/'stat').read_text().split(') ',1)[1].split()[0]!='Z',name+' controller disappeared'
            if value['status']=='all_required_collection_complete':break
            time.sleep(10)
        time.sleep(3)  # Let the preceding controller release its sole QMP connection.
        phase('reviewing_ssd_variability');checks=variance_plan('ssd')
        if checks:
            phase('collecting_ssd_variability')
            run_script('iv_a_collect.py','ssd-variance-session.log',['ssd','--session','--variance-checks'])
            assert json.loads((OUT/'ssd-variance-collection.json').read_text())['status']=='collection_complete'
        phase('analyzing');run_script('iv_a_report.py','final-report.log')
        validation=json.loads((DEST/'validation.json').read_text())
        assert validation['status']=='PASS' and validation['required_matrix_complete']
        # No shared source changes may enter this publication implicitly.
        assert git('rev-parse','--short=7','HEAD')=='bc35203'
        assert git('status','--porcelain')=='','repository changed; retain results for review'
        phase('preparing_publication');run_script('iv_a_prepare_publication.py','publication-preparation.log')
        import pymupdf as fitz
        figures=[]
        for figure in sorted((DEST/'figures').glob('*.pdf')):
            with fitz.open(figure) as document:
                assert len(document)==1
                page=document[0];assert len(page.get_text().strip())>30
                bounds=fitz.Rect(page.rect);bounds.x0-=1;bounds.y0-=1;bounds.x1+=1;bounds.y1+=1
                for block in page.get_text('blocks'):
                    assert bounds.contains(fitz.Rect(block[:4])),(figure.name,block[:4])
                pixmap=page.get_pixmap(matrix=fitz.Matrix(1,1),alpha=False)
                assert len(set(pixmap.samples))>16,'empty figure'
                figures.append(dict(file=figure.name,pages=1,text_within_page=True,rendered=True,sha256=hashlib.sha256(figure.read_bytes()).hexdigest()))
        save(DEST/'figure-validation.json',dict(status='PASS',figures=figures))
        shutil.copy2(DEST/'figure-validation.json',REPO/ART/'figure-validation.json')
        result=(REPO/'result.md').read_text();assert 'TBD' not in result
        for target in re.findall(r'\]\(([^)]+)\)',result):
            if '://' not in target and not target.startswith('#'):assert (REPO/target).exists(),target
        assert len(list((DEST/'figures').glob('*.pdf')))==4
        check_publication_whitespace()
        if not args.publish:
            phase('prepared_not_pushed');return
        phase('closing_completed_vm')
        vm=attach('ssd')
        try:
            active=json.loads(remote(['python3','-c',"import pathlib,json; print(json.dumps([p.name for p in pathlib.Path('/proc').iterdir() if p.name.isdigit() and (p/'comm').exists() and (p/'comm').read_text().strip() in ('page_search','page_prepare_microbench')]))"]))
            assert active==[],active
            vm.close()
        finally:
            with contextlib.suppress(Exception):vm.q.close()
        phase('committing')
        allowed=['README.md','result.md','docs/VALIDATION.md','docs/IV-A_EXPERIMENT_PLAN.md',str(ART)]
        changes=git('status','--porcelain','--untracked-files=all').splitlines()
        assert all(any(line[3:]==p or line[3:].startswith(p+'/') for p in allowed) for line in changes),changes
        git('add','--',*allowed);check_publication_whitespace(cached=True)
        git('commit','-m','Report IV-A CMM-H and SSD Page Search experiments with reproducible evidence')
        commit=git('rev-parse','HEAD');state['commit']=commit;phase('pushing')
        assert git('remote','get-url','origin')=='git@github.com:ohdh95/page-search.git'
        assert git('branch','--show-current')=='main'
        for attempt in range(3):
            try:git('push','origin','HEAD:main');break
            except subprocess.CalledProcessError:
                if attempt==2:raise
                time.sleep(10)
        assert git('ls-remote','origin','refs/heads/main').split()[0]==commit
        assert git('status','--porcelain')==''
        publication=dict(status='pushed_and_verified',repository='ohdh95/page-search',branch='main',commit=commit,
            result_url=URL,result_sha256=hashlib.sha256((REPO/'result.md').read_bytes()).hexdigest())
        save(OUT/'publication.json',publication)
        phase('updating_canonical_documents');documents(commit,validation)
        phase('notifying_completion')
        message='[IV-A Page Search 완료] BIGANN360M BNF의 CMM-H/SSD 필수 측정, 변동 확인 추가 반복, 결과 검산·문서화 및 GitHub 게시를 완료했습니다. 느린 반복도 보존하고 추가 반복은 분리 보고했습니다. 결과: '+URL+' run=iv-a-20261129-a1'
        delivered=NOTICE(OUT,'experiment-completed',message)
        state.update(status='complete' if delivered else 'published_notification_unconfirmed',slack_delivery_confirmed=delivered,validation=validation,publication=publication)
        save(path,state)
    except BaseException as exc:
        state.update(status='stopped',error_type=type(exc).__name__,error=repr(exc));save(path,state)
        NOTICE(OUT,'finalization-stopped-'+str(int(time.time())),
            '[IV-A 후속 처리 중단] '+type(exc).__name__+' 오류로 추가 확인/결과 정리/게시를 멈췄습니다. 원자료와 진행 상태를 보존했으며 전체 완료가 아닙니다. run=iv-a-20261129-a1')
        raise

if __name__=='__main__':main()
