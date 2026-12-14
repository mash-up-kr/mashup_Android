# Branch Naming Rules

브랜치 이름 규칙만 다룬다. 브랜치 분기·머지 흐름은 [Git Workflow Rules](git-workflow.md)를 따른다.

## 작업 브랜치

- 형식: `<type>/#<이슈번호>-<kebab-case-설명>` (예: `feature/#562-16kb-align`, `fix/#596-terms-url`)
- 이슈가 없는 작업만 번호 생략: `<type>/<설명>` (예: `refactor/mypage-fragment-to-compose`)
- 작업 브랜치 type (모두 `develop`에서 분기 → `develop`으로 PR):
  - `feature/` 새 기능 / `fix/` 버그 수정 / `refactor/` 리팩터링 / `docs/` 문서 / `chore/` 빌드·설정 / `test/` 테스트
  - 임의의 prefix를 만들지 않는다. CI(`android.yml`, `lint_check.yml`)의 `pull_request.branches`가 이 type 목록(`<type>/**`)과 같아서, 작업 브랜치를 대상(base)으로 여는 PR은 이 prefix일 때만 CI가 돈다. 필터는 소스(head) 브랜치가 아니라 대상 브랜치에 걸리므로 type을 바꾸면 워크플로우 필터도 함께 고친다.

## 릴리스/핫픽스 브랜치

- `release/<버전>`, `hotfix/<버전>` (예: `release/1.8.0`, `hotfix/1.7.4`). 버전은 태그와 같은 `MAJOR.MINOR.PATCH` 형식, `v` prefix 없음.
