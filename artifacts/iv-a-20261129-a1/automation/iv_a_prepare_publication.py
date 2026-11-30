#!/usr/bin/env python3
"""Prepare a reviewable result commit; never push or send a completion notice."""
from pathlib import Path
import json,hashlib,shutil,subprocess,os,tempfile
from iv_a_device import ROOT,OUT,save
from iv_a_report import DEST

REPO=ROOT/'page-search';ART=REPO/'artifacts/iv-a-20261129-a1'

def copy(source,target):
    target.parent.mkdir(parents=True,exist_ok=True)
    # Some provenance records are sealed read-only. Preserve their permissions
    # and replace our destination atomically when refreshing a prepared bundle.
    fd,name=tempfile.mkstemp(prefix='.'+target.name+'.',dir=target.parent);os.close(fd)
    temporary=Path(name)
    try:
        shutil.copy2(source,temporary);os.replace(temporary,target)
    finally:
        if temporary.exists():temporary.unlink()

def main():
    os.sched_setaffinity(0,{24})
    v=json.loads((DEST/'validation.json').read_text());assert v['status']=='PASS' and v['required_matrix_complete']
    assert json.loads((OUT/'cmmh-collection.json').read_text())['status']=='collection_complete'
    assert json.loads((OUT/'ssd-collection.json').read_text())['status']=='collection_complete'
    ART.mkdir(parents=True,exist_ok=True)
    for source in DEST.iterdir():
        if source.is_file() and source.suffix in ['.csv','.json']:copy(source,ART/source.name)
    for source in (DEST/'figures').glob('*.pdf'):copy(source,ART/'figures'/source.name)
    copy(DEST/'result.md',REPO/'result.md')
    for name in ['build-freeze.json','build-freeze-standalone.json','input-provenance.json','algorithm-source-equivalence.json',
                 'source-provenance.json','host-environment.json','historical-stage-seal.json','ssd-historical-build.json','session-freeze-tests.log',
                 'cmmh-plan.json','ssd-plan.json','w4-control-decision.json','supplemental-plan-decision.json','cmmh-supplemental-plan.json',
                 'variance-check-plan.json','variability-review.json','helperwait-r3-variability-analysis.json',
                 'ssd-variance-check-plan.json','ssd-variability-review.json','diagnostic-controller-change.json']:
        copy(OUT/name,ART/'environment'/name)
    if (OUT/'publication-parser-fix.json').exists():
        copy(OUT/'publication-parser-fix.json',ART/'environment/publication-parser-fix.json')
    for runtime in (OUT/'runtime').iterdir():
        if not (runtime/'guest-ready.json').exists():continue
        for name in ['launch.json','pinning.json','guest-ready.json','namespace-attestation.json','staging-validation.json','filefrag.txt','normal-timing.json']:
            if (runtime/name).exists():copy(runtime/name,ART/'environment'/runtime.name/name)
    for source in (OUT/'source-snapshot').rglob('*'):
        if source.is_file() and source.suffix in ['.patch','.c','.h'] or source.is_file() and source.name=='meson.build':
            copy(source,ART/'device-source'/source.relative_to(OUT/'source-snapshot'))
        elif source.is_file() and source.suffix=='.py':
            copy(source,ART/'automation/initial-snapshot'/source.relative_to(OUT/'source-snapshot'))
    scripts=list((ROOT/'scripts').glob('iv_a*.py'))+[ROOT/'scripts/prepare-iv-a-vm.py']
    for source in scripts:copy(source,ART/'automation'/source.name)
    copy(ROOT/'IV-A_Page_Search_Experiment_and_Results_Plan.md',REPO/'docs/IV-A_EXPERIMENT_PLAN.md')
    # Preserve every measured raw file locally; publish a compact integrity manifest.
    manifest=[]
    for directory in [OUT/'e0',OUT/'runs']:
        for source in sorted(directory.rglob('*')):
            if not source.is_file() or source.suffix not in ['.json','.jsonl','.csv','.bin']:continue
            h=hashlib.sha256()
            with source.open('rb') as f:
                for b in iter(lambda:f.read(1<<20),b''):h.update(b)
            manifest.append(dict(path=str(source.relative_to(OUT)),bytes=source.stat().st_size,sha256=h.hexdigest()))
    save(ART/'raw-manifest.json',dict(root=str(OUT),files=manifest,large_inputs_included=False))
    automation={str(p.relative_to(ART)):hashlib.sha256(p.read_bytes()).hexdigest() for p in (ART/'automation').glob('*.py')}
    save(ART/'automation-manifest.json',dict(files=automation,scope='Exact local experiment controllers; require original host Cylon/SSH utility modules and prepared data/VM. No credentials included.',
        dependency_paths=['scripts/run-page-pipeline-retained.py','scripts/run-ispass36-common.py','scripts/ispass01-control.py','scripts/paper06-control.py','scripts/paper06-stream.py','scripts/ispass03-thread-cpu.py','scripts/analyze-ispass03-host.py','scripts/experiment-host-health.py','scripts/ispass07-notifications.py']))
    readme=REPO/'README.md';text=readme.read_text()
    marker='<!-- iv-a-device-results -->'
    if marker not in text:
        i=text.index('\n');text=text[:i+1]+'\n'+marker+'\n실제 BIGANN360M BNF 장치 실험과 대조군 결과는 [result.md](result.md)에 있습니다. E0·실제 인덱스 동등성·10k 반복 성능과 별도 trace를 검산했습니다.\n'+text[i+1:]
    text=text.replace('현재 검증 범위: 호스트 RAM에서 기능·동시성 검증 완료. 실제 CMM-H E0 NAND 검증과\n','최초 구현 검증 범위(과거 기록): 호스트 RAM에서 기능·동시성 검증 완료. 당시 실제 CMM-H E0 NAND 검증과\n')
    readme.write_text(text)
    path=REPO/'docs/VALIDATION.md';text=path.read_text()
    text=text.replace('**Implementation and host-RAM validation passed. Actual CMM-H NAND/latency experiments have not been run for these modes.**',
        '**Initial implementation record below; actual-device E0, real-index equivalence and repeated performance results are now in [result.md](../result.md). The measured build passed CTest 10/10, including AIO short-read validation and retained-backing equivalence. Optional LUN/cache-conflict tests, origin attribution and host/guest clock calibration remain unperformed.**')
    path.write_text(text)
    # Deliberately inspect publication data, excluding credential files entirely.
    for source in ART.rglob('*'):
        if source.is_file() and source.suffix in ['.py','.json','.md','.patch','.txt','.log']:
            raw=source.read_text(errors='replace')
            assert ('hooks.slack.com'+'/services/') not in raw,'webhook must not be published'
            import re
            assert not re.search(r'xox[baprs]-[A-Za-z0-9-]{20,}',raw),'Slack credential must not be published'
    save(OUT/'publication-preparation.json',dict(status='prepared_not_pushed',repository=str(REPO),artifacts=str(ART),validated_primary_runs=v['primary_runs'],completion_notice_sent=False))
    print('PUBLICATION_PREPARED',REPO/'result.md',flush=True)

if __name__=='__main__':main()
