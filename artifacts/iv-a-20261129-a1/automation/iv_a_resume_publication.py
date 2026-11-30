#!/usr/bin/env python3
"""Resume the inspected porcelain-parser failure; never re-run measurements."""
import iv_a_finalize as F
import os,json,hashlib,re,shutil
from pathlib import Path
import pymupdf as fitz

def main():
    os.sched_setaffinity(0,{24})
    old=json.loads((F.OUT/'finalization-status.json').read_text())
    assert old['status']=='stopped' and old['error_type'] in ['AssertionError','CalledProcessError']
    if old['error_type']=='CalledProcessError':
        assert "'git', 'diff', '--cached', '--check'" in old['error']
    assert (F.OUT/'publication-recovery/original-failure.json').exists()
    assert not (F.OUT/'publication.json').exists()
    assert F.git('rev-parse','--short=7','HEAD')=='bc35203'
    for name in ['cmmh-collection.json','cmmh-supplemental-collection.json','ssd-collection.json']:
        assert json.loads((F.OUT/name).read_text())['status']=='collection_complete'
    for name in ['iv-a-cmmh-40-a2','iv-a-ssd-40-a1']:
        assert json.loads((F.OUT/'runtime'/name/'closed.json').read_text())['clean']
    validation=json.loads((F.DEST/'validation.json').read_text())
    assert validation['status']=='PASS' and validation['required_matrix_complete']
    assert (validation['primary_runs'],validation['diagnostic_repeats'],validation['traced_full_stream_runs'])==(27,6,9)
    figures=[]
    for source in sorted((F.DEST/'figures').glob('*.pdf')):
        with fitz.open(source) as d:
            assert len(d)==1 and len(d[0].get_text())>30
            bounds=fitz.Rect(d[0].rect);bounds.x0-=1;bounds.y0-=1;bounds.x1+=1;bounds.y1+=1
            assert all(bounds.contains(fitz.Rect(b[:4])) for b in d[0].get_text('blocks'))
            assert len(set(d[0].get_pixmap(alpha=False).samples))>16
        figures.append(dict(file=source.name,pages=1,text_within_page=True,rendered=True,sha256=hashlib.sha256(source.read_bytes()).hexdigest()))
    assert len(figures)==4
    F.save(F.DEST/'figure-validation.json',dict(status='PASS',figures=figures,visual_review='Four rendered figures inspected on 2026-11-30; labels, legends and variability bars readable'))
    attempt=1
    while (F.OUT/f'publication-preparation-resume-a{attempt}.log').exists():attempt+=1
    F.run_script('iv_a_prepare_publication.py',f'publication-preparation-resume-a{attempt}.log')
    allowed=['README.md','result.md','docs/VALIDATION.md','docs/IV-A_EXPERIMENT_PLAN.md',str(F.ART)]
    changes=F.git('status','--porcelain','--untracked-files=all').splitlines()
    assert all(len(line)>3 and line[2]==' ' and any(line[3:]==p or line[3:].startswith(p+'/') for p in allowed) for line in changes)
    for target in re.findall(r'\]\(([^)]+)\)',(F.REPO/'result.md').read_text()):
        if '://' not in target and not target.startswith('#'):assert (F.REPO/target).exists(),target
    F.check_publication_whitespace()
    assert F.git('remote','get-url','origin')=='git@github.com:ohdh95/page-search.git'
    assert F.git('branch','--show-current')=='main'
    state=dict(status='resuming_publication',controller_pid=os.getpid(),publish_authorized=True,recovery='publication-recovery/original-failure.json',measurement_rerun=False)
    F.save(F.OUT/'finalization-status.json',state)
    try:
        F.git('add','--',*allowed);F.check_publication_whitespace(cached=True)
        F.git('commit','-m','Report IV-A CMM-H and SSD Page Search experiments with reproducible evidence')
        commit=F.git('rev-parse','HEAD');state.update(status='pushing',commit=commit);F.save(F.OUT/'finalization-status.json',state)
        F.git('push','origin','HEAD:main')
        assert F.git('ls-remote','origin','refs/heads/main').split()[0]==commit
        assert F.git('status','--porcelain')==''
        publication=dict(status='pushed_and_verified',repository='ohdh95/page-search',branch='main',commit=commit,result_url=F.URL,result_sha256=hashlib.sha256((F.REPO/'result.md').read_bytes()).hexdigest())
        F.save(F.OUT/'publication.json',publication)
        F.documents(commit,validation)
        state.update(status='published_waiting_for_notification',publication=publication,validation=validation)
        F.save(F.OUT/'finalization-status.json',state)
        print(json.dumps(publication),flush=True)
    except BaseException as exc:
        state.update(status='stopped',error_type=type(exc).__name__,error=repr(exc));F.save(F.OUT/'finalization-status.json',state)
        raise

if __name__=='__main__':main()
