# IV-A Selective Page Search 오류와 해결 기록

[실험 방법](experiment-method.md) · [측정 결과](../../artifacts/iv-a-selective-2026-12-03/README.md)

## QEMU 시작과 CXL 장치 확인

| 증상 | 확인한 원인 | 해결과 재검증 |
|---|---|---|
| 초기 VM에서 cloud-init 디스크를 추가할 때 PCI 장치 연결에 실패 | cloud-init virtio-blk 디스크의 bus가 암시적으로 결정됨 | cloud-init 디스크를 `bus=pcie.0`에 명시적으로 연결했습니다. 새 VM의 QMP, SSH, 9p 마운트, 플랫폼 CXL 장치를 확인했습니다. |
| 게스트에서 CXL endpoint가 연결되지 않거나 CXL 메모리 NUMA node를 볼 수 없음 | 기본 게스트 커널에서 필요한 경로가 준비되지 않았고, 일부 재부팅 경로에서는 장치 CEL에 중복 명령 항목이 있었습니다. | Linux 6.12.7 게스트 커널에 CEL 중복 항목 처리 패치를 적용했습니다. CXL region, dax의 `kmem` 연결, CPU가 없는 CMM-H NUMA node, 메모리 online 상태를 검사했습니다. |
| 96 GiB VM의 초기 NAND probe가 `invalid guest label storage size`로 실패 | CXL IDENTIFY의 32비트 label storage 크기가 96 GiB에서 0으로 잘렸습니다. | 실제 emulated backing에서 동작을 검증한 하위 4 KiB 안에서만 label 명령을 사용했습니다. 스모크 전과 재시작 후 probe에서 초기 cold read 2회, cache/EPT clear 뒤 1회와 대응 NAND trace를 확인했습니다. |

## 스윕 중단과 남은 조건 재개

원래 스윕에서는 30개 중 24개의 결과가 저장됐고, `L=300, k=15`를 측정하는 중 QEMU가
`SIGHUP`으로 종료됐습니다. 원래 실행 로그에는 `terminating on signal 1`이 남아 있습니다.
중단 당시 상태 파일의 `RUNNING` 표시는 업데이트되지 않았으며, 완료 여부는 저장된 각 조건의
`summary.json`과 완료 목록으로 확인했습니다.

1. 이전 VM의 로그와 프로세스·부팅 정보를 보관했습니다. 광역 프로세스 종료나 기존 결과
   덮어쓰기를 피하기 위해 실행 중인 VM과 제어 소켓의 상태를 확인한 뒤 재시작했습니다.
2. 관리자가 `systemd-run`으로 VM 시작 스크립트를 실행해 서비스 생명주기를 터미널과
   분리했습니다. 시작 스크립트가 복구 후 사용 중인 cloud-init ISO를 초기 이미지의
   체크섬과 비교해 첫 재시작을 거부했습니다. 이전 실험이 남긴 복구 ISO SHA-256과
   실제 파일을 대조해 일치하는 값을 반영했으며, QEMU·기본 이미지·ISO 체크섬을 재검증했습니다.
3. 새 VM은 게스트 기본 커널로 처음 부팅했습니다. 기존 설치 이미지의 SHA-256을 확인한
   뒤 복구용 6.12.7 커널로 부팅했습니다. 이전 VM의 `launch.json`, `pinning.json`,
   `guest.json`은 별도로 보관하고 새 PID·부팅 ID·핀 고정 정보로 증거를 다시 생성했습니다.
4. 재개 전에 CXL region 및 small NAND probe를 다시 통과시켰습니다. 완료된 24개는
   보관하고 `L=300, k=15` 및 `L=400`의 다섯 조건을 별도의 retained session에서 처음부터
   실행했습니다. 재시작 전후의 PFN 표본은 달랐으므로 스윕 표와 그래프에 세션 출처를 표시했습니다.

마지막으로 대표 조건 5개의 3회 반복을 한 새 세션에서 진행했습니다. 반복 결과의 Top-K
바이너리 해시, Recall, 추정 그래프 접근량을 앞선 측정과 대조했습니다. 비교 결과는
[대표 조건 반복 측정](../../artifacts/iv-a-selective-2026-12-03/README.md#대표-조건-반복-측정)에 있습니다.
