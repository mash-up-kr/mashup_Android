# 리뷰매숑이

PR을 Claude로 리뷰하는 봇 코드다. 설계는 [AI PR 리뷰 봇 기획서](../../docs/ai/pr-review-bot-plan.md)를 따른다.

| 파일 | 역할 |
|---|---|
| `review.py` | PR 수집 → 사전 판정 → Claude 호출 → 검증·게시 |
| `prompt.md` | 시스템 프롬프트 |
| `../../docs/ai/review/severity.md` | 심각도 기준과 허용 변경 유형. 시스템 프롬프트에 함께 들어간다 |

## 로컬 dry-run

게시하지 않고 결과만 출력한다. Claude를 호출하는 PR이면 API 비용이 든다.

```bash
python3 -m venv .venv && .venv/bin/pip install -r .github/review-bot/requirements.txt
GITHUB_TOKEN=$(gh auth token) ANTHROPIC_API_KEY=<키> \
  .venv/bin/python .github/review-bot/review.py --repo mash-up-kr/mashup_Android --pr <번호> --dry-run
```

## 시크릿과 variable

| 종류 | 이름 | 용도 |
|---|---|---|
| Variable | `REVIEW_BOT_CLIENT_ID` | App 설치 토큰 발급 |
| Secret | `REVIEW_BOT_PRIVATE_KEY` | App 설치 토큰 발급 |
| Secret | `ANTHROPIC_API_KEY` | Claude API 호출 |
| Variable | `ANTHROPIC_API_KEY_EXPIRES_AT` | API 키 만료일(`YYYY-MM-DD`). 만료 14일 전부터 요약에 경고를 남긴다 |

API 키를 교체할 때는 `ANTHROPIC_API_KEY`와 `ANTHROPIC_API_KEY_EXPIRES_AT`을 **함께** 바꾼다.
