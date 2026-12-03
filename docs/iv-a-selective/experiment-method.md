# IV-A Selective Page Search 실험 방법

[결과와 원본 다운로드](../../artifacts/iv-a-selective-2026-12-03/README.md) ·
[오류 해결 기록](troubleshooting.md)

## 입력과 고정 조건

| 항목 | 값 |
|---|---|
| 데이터 | BIGANN360M identity, uint8 × 128, R≤31, host PQ 32 chunks |
| 그래프 | DiskANN 원본 벡터, 레코드 256 B, 4 KiB 페이지당 16개, 92,160,004,096 B |
| 쿼리 및 정답 | 공개 BIGANN 10,000개 원래 순서, 360M 전체에 대한 exact L2 Top-100 |
| 검색 | `late-load`, T=1, H=0, W=4, K=10, Next-N=0 |
| 장치 | Cylon V2, 96 GiB, 4 KiB, 8 채널 × 8 LUN, 모델 NAND read 40 μs |
| 장치 캐시 | FIFO, 4,915 MiB, 16-way. CMM-H NUMA node에 그래프 배치 |

실험에서는 기존 BIGANN360M 입력의 로컬 행 순서와 기존 identity 그래프를 사용했습니다.
원래 1B에서 360M을 추린 내역은 보존된 기록에서 확인할 수 없었습니다. 정확한 재현에는
[입력 SHA-256 목록](../../artifacts/iv-a-selective-2026-12-03/provenance.json)과 일치하는
입력이 필요합니다. 기존 인덱스의 원본 빌드 전체 설정은 확인된 범위만 기록했습니다.
정답은 `DiskANN_CMMH` 스냅샷에서 exhaustive squared L2로 계산했습니다.
[공개 쿼리](https://dl.fbaipublicfiles.com/billion-scale-ann-benchmarks/bigann/query.public.10K.u8bin) ·
[DiskANN 빌더 소스](https://github.com/ohdh95/cmm_h_ANNS/tree/913eba84b0304523bfdbd2c7aef66e7cb9931af5/variants/bigann-sync/source)

## 검색 프로그램과 장치 빌드

`page-search`의 측정 기준 커밋은 `68e116ffc5874bf9d59d4c3570fc7e6325d76d78`입니다.
실제 측정에 사용한 portable controller, 입력 validator, Cylon probe 변경은
[portable-controller.patch](reproduction/portable-controller.patch)에 보존했습니다. 현재 저장소에서
패치의 절대 경로를 잡은 뒤 별도 작업 트리에서 빌드합니다.

```bash
patch_file="$PWD/docs/iv-a-selective/reproduction/portable-controller.patch"
git worktree add --detach ../page-search-iv-a 68e116ffc5874bf9d59d4c3570fc7e6325d76d78
cd ../page-search-iv-a
git apply --check "$patch_file"
git apply "$patch_file"
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j4
ctest --test-dir build --output-on-failure
sha256sum build/page_search build/page_cylon_probe
```

Cylon은 [V2 스냅샷 `53ab65e`](https://github.com/ohdh95/cmm_h_ANNS/tree/53ab65ec815473d75ad79a73192c667186997322/nextn-4f6fbc42)의
`nextn-4f6fbc42/source/CylonFEMU`를 사용했습니다. 기존
[trace 패치와 세 소스 파일](../../artifacts/iv-a-20261129-a1/device-source/ispass03-v2)을
해당 스냅샷에 복원하고, FEMU 소스 루트에 [cylon-runas.patch](reproduction/cylon-runas.patch)를
적용해 QEMU를 빌드했습니다. 호스트는 [dualslot 수정 커널 `c789257`](https://github.com/ohdh95/cmm_h_ANNS/tree/c7892579bcfe438d583a3b26ec946b82fc248659)의
`6.4.6-cylon-dualslot-fix`, 게스트는 Linux 6.12.7에
[guest-cxl-cel.patch](reproduction/guest-cxl-cel.patch)를 적용한 빌드입니다.
장치 소스 및 측정 바이너리의 체크섬은 [재현 정보](../../artifacts/iv-a-selective-2026-12-03/provenance.json)에 있습니다.

준비된 전용 호스트에서 96 GiB 물리 영역이 일반 RAM과 겹치지 않는지 확인합니다.
`configs/portable-cmmh-360m.example.json`의 경로, 호스트 CPU 풀, 예약 범위, SSH 항목을
새 환경으로 설정합니다. read-only 9p 공유에 입력과 게스트 바이너리를 배치한 다음
아래와 같이 전용 SSH 키와 시작 스크립트를 준비합니다. `INPUT_ORIGIN`에는 원본 추출 규칙,
쿼리 순서, 그래프와 정답 빌더 provenance를 기록합니다. 새 경로는 환경에 맞게 지정합니다.

```bash
export PYTHONPATH="$PWD/scripts"
python3 scripts/validate_selective_inputs.py --base "$BASE_VECTOR_FILE" \
  --query "$QUERY_FILE" --prefix "$INDEX_PREFIX" --gt "$GT_FILE" \
  --provenance "$INPUT_ORIGIN" --output "$INPUT_PROVENANCE"
python3 -m portable_cylon.prepare_guest --output "$SEED_DIR" \
  --genisoimage genisoimage --port 22290
python3 -m portable_cylon.runas prepare --config "$VM_CONFIG" --runtime "$RUNTIME"
```

`VM_CONFIG`에는 생성한 seed ISO와 SSH 정보를 반영합니다. 관리자가 생성된 시작
스크립트를 실행한 뒤 `portable_cylon.runas attach --config "$VM_CONFIG" --runtime "$RUNTIME"`로
CPU, 장치, 게스트 부팅과 마운트를 확인합니다. 정상 측정 중 QEMU는 실험 계정으로 실행됩니다.

## 계획 생성과 실행

`BASE_CONFIG`는 입력 provenance 검증 및 VM 연결을 통과한 뒤
`python3 -m portable_cylon.config`가 생성한 구성입니다. `RUN_ROOT`는 새 호스트 출력 폴더,
`GUEST_RESULTS`는 준비된 게스트 내 출력 상위 경로, `APP_SHA`는 게스트 검색 바이너리의
SHA-256입니다. 실행마다 새 호스트 출력과 새 `guest_output`을 사용합니다.

```bash
export PYTHONPATH="$PWD/scripts"
python3 scripts/make_selective_config.py --base "$BASE_CONFIG" \
  --output "$RUN_ROOT/pilot-config.json" --guest-output "$GUEST_RESULTS/pilot" \
  --binary-sha256 "$APP_SHA" --dataset bigann --L 300 --W 4 \
  --repetitions 1 --original-sigma 0 1

python3 scripts/run_native_iv_a.py --config "$RUN_ROOT/pilot-config.json" \
  --phase performance --output "$RUN_ROOT/pilot-plan"
python3 scripts/run_native_iv_a.py --config "$RUN_ROOT/pilot-config.json" \
  --phase performance --output "$RUN_ROOT/pilot" --execute
```

실행 순서는 다음과 같습니다.

1. **장치 확인과 32-query 스모크.** 소규모 demand probe에서 초기 cold read 2회 및 cache/EPT
   초기화 뒤 1회를 검증합니다. 파일럿과 같은 9개 조건의 구성에 새 `guest_output`을 지정하고
   위 runner를 `--phase smoke`로 실행합니다. NAND trace와 카운터를 맞추고 Beam과 `k=0`의
   Top-K와 논리 이벤트 순서를 확인합니다.
2. **10k 파일럿.** Beam, Original `σ=0, 1`, Selective `k=0, 1, 2, 4, 8, 15`를 각각 1회
   실행합니다. `k=0`은 Beam 동등성 검증 조건입니다.
3. **10k 스윕.** 파일럿의 Recall, 추정 그래프 접근량, NAND 읽기의 trade-off를 보고 Beam,
   Original `σ=1`, Selective `k=1, 8, 15`를 고릅니다. 해당 다섯 조건으로 구성의 `cases`를
   제한하고 `L` 배열을 `[50, 100, 150, 200, 300, 400]`, `repetitions`를 `1`로 설정합니다.
   이번 관측점은 재시작 전 24개와 재시작 후 6개에서 얻었습니다.
4. **10k 반복.** 관측한 공통 Recall 범위에서 95% 이상인 실제 측정점 중 기준에 가장 가까운
   `L`을 정책별로 선택했습니다. 다섯 정책 모두 `L=300`이어서 `L=[300]`, `repetitions=3`인
   별도 세션으로 15개 조건을 실행했습니다. 명시된 순서를 포함한 실제 계획은 각 원본
   압축 파일의 `manifest.json`에 있습니다.

한 retained session에서 CMM-H 그래프는 첫 조건에 한 번 적재하고 모든 조건에 재사용합니다.
호스트 DRAM의 PQ 인덱스 등 검색 상태는 조건마다 초기화합니다. 각 조건의 READY 이후
NUMA/PFN 배치와 정상 지연 설정을 확인하고, Cylon 장치 캐시·EPT와 NAND 카운터를 초기화한
뒤 GO부터 10,000개 쿼리를 연속 처리합니다. `SEARCH_MEASURED`에서 카운터를 읽고 SAVE에서
결과 파일을 저장합니다. 스윕·파일럿·반복은 상세 trace를 끈 상태로 실행했습니다.

## 집계와 읽는 법

Release의 원본을 풀고 아래 도구로 완료된 파일럿, 스윕 재개 부분 또는 반복 세션을 다시
집계할 수 있습니다. `repeat`는 `repeat-raw.tar.gz` 내부 경로입니다.

```bash
python3 scripts/report_selective.py --input /path/to/unpacked/repeat \
  --output /path/to/new-repeat-report --recall 90 95
```

스윕 CSV는 재시작 전후의 완료 목록에 포함된 각 `runs/<조건>/summary.json`에서 실제
관측점을 추출한 것입니다. `session` 열로 출처를 추적하며, 중단된 부분 조건은 집계에서
제외했습니다. 반복 평균과 표준편차는 조건별 3회 실행값에서 구했습니다.
동일 Recall 비교는 실제 관측점 및 기준 이상인 조건으로 수행했습니다.

NAND 읽기는 Cylon의 장치 모델에서 카운트합니다. 추정 그래프 접근량은 쿼리별 고유
그래프 캐시라인 수에 64 B를 곱한 값입니다. 실제 CXL wire traffic 측정에는 별도 계측이
필요합니다. latency는 그래프 접근 계측의 비용을 포함한 진단값이며, 최초 그래프 적재와
조건별 준비 시간은 검색 지연의 측정 구간 밖에 있습니다.
