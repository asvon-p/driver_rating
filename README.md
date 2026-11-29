# Driver Rating

방문자가 사진 묶음을 오래된 관찰부터 정렬하면 모델 A·B가 같은 사진을 분류한다. 사진별 안전점수와 근거, 최근 관찰을 더 반영하는 EMA, 모델별 Grad-CAM을 비교하고 발표용 사례를 다시 열 수 있다.

## 새 PC에서 준비할 것

이 안내는 **Windows 64비트 · PowerShell · Python 3.12** 기준이다. 실행 순서는 **복제 → 가상환경과 라이브러리 설치 → 체크포인트 10개 배치 → 로컬 확인 → 필요하면 공개 시연**이다.

| 항목 | 준비 방법 |
| --- | --- |
| Git | 저장소 복제에 사용한다. |
| Miniconda 또는 Anaconda | `driver_rating` 환경을 만들거나 기존 환경을 활성화한다. |
| 모델 가중치 | 팀에서 A·B 체크포인트를 각각 5개씩 별도로 받아야 한다. GitHub에는 포함되지 않는다. |
| 인터넷 연결 | Python 라이브러리 설치와 첫 실행 시 PostgreSQL 자동 다운로드에 필요하다. |
| Tailscale | 공개 시연을 여는 호스트 PC에만 필요하다. 로컬 실행과 학교 PC에서의 웹 접속에는 필요하지 않다. |

실행에는 별도 Node.js 빌드나 PostgreSQL 수동 설치가 필요하지 않다. Windows에서 첫 실행하면 PostgreSQL을 프로젝트의 `.runtime` 안에 내려받아 설치하고 DB·비밀번호·테이블을 자동으로 만든다. 기본 포트는 웹 `8017`, 로컬 DB `15432`다. 저장된 결과와 체크포인트는 GitHub에서 복원되지 않는다.

## 가상환경 준비

### 1. 저장소 복제와 PowerShell 준비

PowerShell에서 원하는 설치 상위 폴더로 이동한 뒤 실행한다. 일반 실행은 기본 `main`을, 팀 개발은 `develop`을 사용한다.

```powershell
git clone https://github.com/asvon-p/driver_rating.git
Set-Location driver_rating
# 팀 개발을 할 때만 실행
git switch develop
```

이후 명령은 `README.md`와 `start.ps1`이 있는 **복제한 driver_rating 폴더**에서 실행한다. 다른 사람의 `C:\Users\user\...` 경로를 그대로 사용할 필요가 없다.

