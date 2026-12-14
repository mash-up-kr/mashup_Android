---
name: issue
description: Feature 작업 이슈를 `.github/ISSUE_TEMPLATE/feature_request.yml` 템플릿 형식대로 만들 때 쓴다 ("기능 이슈 만들어줘", "이 작업 이슈로 올려줘" 등). Bug/Refactoring 이슈는 아직 지원하지 않는다.
---

# Feature 이슈 생성

Feature request 템플릿으로 작업 이슈를 만든다. **이슈 생성까지만** 하고 브랜치 생성 등 git 작업은 하지 않는다.

- Bug/Refactoring 이슈 요청이면 아직 지원하지 않는다고 알리고 멈춘다.
- 템플릿 값(제목 prefix, 라벨, 필드 label)은 스킬에 적힌 예시가 아니라 **매번 템플릿 파일에서 읽은 값**을 쓴다.

## 절차

1. **템플릿 읽기:** `.github/ISSUE_TEMPLATE/feature_request.yml`에서 다음을 읽는다.
   - `title` → 제목 prefix (예: `[Feature]: `)
   - `labels` → 라벨 (예: `기능`)
   - `body` 중 `type: textarea` 항목의 `attributes.label` → 본문 필드 제목 (예: `기능`)

   파일이 없거나 위 항목을 찾을 수 없으면 멈추고 알린다.
2. **내용 정리:** 요청에서 제목과 작업 항목을 뽑는다.
   - 작업 항목이 모호하면 관련 코드(화면·모듈·기존 구현)를 찾아 읽고 체크리스트 초안을 만들어 제안한다.
   - 코드로도 판단이 안 되는 부분은 추측하지 않고 묻는다.
3. **유사 이슈 검색:** 핵심 키워드로 중복 후보를 찾는다.
   ```bash
   gh issue list --state all --search "<핵심 키워드>" --limit 10
   ```
4. **미리보기:** 제목·라벨·담당자·본문과 유사 이슈 목록을 보여주고 생성 여부를 확인받는다.
5. **생성:** 승인받으면 본문을 임시 파일에 써서 생성한다.
   ```bash
   gh issue create --title "<prefix><제목>" --label "<labels>" --assignee "@me" --body-file <본문 파일>
   ```
   - 담당자는 기본 `@me`, 사용자가 다른 사람을 지정하면 그 사람으로 한다.
   - 라벨은 템플릿 값 그대로 쓰고 새 라벨을 만들지 않는다.
6. **결과:** 이슈 번호·URL을 알려 준다. [작업 브랜치 이름 규칙](../../rules/branch-naming.md#작업-브랜치)(형식·type 목록)을 읽어 이 이슈에 맞는 권장 브랜치명을 한 줄로 안내한다. 브랜치는 만들지 않는다.

## 본문 형식

GitHub 이슈 폼이 렌더링하는 형식과 같게 `### <필드 label>` 아래에 한 줄 요약과 작업 체크리스트를 쓴다.

```markdown
### 기능

<한 줄 요약>

- [ ] <작업 항목 1>
- [ ] <작업 항목 2>
```

## Rules (MUST follow)

- 제목은 템플릿 prefix 뒤에 한국어 명사형 요약으로 쓴다 (예: `[Feature]: aab create workflow 생성`).
- 승인 없이 이슈를 만들지 않는다. 생성 후 수정·close하지 않는다.
- 이슈 본문에 Claude 생성 표기를 넣지 않는다.
