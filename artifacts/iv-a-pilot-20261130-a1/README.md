# IV-A 최소 가설 검증 — 재현

Run `iv-a-pilot-20261130-a1`. 요청 문서 [IV-A Minimum Hypothesis Test](experiment-plan.md)에 따라 새6조건을 각10,000쿼리1회 실행했다. [결과](RESULT.md). 기존 성능/trace 관측값은 재사용하지 않았다.

BIGANN360M Starling BNF, uint8/128/R31/256B/PQ32, L300/W4/K10/σ1/T1. NAND4KiB/40µs/8ch×8LUN, Next-N0. CMM-H는96GiB, DRAM96GiB, 4915MiB 16-way FIFO, FTL bypass OFF. SSD는 FEMU NVMe/O_DIRECT/Linux AIO, 장치 data cache 및 host FIFO OFF. Main vCPU0와 H4 vCPU1–4를 host 물리 코어2–6으로 고정하고 FTL/poller와 분리했다. Cell별 cold/zero 시작이며 query stream 중 reset하지 않았다. Guest/native 상세 trace는 모두 OFF다.

실행 순서는 CMM-H late-prepare→sync-load→parallel-load→parallel-prefetch, VM종료 후 SSD sync→async다. CMM-H4조건은 하나의 backing 주소/generation/PFN샘플을 유지했다. Native Controller는 [33492d1](https://github.com/ohdh95/page-search/commit/33492d1493370f03e6e40b1296cff0a8614ae1b2), binary SHA256 `644190fae83fb1882e9163cae53e9ffb6428228e3a64fea2d6879f53ae02189b`. 검색 binary는 앞선 build-native를 재빌드 없이 사용했으며 embedded source_revision은 `1d15b22-dirty`다. Pinned33492d1의 검색 소스는 이 빌드와 동일하고 실제 source/binary hash로 식별한다. 검색 코드·장치 binary는 바꾸지 않았다. 실제 device source/patch/binary, launch, CPU/NUMA/PFN 및 input provenance는 session/environment 기록에 있다.

`automation/`은 이번 새 output/runtime/guest 경로로 복사한 bootstrap, 실행 orchestration 및 n=1 후처리다. 같은 연구서버의 준비된 환경과 전용 tmux를 전제로 한다. 기존 연구서버 제어 모듈은 SHA로 검증하는 외부 의존성이다. 원래 날짜의 실행 경로는 증거이며 완료된 경로를 재사용하지 않는다. 새 cohort/path로 복사하고 기존 source/binary/dependency 조건을 확인한 후 준비된 ordinary-user tmux에서 `run_pilot.py`를 실행한다. 필요한 sudo는 이 VM의 CPU pinning으로 제한했으며 인증을 자동 갱신하지 않았다. 두 VM은 완료 후 정상 종료했다.

Pinned `scripts/run_native_iv_a.py --phase performance --execute`를 backend별로 호출한다. 각 config의 repetitions=1, query_count=10000이고 `plans/`에는 SSD2/CMM-H4 cell dry-run 결과가 있다. 후처리는 `python3 automation/analyze_pilot.py --raw <새raw경로> --output <새processed경로>`이다. 기존3회 전용 `report_native_iv_a.py`의 조건은 변경하지 않는다.

GitHub에 보존한 `*_queries.csv.gz`, Top-K `*.bin.gz`, guest log는 원본을 gzip으로 압축한 것이다. `gzip -dc FILE.gz > FILE`로 복원한다. [원본 SHA manifest](raw-files-sha256.json), `summary.json`, native raw counter/window/zero, gates, metadata, placement, source hashes로 검산한다. 전체 controller 소스 snapshot과 부팅/staging 원본 로그는 `/home/ohdh95/graduate_work/results/raw/IV-A-PageSearch/iv-a-pilot-20261130-a1`에 보존했다. 대형 graph/OS hash를 새로 읽지 않았다.

본 성능은 구성당 n=1이므로 반복SD는null/빈칸이며 오차막대가 없다. 평균은 한 실행 안10k query의 평균이다. Remaining에는memory stall이 포함된다. LatePrepare의 늦은준비는 공통wait구간에 기록되어 wait열에 포함된다. Preparation+wait는 노출된비용이며 순수NAND시간이 아니다. Helper CPU는 guest thread CPU이며 물리host CPU나 순수계산시간으로 해석하지 않는다.
