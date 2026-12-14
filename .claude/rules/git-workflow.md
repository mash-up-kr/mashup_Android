# Git Workflow Rules

브랜치 전략만 다룬다. 커밋 메시지는 README Commit Rule(`.githooks/commit-msg`)을 따른다.

## Branch Strategy (Git Flow)

```
feature/*  : develop → feature/* → PR(rebase) → develop
release/*  : develop → release/* → PR(merge)  → main (tag)
                                  → PR(rebase) → develop
hotfix/*   : main    → hotfix/*  → PR(merge)  → main (tag)
                                  → PR(rebase) → develop
```

| 브랜치 | 분기 원천 | 머지 대상 | 역할 |
|---|---|---|---|
| `main` | - | - | 배포된 프로덕션 코드. 직접 커밋 금지, `release/*`·`hotfix/*` 머지로만 갱신 |
| `develop` | - | - | 다음 릴리스 통합 브랜치. **기본(default) 브랜치이자 PR 기본 대상** |
| `feature/*` 등 작업 브랜치 | `develop` | `develop` | 기능·버그 수정·리팩터링 등 일반 작업 |
| `release/*` | `develop` | `main` + `develop` | 릴리스 준비 (버전 업, QA 수정) |
| `hotfix/*` | `main` | `main` + `develop` | 프로덕션 긴급 수정 |

- `develop`은 rebase 머지라 **작업 브랜치의 커밋이 그대로 develop 히스토리에 올라간다.** 커밋 하나하나가 README Commit Rule(`.githooks/commit-msg`로 검사)을 지키는 의미 있는 단위여야 한다.

## Branch Naming

- 형식: `<type>/#<이슈번호>-<kebab-case-설명>` (예: `feature/#562-16kb-align`, `fix/#596-terms-url`)
- 이슈가 없는 작업만 번호 생략: `<type>/<설명>` (예: `refactor/mypage-fragment-to-compose`)
- 작업 브랜치 type (모두 `develop`에서 분기 → `develop`으로 PR):
  - `feature/` 새 기능 / `fix/` 버그 수정 / `refactor/` 리팩터링 / `docs/` 문서 / `chore/` 빌드·설정 / `test/` 테스트
  - 임의의 prefix를 만들지 않는다. CI(`android.yml`, `lint_check.yml`)의 `pull_request.branches`가 이 type 목록(`<type>/**`)과 같아서, 작업 브랜치를 대상(base)으로 여는 PR은 이 prefix일 때만 CI가 돈다. 필터는 소스(head) 브랜치가 아니라 대상 브랜치에 걸리므로 type을 바꾸면 워크플로우 필터도 함께 고친다.
- 릴리스/핫픽스: `release/<버전>`, `hotfix/<버전>` (예: `release/1.8.0`, `hotfix/1.7.4`). 버전은 태그와 같은 `MAJOR.MINOR.PATCH` 형식, `v` prefix 없음.

## Rules (MUST follow)

1. **작업 브랜치는 항상 최신 `develop`에서 분기한다:**
   ```bash
   git checkout develop && git pull origin develop
   git checkout -b feature/#<이슈번호>-<설명>
   ```
2. **작업 PR은 `develop`을 대상으로 한다.** `gh pr create` 시 `--base develop` (기본 브랜치이므로 생략 가능, `main`으로 열지 않는다).
3. **작업 브랜치는 rebase로 최신화하고, merge 커밋을 만들지 않는다:**
   ```bash
   git fetch origin
   git rebase origin/develop                  # develop 최신 반영 (git merge develop 금지)
   git rebase -i --autosquash origin/develop  # 머지 전 fixup!/squash! 커밋 정리
   git push --force-with-lease                # 본인 작업 브랜치에서만
   ```
4. **Release 흐름:**
   ```bash
   git checkout develop && git pull origin develop
   git checkout -b release/<버전>
   # app/build.gradle versionCode/versionName 업데이트 → "📦 versionCode update (37 -> 38)"
   ```
   - `release/*` → `main` PR을 **merge commit**으로 머지하고 `main`에 태그(`<버전>`) 생성
   - 같은 `release/*` 브랜치로 `develop` 대상 PR을 열어 **rebase**로 머지한다 (QA 수정·버전 업 커밋 동기화)
5. **Hotfix 흐름:**
   ```bash
   git checkout main && git pull origin main
   git checkout -b hotfix/<버전>
   ```
   - `hotfix/*` → `main` PR을 **merge commit**으로 머지 + 태그
   - 같은 `hotfix/*` 브랜치로 `develop` 대상 PR을 열어 **rebase**로 머지해 수정이 누락되지 않게 한다. 충돌이 나면 `hotfix/*`를 `origin/develop` 위로 rebase하지 말고, `develop` 기반 `fix/<설명>` 브랜치를 새로 만들어 반영한다 (main 머지에 쓴 브랜치 히스토리를 바꾸지 않기 위해).
   - 진행 중인 `release/*`가 있으면 그 release 브랜치에도 반영한다.
6. **`develop` 동기화는 `release/*`·`hotfix/*` 브랜치 PR로 한다.** `main` → `develop` PR은 `main`의 merge 커밋 때문에 rebase 머지가 되지 않으므로 열지 않는다. 같은 변경이 main과 develop에 서로 다른 해시로 들어가는 것은 이 전략에서 정상이다.
7. **Admin 권한으로 ruleset(protect-main, protect-develop)을 우회하지 않는다.** Admin은 bypass가 열려 있어 막히지 않으므로 `main`·`develop`에 직접 push·force-push·브랜치 삭제를 하지 않고, `gh pr merge --admin`도 쓰지 않는다.
8. **작업 브랜치 force-push는 `--force-with-lease`로만 한다.** `main`에 이미 머지된 `release/*`·`hotfix/*`에는 하지 않는다.

## Anti-patterns (never do)

- `main`에서 작업 브랜치 분기 (hotfix 제외), `develop`에서 hotfix 분기
- 작업 브랜치 PR의 base를 `main`으로 설정
- 작업 브랜치에 `git merge develop`으로 merge 커밋 만들기 (rebase 사용)
- `fixup!`·`wip` 커밋을 정리하지 않은 채 `develop`에 rebase 머지
- `main` → `develop` PR로 동기화 시도
- `release/*`·`hotfix/*`를 `main`에만 머지하고 `develop` 반영 누락
- Admin 우회로 `main` / `develop`에 직접 push·force-push, `gh pr merge --admin`
- 브랜치 간 `git cherry-pick`으로 변경 옮기기
- `git push --force` (`--force-with-lease`만 사용)
- `git tag -f`로 기존 릴리스 태그 덮어쓰기
