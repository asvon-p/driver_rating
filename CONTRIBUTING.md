# 팀원 안내 · develop에서 작업 브랜치를 만들어 push하기

**코드 변경은 최신 `develop`에서 새 작업 브랜치를 만든 뒤 그 브랜치에 push한다.** GitHub에서 `base: develop`, `compare: 내 작업 브랜치`로 PR을 연다. 리뷰와 최종 병합은 저장소 소유자 `asvon-p`가 맡는다.

| 브랜치 | 용도 | 변경을 올리는 사람 |
| --- | --- | --- |
| `main` | 기본 브랜치. 최종 점검이 끝난 릴리스 | 소유자 |
| `develop` | 기능을 합치고 함께 검증하는 브랜치 | 소유자. 팀원은 이 브랜치를 대상으로 PR을 생성 |
| `feature/작업명`, `fix/작업명` | 기능 개발과 버그 수정 | 해당 작업을 맡은 팀원이 push |

여기서 ‘`develop` 하위 브랜치’는 **`develop`의 최신 커밋을 시작점으로 만든 브랜치**를 뜻한다. `develop`이라는 브랜치가 이미 있으므로 `develop/작업명`은 Git 참조 이름이 충돌한다. 아래에서는 `feature/score-timeline`을 예시로 사용한다. 실제 작업마다 새 이름을 정한다.

## 1. 프로젝트를 열고 최신 develop에서 분기한다

처음 받는 팀원은 아래 두 줄부터 실행한다. 이미 로컬 저장소가 있으면 그 폴더에서 다음 명령 묶음으로 시작한다. 기본 브랜치가 `main`이어서 처음 복제할 때 `--branch develop`을 지정하면 서비스 코드가 바로 보인다. [개발 브랜치](https://github.com/asvon-p/driver_rating/tree/develop)

```powershell
git clone --branch develop https://github.com/asvon-p/driver_rating.git
cd driver_rating
```

```powershell
git status --short --branch
git switch develop
git pull --ff-only origin develop
git switch -c feature/score-timeline
git branch --show-current
```

마지막 출력이 `feature/score-timeline`이면 이 브랜치에서 파일을 수정한다. 첫 `git status`에 진행 중인 변경이 있으면 해당 작업 브랜치에 먼저 보관한다. 이미 만든 작업을 이어갈 때는 `git switch feature/score-timeline`을 사용한다.

## 2. 변경을 검증하고 작업 브랜치에만 push한다

가상환경을 처음 준비하는 경우 [설치 및 체크포인트 설정](IMPLEMENTATION_PLAN.md#5-팀원의-로컬-가상환경-설정)을 먼저 따른다. 아래 `web/app.js`는 예시이므로 자신이 변경한 파일명을 지정한다.

```powershell
conda activate driver_rating
python -B -m unittest discover -s tests -v
git status --short --branch
git add -- web/app.js
git diff --cached --stat
git diff --cached
git commit -m "결과 화면에 가장 크게 감점된 구간 표시"
git push -u origin feature/score-timeline
```

커밋 전에는 스테이징 목록에서 자신의 작업 파일만 확인한다. 모델 가중치(`*.pt`, `*.pth` 등), `.runtime/` 안의 DB·로그·비밀번호·업로드 영상은 로컬 전용이다. 시연 영상이나 개인별 모델 경로 설정도 `.runtime/` 안에 둔다. [저장소 제외 패턴](.gitignore)

## 3. GitHub에서 develop 대상 PR을 연다

1. [새 PR 화면](https://github.com/asvon-p/driver_rating/compare)에서 왼쪽 **base를 `develop`**, 오른쪽 **compare를 `feature/score-timeline`**으로 선택한다. 기본 브랜치 `main`이 자동 선택될 수 있으니 **Create pull request** 전에 확인한다.
2. 제목에는 변경 목적을 쓰고, 본문에는 변경한 내용과 직접 확인한 결과를 적는다. 점수·모델을 변경했다면 같은 영상에서의 이전·이후 점수와 판정률을 함께 기록한다.
3. 리뷰에서 수정이 필요하면 같은 작업 브랜치에 추가 커밋 후 `git push`한다. 기존 PR이 자동 갱신된다. 소유자가 검토한 뒤 `develop`으로 병합한다.
4. 다음 작업은 다시 `git switch develop` → `git pull --ff-only origin develop` → `git switch -c 새-작업-브랜치` 순서로 시작한다.

**문제가 생겼을 때** · push 대상이 `main`이나 `develop`이면 보호 규칙이 업데이트를 막는다. `git branch --show-current`와 `git remote -v`를 확인한다. 작업 브랜치에서도 403이 나오면 GitHub에서 사용하는 계정이 팀원 초대를 수락한 계정인지 확인한다. `develop`에서 실수로 로컬 커밋만 만든 경우, 그 위치에서 `git switch -c fix/작업명`으로 커밋을 작업 브랜치에 보존한 뒤 그 브랜치를 push할 수 있다. [브랜치 보호 규칙](https://github.com/asvon-p/driver_rating/rules/27843742)