PowerShell에서 `conda`를 찾지 못하거나 활성화 전에 초기화가 필요하다는 오류가 나면 Miniconda/Anaconda 설치 후 제공되는 Prompt에서 아래 명령을 한 번 실행한다. 완료 후 PowerShell을 닫았다가 다시 열고 프로젝트 폴더로 돌아온다. [Conda의 셸 초기화 안내](https://docs.conda.io/projects/conda/en/stable/commands/init.html)

```powershell
conda init powershell
```

### 2. Python 환경과 라이브러리 설치

`driver_rating` 환경이 없다면 먼저 만든다. 이미 Python 3.12 환경이 있으면 생성 줄을 생략한다.

```powershell
conda create -n driver_rating python=3.12 -y
conda activate driver_rating
python --version
python -c "import sys; print(sys.executable)"
```

Python 버전이 `3.12.x`이고 실행 경로가 활성화한 환경 안인지 확인한다. 설치 캐시와 임시 파일도 프로젝트 내부에 두려면 같은 창에서 다음을 실행한다.

```powershell
New-Item -ItemType Directory -Force -Path .runtime\tmp, .runtime\pip-cache | Out-Null
$env:TEMP = (Resolve-Path .runtime\tmp).Path
$env:TMP = $env:TEMP
$env:PIP_CACHE_DIR = (Resolve-Path .runtime\pip-cache).Path
$env:PYTHONNOUSERSITE = "1"
```

**NVIDIA GPU를 사용하는 PC**는 GPU 드라이버가 준비된 상태에서 아래를 실행한다.

```powershell
python -m pip install torch==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/cu128
python -m pip install -r requirements.txt
python -m pip check
python -c "import torch, torchvision; print('torch:', torch.__version__, 'torchvision:', torchvision.__version__, 'CUDA:', torch.cuda.is_available())"
```

**CPU로 실행하는 PC**는 위 GPU 설치 묶음 대신 아래를 실행한다. CPU 분석은 GPU보다 오래 걸릴 수 있다. PyTorch·torchvision 버전과 설치 주소는 [공식 2.7.1 설치 안내](https://pytorch.org/get-started/previous-versions/#v271)를 따른다.

```powershell
python -m pip install torch==2.7.1 torchvision==0.22.1 --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements.txt
python -m pip check
$env:DRIVER_DEVICE = "cpu"
```

`start.ps1`은 현재 활성화된 Python을 사용하며, 라이브러리를 자동 설치하거나 Conda 환경을 자동 활성화하지 않는다. 새 PowerShell 창에서는 `conda activate driver_rating`을 다시 실행한다. 기본 장치 선택은 CUDA가 사용 가능하면 GPU, 아니면 CPU다. GPU 라이브러리를 설치했어도 CPU로 실행하려면 서버 시작 전에 `$env:DRIVER_DEVICE = "cpu"`를 지정한다.

## 체크포인트 배치

팀에서 받은 **원본 학습 A**와 **추가 증강 학습 B**를 구분해 넣는다. 두 모델은 파일명이 같으므로 한 폴더에 합치면 안 된다. 현재 B는 `R10KF_balanced_opposite` 실험이다.

| 역할 | 서비스 설정 | 프로젝트 기준 배치 폴더 | 원본 OOF Log Loss | 원본 OOF 정확도 |
| --- | --- | --- | ---: | ---: |
| A · 원본 학습 | `models/comparison-a.json` | `.runtime/models/R10KF_original/` | 0.30916 | 90.82% |
| B · 원본 + 균형 증강 학습 | `models/comparison-b.json` | `.runtime/models/R10KF_balanced_opposite/` | 0.22079 | 93.19% |

폴더는 다음 명령으로 만들 수 있다.

```powershell
New-Item -ItemType Directory -Force -Path .runtime\models\R10KF_original, .runtime\models\R10KF_balanced_opposite | Out-Null
```

파일을 복사한 뒤 다음 구조가 되어야 한다.

```text
driver_rating/
├─ start.ps1
├─ models/
│  ├─ comparison-a.json
│  └─ comparison-b.json
└─ .runtime/
   └─ models/
      ├─ R10KF_original/
      │  ├─ R10KF_fold0_best.pt
      │  ├─ R10KF_fold1_best.pt
      │  ├─ R10KF_fold2_best.pt
      │  ├─ R10KF_fold3_best.pt
      │  └─ R10KF_fold4_best.pt
      └─ R10KF_balanced_opposite/
         ├─ R10KF_fold0_best.pt
         ├─ R10KF_fold1_best.pt
         ├─ R10KF_fold2_best.pt
         ├─ R10KF_fold3_best.pt
         └─ R10KF_fold4_best.pt
```

추론에 필요한 파일은 위 가중치 **총 10개**다. `summary.json`, `run_config.json`, OOF 파일과 학습 CSV는 서비스 실행에 필수가 아니다. 가중치가 없으면 웹페이지는 열릴 수 있지만 해당 모델의 분석은 준비되지 않는다. 초기 화면에서 A·B의 준비 중 표시가 사라졌는지 확인하고, 아래 상태 조회에서 두 모델의 로딩 정보를 확인한 후 비교한다.

## 로컬·시연 서버 실행 및 중지

### 1. 로컬에서 먼저 확인

프로젝트 폴더의 PowerShell 창에서 실행하고 그 창을 열어 둔다. 이미 환경이 활성화되어 있으면 첫 줄을 생략한다.

```powershell
conda activate driver_rating
.\start.ps1
```

[http://127.0.0.1:8017/](http://127.0.0.1:8017/)을 열고 모델 로딩을 기다린다. 초기 PostgreSQL 다운로드·설치와 10개 가중치 로딩에는 시간이 걸릴 수 있다. **접근 코드는 사용하지 않는다.**

같은 PC의 다른 PowerShell에서 모델별 상태를 확인할 수 있다.

```powershell
(Invoke-RestMethod http://127.0.0.1:8017/api/admin/status).model | ConvertTo-Json -Depth 5
```

A와 B 각각에 `version`, `folds: 5`, `device`가 있고 `error`가 없어야 한다. 사진 1장을 올려 A·B 점수가 모두 나오는지도 확인한다.

### 2. 공개 시연을 처음 여는 호스트 준비

호스트 PC에 [Tailscale](https://tailscale.com/download)을 설치하고 로그인한 뒤 PowerShell을 다시 연다. `tailscale version`과 `tailscale status`로 명령과 로그인 상태를 확인한다. 현재 CLI 형식을 지원하는 최신 Tailscale을 사용한다.

Funnel에는 **MagicDNS, HTTPS 인증서, 해당 호스트 사용자의 Funnel 권한**이 필요하다. 처음 사용하는 계정에서는 아래 명령으로 초기 승인을 진행한다. 이 단계는 `driver-rating-setup`이라는 텍스트만 임시로 공개한다. 표시되는 승인 링크에서 설정을 완료하고 공개 주소가 출력되면 `Ctrl+C`로 종료한다. 권한이 없으면 팀의 Tailscale 관리자에게 설정을 요청한다. [Funnel 초기 설정](https://tailscale.com/docs/features/tailscale-funnel#enable-funnel) · [텍스트 공개 명령](https://tailscale.com/docs/reference/tailscale-cli/funnel)

```powershell
tailscale funnel --https=10000 text:driver-rating-setup
```

이 초기 설정은 10000 포트에 다른 시연을 실행하지 않는 상태에서 진행한다. 학교 PC 등 **접속하는 사람은 Tailscale 설치나 로그인이 필요 없다.**

### 3. 공개 시연 실행

로컬 모드가 실행 중이면 먼저 `.\start.ps1 -Stop`으로 종료하고, 실행 창에 종료가 완료된 뒤 아래를 실행한다.

```powershell
conda activate driver_rating
.\start.ps1 -Demo
```

이 명령은 분석 서버와 이번 실행에 연결된 **Funnel HTTPS 10000**을 함께 시작한다. 별도의 `tailscale funnel --bg ...` 명령은 필요하지 않다. 실행 창을 열어 둔 채 다른 PowerShell에서 실제 공개 주소를 확인한다.

```powershell
tailscale funnel status
```

표시된 `https://장치이름.tailnet이름.ts.net:10000/` 주소를 학교 PC에서 연다. 기존 호스트의 주소는 [https://sgy-host.taile39b25.ts.net:10000/](https://sgy-host.taile39b25.ts.net:10000/)이며, **새로 clone한 다른 PC의 주소는 그 PC의 상태 출력에서 확인해야 한다.** 시연 중 호스트 PC와 Tailscale을 켜 둔다.

시연 모드는 로컬 접속용 포트와 공개 연결용 내부 포트를 구분한다. 두 주소의 결과 관리 권한은 같다. `tailscale funnel status`의 대상 포트가 `8017`과 다른 것은 정상이다. 공개 시연 연결은 실행기가 만든 포트를 사용하며, 기존 HTTPS 443 서비스 설정은 변경하지 않는다.

### 4. 종료와 명령 요약

실행 창에서 `Ctrl+C`를 누르거나 **같은 복제 폴더**의 다른 PowerShell에서 아래를 실행한다. 새 창에서는 환경을 먼저 활성화한다.

```powershell
conda activate driver_rating
.\start.ps1 -Stop
```

종료 요청 후 실행 창의 종료 완료를 기다린다. 실행기가 이번 시연의 공개 연결, 모델 워커, 직접 시작한 PostgreSQL을 함께 정리한다. 따로 지정한 외부 DB나 이미 다른 실행이 시작한 DB는 종료하지 않는다. 시연 모드였다면 `tailscale funnel status`로 10000 포트의 연결 종료를 확인한다.

| 구분 | 실행 | 접속 주소 | 종료 |
| --- | --- | --- | --- |
| 로컬 | `.\start.ps1` | `http://127.0.0.1:8017/` | `Ctrl+C` 또는 `.\start.ps1 -Stop` |
| 공개 시연 | `.\start.ps1 -Demo` | `tailscale funnel status`에 표시된 HTTPS 10000 주소 | `Ctrl+C` 또는 `.\start.ps1 -Stop` |

PowerShell에서 스크립트 실행이 제한되면 활성화된 환경에서 Python 명령으로 실행할 수 있다.

| 구분 | Python 명령 |
| --- | --- |
| 로컬 | `python -B -X utf8 run.py` |
| 공개 시연 | `python -B -X utf8 run.py --demo` |
| 종료 | `python -B -X utf8 run.py --stop` |

포트 충돌 시 `.\start.ps1 -Port 8018` 또는 `.\start.ps1 -Demo -Port 8018`을 사용하고 로컬 주소도 `http://127.0.0.1:8018/`로 바꾼다. 시연의 외부 HTTPS 포트는 계속 `10000`이다.

`tailscale funnel --https=10000 off`는 분석 서버 종료 명령이 아니다. 이 프로젝트의 실행·종료는 위 명령을 사용한다. 과거에 별도로 만든 `--bg` 연결이 종료 후에도 남았다면, 이 프로젝트의 10000 포트 연결인지 확인한 뒤 해당 연결에만 `tailscale funnel --https=10000 off`를 적용한다. [Funnel의 종료와 백그라운드 동작](https://tailscale.com/docs/reference/tailscale-cli/funnel#effects-of-rebooting-and-restarting)

## 첫 실행 문제 확인

| 증상 | 확인할 내용 |
| --- | --- |
| `Missing ...` 또는 패키지 import 오류 | `python -c "import sys; print(sys.executable)"`로 환경을 확인하고 해당 환경에서 설치 명령과 `python -m pip check`를 실행한다. |
| 모델 A 또는 B가 계속 준비 중 | 체크포인트 경로·파일명·다섯 fold를 확인한다. `Get-Content .runtime\logs\worker.log -Tail 60`으로 로딩 오류를 본다. 파일을 보완한 뒤 서버를 재시작한다. |
| CUDA 오류 또는 GPU 메모리 부족 | 서버를 종료하고 `$env:DRIVER_DEVICE = "cpu"`를 지정한 뒤 다시 실행한다. |
| 첫 PostgreSQL 설치 실패 | 인터넷 연결과 다운로드 오류 메시지를 확인한다. DB 시작 실패라면 `.runtime\logs\postgres.log`와 로컬 `15432` 포트 사용 여부를 확인한다. |
| 로컬 페이지는 열리지만 공개 시연 시작 실패 | Tailscale 설치·로그인·Funnel 초기 승인과 실행 창의 오류를 확인한다. 공개 주소는 해당 PC의 `tailscale funnel status`에서 확인한다. |
| 이미 실행 중이라는 메시지 | 같은 프로젝트 폴더에서 `.\start.ps1 -Stop`으로 종료하고 완료 후 다시 시작한다. |

## 사진 묶음 분석

1. JPG·PNG를 한 번에 최대 24장 선택하고 **↑ / ↓**로 오래된 사진부터 배열한다. 사진당 10 MiB·2,000만 픽셀, 묶음 전송량 48 MiB까지 지원한다. 카메라 시점·출처·검수 정답을 기록할 수 있으며, 제출한 사진은 모두 분석한다.
2. **분석 실행**을 누른다. 각 모델 카드 위에는 해당 결과에 적용된 **판정 기준**이 항상 표시되고, 카드에는 점수와 등급이 표시된다. 유효 사진이 두 장 이상이면 첫 유효 사진의 점수 대비 최종 EMA의 상승·하락 폭도 표시된다. **추가 정보**를 펼치면 판정 사진 수와 판정률, 마지막 유효 사진, 반복 자세와 가장 최근 관찰을 확인할 수 있다. 시연에서 여러 사람을 섞는 경우도 하나의 가상 운전자로 취급한다.
3. 그래프나 썸네일에서 사진을 선택한다. **판단 근거**에서 두 모델의 1순위 자세, 보류 사유, 사진 점수와 최종 EMA 비중을 비교한다. **신뢰도 보기**를 펼치면 각 모델의 1·2순위와 10가지 자세의 예측 확률이 표시된다. **모델 입력 이미지 보기 · 전체 / 확대**에서 전체 입력과 중앙 크롭을 정규화 전 RGB 이미지로 비교할 수 있다. **점수 계산 보기**에서 이 묶음에 적용한 등급 경계와 자세별 위험도를 확인할 수 있다. 검수 정답을 입력한 사진은 두 모델의 점수 절대오차도 여기서 확인한다. **Grad-CAM 보기**는 해당 모델의 목표 클래스에 대한 히트맵을 생성하고 저장한다. **선택 사진의 양쪽 Grad-CAM 저장**으로 발표 전 양쪽을 준비할 수 있다.
4. **운전자 이름 또는 별칭**을 적으면 운전자 기록으로 보관한다. 한 장부터 시작할 수 있다. **공통 결과 → 운전자 찾기 → 사진 추가**로 같은 묶음에 새 관찰을 덧붙인다. 추가한 사진은 기존 순서 뒤에 이어지고, 모델별 EMA와 판정률은 전체 유효 관찰로 다시 계산한다. 한 번에 24장씩 여러 번 추가할 수 있다. 모델 버전이 바뀐 과거 묶음은 이전 사진과 새 사진을 현재 모델로 함께 분석해 별도의 공유 묶음에 저장한다.
5. 첫 접속 화면은 **공통 결과**다. 모든 방문자가 같은 목록과 사진·점수·판단 근거·Grad-CAM을 조회한다. 새로 분석하거나 추가한 사진도 자동으로 공유되며, 목록은 5초 간격으로 갱신된다. **상단에 고정**을 선택한 기록은 목록 위에 표시된다. 고정을 해제해도 다른 방문자가 계속 조회할 수 있다. 운전자 기록과 고정한 결과는 삭제할 때까지, 운전자 이름을 비워 둔 일반 테스트는 마지막 추가 후 7일간 보관한다.
6. **공통 결과 → 삭제**에서 제목·사진 수를 확인한 뒤 묶음을 삭제한다. 사진, 점수와 히트맵이 함께 삭제되고 모든 방문자의 목록에서 사라진다. **공동 테스트 공간**으로 동작하므로, 접속한 모든 사람이 같은 묶음에 사진 추가·삭제·상단 고정·재판정·재분석을 할 수 있다. 로그인이나 작성자 브라우저 구분 없이 로컬·시연 주소의 권한이 같고, 변경·삭제는 모든 사람에게 반영된다. 다른 사람이 먼저 사진을 추가하거나 분석 중이면 결과를 다시 열어 최신 상태에서 작업한다. 이전의 브라우저별 목록 숨김은 적용하지 않는다.
7. 점수 기준을 바꾼 후에는 서버를 재시작하고 **공통 결과 → 원하는 묶음 → 이 묶음 전체 재판정**을 선택한다. 이 버튼은 저장 기준과 현재 기준이 다른 완료 묶음에서 모든 방문자에게 표시된다. 화면에는 현재 적용 기준과 새 기준, 달라진 점수 경계·자세별 위험도·EMA 계수가 표시된다. 확인하면 그 묶음의 저장된 A·B 예측 자세로 모든 사진 점수와 등급, 전체 EMA와 첫 관찰 대비 변화를 다시 계산한다.
8. 서버를 재시작하거나 모델을 교체한 뒤 **공통 결과 → 원하는 묶음 → 현재 모델로 전체 재분석**을 누르면 저장된 모든 사진을 현재 A·B 모델에 다시 입력한다. 현재 판정 기준으로 사진별 예측·점수와 전체 EMA를 갱신하고, Grad-CAM은 새 예측 기준으로 다시 생성한다. 이 버튼은 기준 변경 여부와 관계없이 완료·실패 묶음에서 모든 방문자에게 제공된다. **이 묶음 전체 재판정**은 저장된 예측 자세에 변경한 점수 기준을 적용하는 기능이다.
9. 결과 화면의 **테스트 로그 보기**에서 분석 요청·완료, 사진 추가 요청, 전체 재분석 요청·완료, 기준 변경 재판정 시각을 한국시간으로 확인한다. 재판정 로그에는 변경한 기준도 기록된다. 과거 묶음은 저장돼 있던 생성·마지막 사진 추가 시각을 표시하며, 로그 기능 추가 전의 분석 완료·재판정 시각은 확인할 수 없다.

사진 점수는 **100 − 예측 자세 위험도**다. 등급 경계와 EMA 계수는 [driver/comparison.py](driver/comparison.py)의 `RULES`, 자세별 위험도는 [driver/scoring.py](driver/scoring.py)의 `POLICY["risks"]`에서 수정한다. 자세 예측이 있으면 신뢰도에 관계없이 1순위 자세로 점수를 계산한다. 모델 추론 불가 시에는 점수와 EMA 반영을 보류한다. 각 모델의 EMA는 유효 사진만 대상으로 최근부터 1, (1 − α), (1 − α)², …의 상대 가중치를 준다. 한 장은 순간 판단만, 두 장은 잠정 경향으로 표시한다. 두 모델 사이의 묶음 점수 차이는 공통 판정 사진이 두 장 이상일 때 그 사진들로 다시 계산한다. [점수와 발표 계획](IMAGE_COMPARISON_SERVICE_PLAN.md)

## 모델 변경

화면에는 **ResNet · 원본**과 **ResNet · 원본 + 균형 증강**으로 표시한다. 기본 A·B는 같은 ResNet50 기반 R10KF 구조로 학습한 최종 모델이다. 각각 해당 실험 폴더의 체크포인트 5개를 사용한다.

체크포인트 폴더와 파일명은 [체크포인트 배치](#체크포인트-배치)를 따른다. 설정 JSON의 `root`는 해당 JSON 파일이 있는 `models/` 폴더를 기준으로 해석한다.

두 모델 모두 RGB 사진을 ImageNet 기준으로 정규화한다. 384×384 원본과 415×415에서 중앙 384×384를 자른 확대본을 각 fold에 입력한 뒤 두 출력 로짓을 평균한다. 그 결과에 softmax를 적용하고 5개 fold의 확률을 평균해 자세를 결정한다. 비교표의 OOF는 동일한 운전자 분할에서 원본 22,424장 각각을 검증 fold로 평가한 학습 결과다. 시연 화면의 EMA는 업로드한 묶음으로 계산한다.

다른 설정 파일을 선택하려면 서버 시작 전에 역할별 변수를 지정한다. CPU 추론은 `$env:DRIVER_DEVICE = "cpu"`로 선택한다.

```powershell
$env:DRIVER_MODEL_A_CONFIG = (Resolve-Path ".\models\comparison-a.json").Path
$env:DRIVER_MODEL_B_CONFIG = (Resolve-Path ".\models\comparison-b.json").Path
.\start.ps1
```

## 저장과 검증

FastAPI와 전용 워커가 PostgreSQL 작업 큐를 사용한다. 원본 방향을 보정해 메타데이터를 제거한 RGB 사진, 썸네일, 모델 버전·정책·순서와 결과, 생성한 히트맵을 같은 DB에 보관한다. 로컬 PostgreSQL 데이터는 `.runtime/pgdata`, 워커 로그는 `.runtime/logs/worker.log`에 있다. 외부 PostgreSQL을 지정한 경우 사진 자료도 그 DB에 보관된다. 중단 후에는 완료된 사진 결과를 재사용하고 확정 순번으로 EMA를 복원한다. 모델 교체 후에도 기존 스냅샷·캐시된 히트맵은 그대로 조회하며 새 히트맵에는 당시 모델 버전이 필요하다.

첫 서버 실행으로 PostgreSQL 설치를 마친 뒤 프로젝트 폴더에서 `python -B -m unittest discover -s tests -v`로 점수 경계, 순서 반전, 보류와 공통 관찰 처리 및 수동 실행 동작을 검사한다. DB 통합 테스트는 별도의 테스트용 PostgreSQL 연결 주소를 `DRIVER_TEST_DATABASE_URL`에 지정했을 때만 실행하며, 지정하지 않으면 해당 DB 통합 테스트는 건너뛴다.
