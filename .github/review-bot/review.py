"""리뷰매숑이: PR을 수집해 Claude로 리뷰하고 결과를 게시한다.

설계는 docs/ai/pr-review-bot-plan.md를 따른다. 모델은 결과를 JSON으로만 돌려주고,
검증·게시·최종 판단은 이 코드가 한다.

    python review.py --pr 123 [--repo owner/name] [--dry-run]

환경 변수
    GITHUB_TOKEN                   App 설치 토큰 (로컬 dry-run은 `gh auth token`)
    ANTHROPIC_API_KEY              리뷰 전용 workspace 키
    ANTHROPIC_API_KEY_EXPIRES_AT   키 만료일 YYYY-MM-DD (선택)
    GITHUB_REPOSITORY, PR_NUMBER   --repo, --pr 기본값
    GITHUB_RUN_ID                  마커에 남길 실행 ID
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import fnmatch
import functools
import json
import os
import posixpath
import re
import sys
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
BOT_DIR = Path(__file__).resolve().parent

MODEL = "claude-opus-5-5"
EFFORT = "medium"
MAX_TURNS = 8
MAX_TOKENS = 16_000
FALLBACK_BETA = "server-side-fallback-2026-07-01"

MAX_CHANGED_LINES = 2_000
MAX_CHANGED_FILES = 50
MAX_TOOL_OUTPUT_CHARS = 60_000
MAX_FINDING_BODY_CHARS = 4_000
KEY_EXPIRY_WARN_DAYS = 14

REQUIRED_CHECKS = ("build", "lint")
CHECK_NAME = "ai-review"
SUMMARY_MARKER = "<!-- ai-review-summary"
SEVERITIES = ("Critical", "High", "Medium", "Low")
INLINE_SEVERITIES = ("Critical", "High")

# Opus 5.5 단가(100만 토큰당 달러). 로그용 추정치다.
PRICE_INPUT, PRICE_OUTPUT, PRICE_CACHE_READ, PRICE_CACHE_WRITE = 4.0, 20.0, 0.2, 5.0

KST = ZoneInfo("Asia/Seoul")
HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
VERSION_LINE = re.compile(r"^\s*(versionCode|versionName)\b")
EXCLUDED_FROM_SIZE = (
    "*.lock", "*.lockfile", "*/build/*", "*/generated/*",
    "*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.ico", "*.ttf", "*.otf",
)


# ---------------------------------------------------------------------------
# GitHub


class GitHub:
    def __init__(self, token: str, repo: str):
        self.repo = repo
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })

    def _url(self, path: str) -> str:
        return f"https://api.github.com/repos/{self.repo}/{path.lstrip('/')}"

    def get(self, path: str, **kwargs) -> requests.Response:
        response = self.session.get(self._url(path), timeout=30, **kwargs)
        response.raise_for_status()
        return response

    def get_all(self, path: str, key: str | None = None) -> list:
        items, url = [], self._url(path)
        params = {"per_page": 100}
        while url:
            response = self.session.get(url, params=params, timeout=30)
            response.raise_for_status()
            data = response.json()
            items.extend(data[key] if key else data)
            url, params = response.links.get("next", {}).get("url"), None
        return items

    def send(self, method: str, path: str, body: dict) -> dict:
        response = self.session.request(method, self._url(path), json=body, timeout=30)
        if not response.ok:
            raise RuntimeError(f"{method} {path} 실패 ({response.status_code}): {response.text[:500]}")
        return response.json()


# ---------------------------------------------------------------------------
# PR 수집과 사전 판정


@dataclass
class ChangedFile:
    path: str
    status: str
    additions: int
    deletions: int
    patch: str | None
    previous_path: str | None = None

    @property
    def changed_lines(self) -> int:
        return self.additions + self.deletions

    @property
    def excluded_from_size(self) -> bool:
        return self.patch is None or any(fnmatch.fnmatch(self.path, p) for p in EXCLUDED_FROM_SIZE)

    def commentable_lines(self) -> set[int]:
        """PR head 기준으로 인라인 코멘트를 달 수 있는 줄(diff hunk의 추가·문맥 줄)."""
        lines, current = set(), 0
        for row in (self.patch or "").splitlines():
            if match := HUNK_HEADER.match(row):
                current = int(match.group(1))
            elif row.startswith("-") or row.startswith("\\"):
                continue
            else:
                lines.add(current)
                current += 1
        return lines

    def diff_rows(self) -> list[str]:
        return [row[1:] for row in (self.patch or "").splitlines()
                if row[:1] in "+-" and not HUNK_HEADER.match(row)]


@dataclass
class PullRequest:
    number: int
    title: str
    body: str
    author: str
    base: str
    head: str
    head_sha: str
    files: list[ChangedFile]


def fetch_pull_request(gh: GitHub, number: int) -> PullRequest:
    pr = gh.get(f"pulls/{number}").json()
    files = [
        ChangedFile(
            path=f["filename"],
            status=f["status"],
            additions=f["additions"],
            deletions=f["deletions"],
            patch=f.get("patch"),
            previous_path=f.get("previous_filename"),
        )
        for f in gh.get_all(f"pulls/{number}/files")
    ]
    return PullRequest(
        number=number,
        title=pr["title"],
        body=pr.get("body") or "",
        author=pr["user"]["login"],
        base=pr["base"]["ref"],
        head=pr["head"]["ref"],
        head_sha=pr["head"]["sha"],
        files=files,
    )


def classify(file: ChangedFile) -> str | None:
    """허용 변경 유형(docs/ai/review/severity.md)을 돌려준다. 해당 없으면 None."""
    path = file.path
    if path.endswith(".md") or path.startswith(("docs/", ".claude/")):
        return "docs"
    if path == "app/build.gradle" and file.diff_rows() and all(VERSION_LINE.match(r) for r in file.diff_rows()):
        return "version"
    if file.status == "renamed" and file.changed_lines == 0:
        return "rename"
    if file.status == "removed":
        return "removed"
    if "/src/test/" in f"/{path}" or "/src/androidTest/" in f"/{path}":
        return "test"
    return None


# Claude 호출 없이 판정할 수 있는 유형
NO_CLAUDE_TYPES = {"docs", "version", "rename"}
TYPE_LABELS = {
    "docs": "문서만 변경",
    "version": "버전 업",
    "rename": "이름 변경·이동",
    "removed": "파일 삭제",
    "test": "테스트만 변경",
}


# ---------------------------------------------------------------------------
# 자동 검사(②)


def ci_status(gh: GitHub, sha: str) -> str:
    """필수 체크 결과. 'pass' | 'fail' | 'pending'."""
    runs = gh.get_all(f"commits/{sha}/check-runs", key="check_runs")
    states = []
    for name in REQUIRED_CHECKS:
        matched = [r for r in runs if r["name"] == name]
        if not matched:
            states.append("pending")
            continue
        latest = max(matched, key=lambda r: r["id"])
        if latest["status"] != "completed":
            states.append("pending")
        elif latest["conclusion"] in ("success", "skipped", "neutral"):
            states.append("pass")
        else:
            states.append("fail")
    if "fail" in states:
        return "fail"
    return "pending" if "pending" in states else "pass"


# ---------------------------------------------------------------------------
# Claude 호출


class ReviewSkipped(Exception):
    """리뷰를 하지 못한 경우. 메시지가 요약 코멘트에 그대로 들어간다."""


@dataclass
class Usage:
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    turns: int = 0

    def add(self, usage) -> None:
        self.turns += 1
        self.input += usage.input_tokens
        self.output += usage.output_tokens
        self.cache_read += usage.cache_read_input_tokens or 0
        self.cache_write += usage.cache_creation_input_tokens or 0

    @property
    def cost(self) -> float:
        return (self.input * PRICE_INPUT + self.output * PRICE_OUTPUT
                + self.cache_read * PRICE_CACHE_READ + self.cache_write * PRICE_CACHE_WRITE) / 1_000_000

    def __str__(self) -> str:
        return (f"turns={self.turns} input={self.input} output={self.output} "
                f"cache_read={self.cache_read} cache_write={self.cache_write} cost≈${self.cost:.3f}")


OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "severity": {"type": "string", "enum": list(SEVERITIES)},
                    "path": {"type": "string"},
                    "line": {"type": "integer"},
                    "body": {"type": "string"},
                    "rule": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                },
                "required": ["severity", "path", "line", "body", "rule"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "findings"],
    "additionalProperties": False,
}

TOOLS = [
    {
        "name": "read_file",
        "description": "PR head 커밋 기준으로 파일 내용을 읽는다. path는 레포 루트 기준 상대 경로다.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_dir",
        "description": "PR head 커밋 기준으로 디렉터리 목록을 본다. 레포 루트는 빈 문자열이다.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "find_files",
        "description": (
            "PR head 커밋의 전체 파일 경로에서 glob 패턴에 맞는 경로를 찾는다. "
            "`*`는 `/`를 포함한 모든 문자와 맞는다. 예: `*WebViewViewModel.kt`, `feature/*/build.gradle`, "
            "`*/res/values*/strings.xml`. 파일 내용은 검색하지 않는다."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"pattern": {"type": "string"}},
            "required": ["pattern"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_code",
        "description": (
            "PR head 커밋의 텍스트 파일 내용에서 정규식(Python re)을 찾아 `경로:줄: 내용`으로 돌려준다. "
            "호출부, 참조, 리소스 키를 찾을 때 쓴다. path_glob으로 검색할 파일을 좁힌다(전체는 빈 문자열). "
            "예: pattern `WebViewActivity\\.newIntent`, path_glob `*.kt`."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "path_glob": {"type": "string"}},
            "required": ["pattern", "path_glob"],
            "additionalProperties": False,
        },
    },
]
MAX_FIND_RESULTS = 100
MAX_SEARCH_RESULTS = 100
MAX_SEARCH_LINE_CHARS = 200
MAX_SEARCH_FILE_BYTES = 1_000_000


def split_frontmatter(text: str) -> tuple[list[str], str]:
    """Rule 문서의 frontmatter에서 paths 목록을 꺼내고 본문을 돌려준다."""
    if not text.startswith("---\n"):
        return [], text
    end = text.find("\n---", 4)
    if end < 0:
        return [], text
    header, body = text[4:end], text[end + 4:].lstrip("\n")
    paths, in_paths = [], False
    for line in header.splitlines():
        if line.startswith("paths:"):
            inline = line[len("paths:"):].strip()
            if inline:
                paths += [p.strip().strip("\"'") for p in inline.strip("[]").split(",") if p.strip()]
            in_paths = not inline
        elif in_paths and line.lstrip().startswith("-"):
            paths.append(line.lstrip()[1:].strip().strip("\"'"))
        else:
            in_paths = False
    return paths, body


def build_system(changed_paths: list[str]) -> list[dict]:
    """prompt.md + severity.md + 공통 Rule까지 캐시하고, 경로별 Rule은 그 뒤에 붙인다."""
    common = [
        (BOT_DIR / "prompt.md").read_text(),
        (REPO_ROOT / "docs/ai/review/severity.md").read_text(),
    ]
    scoped = []
    for rule in sorted((REPO_ROOT / ".claude/rules").glob("*.md")):
        paths, body = split_frontmatter(rule.read_text())
        section = f"# Rule: .claude/rules/{rule.name}\n\n{body}"
        if not paths:
            common.append(section)
        elif any(fnmatch.fnmatch(c, p) for c in changed_paths for p in paths):
            scoped.append(section)
    blocks = [{"type": "text", "text": "\n\n".join(common), "cache_control": {"type": "ephemeral"}}]
    if scoped:
        blocks.append({"type": "text", "text": "\n\n".join(scoped)})
    return blocks


def as_data(text: str) -> str:
    """PR 내용이 입력 태그를 닫지 못하게 한다."""
    return re.sub(r"</(pr_meta|pr_body|changed_files|diff)>", r"<\\/\1>", text)


def build_user_message(pr: PullRequest, files: list[ChangedFile]) -> str:
    meta = f"제목: {pr.title}\n작성자: {pr.author}\nbase: {pr.base}\nhead: {pr.head}"
    listing = "\n".join(
        f"{f.status}\t{f.path}" + (f"\t(이전: {f.previous_path})" if f.previous_path else "")
        for f in pr.files
    )
    diff = "\n\n".join(f"--- {f.path}\n{f.patch}" for f in files if f.patch)
    return (
        f"<pr_meta>\n{as_data(meta)}\n</pr_meta>\n\n"
        f"<pr_body>\n{as_data(pr.body)}\n</pr_body>\n\n"
        f"<changed_files>\n{as_data(listing)}\n</changed_files>\n\n"
        f"<diff>\n{as_data(diff)}\n</diff>"
    )


def safe_repo_path(path: str) -> str:
    path = path.strip().strip("/")
    if "\\" in path or path.startswith("~"):
        raise ValueError("허용하지 않는 경로다")
    normalized = posixpath.normpath(path) if path else ""
    if normalized in (".", ""):
        return ""
    if normalized.startswith("..") or posixpath.isabs(normalized):
        raise ValueError("레포 밖 경로는 읽을 수 없다")
    return normalized


@functools.cache
def repo_paths(gh: GitHub, sha: str) -> tuple[list[str], bool]:
    """PR head의 전체 파일 경로와 목록이 잘렸는지 여부."""
    tree = gh.get(f"git/trees/{sha}", params={"recursive": "1"}).json()
    return [e["path"] for e in tree["tree"] if e["type"] == "blob"], tree.get("truncated", False)


def find_files(gh: GitHub, sha: str, pattern: str) -> tuple[str, bool]:
    pattern = pattern.strip().lstrip("/")
    if not pattern:
        return "패턴이 비어 있다", True
    paths, truncated = repo_paths(gh, sha)
    matched = [p for p in paths if fnmatch.fnmatchcase(p, pattern)]
    if not matched:
        return f"`{pattern}`에 맞는 파일이 없다", False
    lines = matched[:MAX_FIND_RESULTS]
    if len(matched) > MAX_FIND_RESULTS:
        lines.append(f"[{len(matched)}개 중 앞 {MAX_FIND_RESULTS}개만 보여 준다. 패턴을 좁힌다]")
    if truncated:
        lines.append("[레포가 커서 전체 경로 목록이 잘렸다. 일부 파일은 빠졌을 수 있다]")
    return "\n".join(lines), False


@functools.cache
def repo_texts(gh: GitHub, sha: str) -> dict[str, str]:
    """PR head의 소스 압축 파일을 받아 텍스트 파일 내용만 메모리에 둔다. 실행하지 않고 읽기만 한다."""
    response = gh.get(f"tarball/{sha}", stream=True)
    texts = {}
    with tarfile.open(fileobj=response.raw, mode="r|gz") as archive:
        for member in archive:
            if not member.isfile() or member.size > MAX_SEARCH_FILE_BYTES:
                continue
            # 압축 파일 안 경로는 `<owner>-<repo>-<sha>/` 아래에 있다
            path = member.name.split("/", 1)[-1]
            data = archive.extractfile(member).read()
            if b"\0" in data:
                continue
            try:
                texts[path] = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
    return texts


def search_code(gh: GitHub, sha: str, pattern: str, path_glob: str) -> tuple[str, bool]:
    try:
        regex = re.compile(pattern)
    except re.error as e:
        return f"정규식 오류: {e}", True
    path_glob = path_glob.strip().lstrip("/")
    results, total = [], 0
    for path, text in sorted(repo_texts(gh, sha).items()):
        if path_glob and not fnmatch.fnmatchcase(path, path_glob):
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if regex.search(line):
                total += 1
                if len(results) < MAX_SEARCH_RESULTS:
                    results.append(f"{path}:{number}: {line.strip()[:MAX_SEARCH_LINE_CHARS]}")
    if not results:
        return f"`{pattern}`에 맞는 줄이 없다", False
    if total > MAX_SEARCH_RESULTS:
        results.append(f"[{total}건 중 앞 {MAX_SEARCH_RESULTS}건만 보여 준다. 패턴이나 path_glob을 좁힌다]")
    return "\n".join(results), False


def run_tool(gh: GitHub, sha: str, name: str, tool_input: dict) -> tuple[str, bool]:
    """도구를 실행하고 (결과, 오류 여부)를 돌려준다. PR 코드는 GitHub API로만 읽는다."""
    try:
        if name == "find_files":
            return find_files(gh, sha, tool_input["pattern"])
        if name == "search_code":
            return search_code(gh, sha, tool_input["pattern"], tool_input["path_glob"])
        path = safe_repo_path(tool_input["path"])
        response = gh.session.get(gh._url(f"contents/{path}"), params={"ref": sha}, timeout=30)
        if response.status_code == 404:
            return f"없는 경로다: {path or '/'}", True
        response.raise_for_status()
        data = response.json()
        if name == "list_dir":
            if not isinstance(data, list):
                return f"디렉터리가 아니다: {path}", True
            return "\n".join(f"{e['type']}\t{e['path']}" for e in data), False
        if isinstance(data, list) or data.get("type") != "file":
            return f"파일이 아니다: {path}", True
        if data.get("encoding") == "base64" and data.get("content"):
            raw = base64.b64decode(data["content"])
        else:
            raw = gh.get(f"contents/{path}", params={"ref": sha},
                         headers={"Accept": "application/vnd.github.raw"}).content
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return f"텍스트 파일이 아니다: {path}", True
        if len(text) > MAX_TOOL_OUTPUT_CHARS:
            return text[:MAX_TOOL_OUTPUT_CHARS] + f"\n\n[파일이 길어 앞 {MAX_TOOL_OUTPUT_CHARS}자만 보여 준다]", False
        return text, False
    except (ValueError, KeyError) as e:
        return f"잘못된 요청: {e}", True
    except requests.RequestException as e:
        return f"읽기 실패: {e}", True


def call_claude(gh: GitHub, pr: PullRequest, files: list[ChangedFile], usage: Usage) -> dict:
    client = anthropic.Anthropic()
    system = build_system([f.path for f in pr.files])
    messages: list[dict] = [{"role": "user", "content": build_user_message(pr, files)}]

    for turn in range(MAX_TURNS):
        last_turn = turn == MAX_TURNS - 1
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            thinking={"type": "adaptive"},
            output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
            cache_control={"type": "ephemeral"},
            system=system,
            tools=TOOLS,
            # 마지막 턴에는 도구를 막아 결과를 내게 한다
            tool_choice={"type": "none"} if last_turn else {"type": "auto"},
            messages=messages,
        )
        usage.add(response.usage)
        print(f"[claude] turn {turn + 1}: stop={response.stop_reason} model={response.model} {usage}")

        if response.stop_reason == "refusal":
            category = getattr(response.stop_details, "category", None) if response.stop_details else None
            raise ReviewSkipped(f"모델이 리뷰를 거절했다(category={category})")
        if response.stop_reason == "max_tokens":
            raise ReviewSkipped("응답이 출력 한도에서 잘렸다")
        if response.stop_reason == "tool_use":
            messages.append({"role": "assistant", "content": response.content})
            results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                output, is_error = run_tool(gh, pr.head_sha, block.name, block.input)
                arg = block.input.get("path", block.input.get("pattern", ""))
                print(f"[tool] {block.name}({arg}) error={is_error} chars={len(output)}")
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": output, "is_error": is_error})
            messages.append({"role": "user", "content": results})
            continue

        text = next((b.text for b in reversed(response.content) if b.type == "text"), None)
        if text is None:
            raise ReviewSkipped(f"결과 JSON이 없다(stop={response.stop_reason})")
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise ReviewSkipped(f"결과 JSON을 읽지 못했다: {e}") from e

    raise ReviewSkipped(f"{MAX_TURNS}턴 안에 리뷰를 끝내지 못했다")


def explain_api_error(error: anthropic.APIError) -> str:
    """API 에러를 요약 코멘트에 남길 문장으로 바꾼다."""
    if isinstance(error, anthropic.AuthenticationError):
        return "API 키 인증 실패(키 폐기 등 확인 필요)"
    if isinstance(error, anthropic.PaymentRequiredError):
        return "API 크레딧 부족으로 리뷰 생략"
    if isinstance(error, (anthropic.EnforcedSpendLimitReachedError, anthropic.ContractSpendLimitReachedError)):
        return "API 사용 한도 초과로 리뷰 생략"
    if isinstance(error, anthropic.BadRequestError):
        # workspace spend limit과 크레딧 부족은 400 invalid_request_error로 온다
        message = str(error).lower()
        if "spend limit" in message or "credit" in message:
            return "API 사용 한도·크레딧 부족으로 리뷰 생략"
        return f"API 요청 오류: {error.message}"
    if isinstance(error, anthropic.RateLimitError):
        return "API 요청 한도 초과. 잠시 뒤 재리뷰를 요청한다"
    if isinstance(error, anthropic.APIStatusError):
        return f"API 오류({error.status_code}). 잠시 뒤 재리뷰를 요청한다"
    return "API 연결 실패. 잠시 뒤 재리뷰를 요청한다"


# ---------------------------------------------------------------------------
# 결과 정리


@dataclass
class Finding:
    severity: str
    path: str
    line: int
    body: str
    rule: str | None
    inline: bool = False


@dataclass
class Review:
    pr: PullRequest
    run_id: str
    allowed: bool
    allowed_reason: str
    ci: str = "pending"
    summary: str = ""
    findings: list[Finding] = field(default_factory=list)
    skipped: str | None = None
    notices: list[str] = field(default_factory=list)

    @property
    def serious(self) -> int:
        return sum(f.severity in INLINE_SEVERITIES for f in self.findings)

    @property
    def verdict(self) -> tuple[str, str]:
        """(최종 판단, check 결과)"""
        if self.skipped:
            return "본인 재확인", "neutral"
        if self.serious or self.ci == "fail":
            return "수정 필요", "failure"
        if self.allowed and self.ci == "pass":
            return "머지 가능", "success"
        return "본인 재확인", "neutral"


def place_findings(raw: list[dict], files: list[ChangedFile]) -> list[Finding]:
    """심각도와 diff 위치를 확인해 인라인으로 남길 지적을 고른다."""
    lines_by_path = {f.path: f.commentable_lines() for f in files}
    findings = []
    for item in raw:
        if item.get("severity") not in SEVERITIES:
            continue
        body = str(item.get("body", "")).strip()
        if not body:
            continue
        if len(body) > MAX_FINDING_BODY_CHARS:
            body = body[:MAX_FINDING_BODY_CHARS] + " …"
        finding = Finding(
            severity=item["severity"],
            path=str(item.get("path", "")),
            line=int(item.get("line") or 0),
            body=body,
            rule=item.get("rule") or None,
        )
        finding.inline = (finding.severity in INLINE_SEVERITIES
                          and finding.line in lines_by_path.get(finding.path, set()))
        findings.append(finding)
    findings.sort(key=lambda f: SEVERITIES.index(f.severity))
    return findings


def marker(**values) -> str:
    return "<!-- ai-review " + " ".join(f"{k}={v}" for k, v in values.items()) + " -->"


def inline_body(review: Review, finding: Finding) -> str:
    rule = f"\n\n근거: `{finding.rule}`" if finding.rule else ""
    return (f"**{finding.severity}** {finding.body}{rule}\n\n"
            + marker(severity=finding.severity, rule=finding.rule or "-", run=review.run_id))


def render_summary(review: Review) -> str:
    verdict, _ = review.verdict
    counts = " · ".join(f"{s} {sum(f.severity == s for f in review.findings)}" for s in SEVERITIES)
    ci_text = {"pass": "통과", "fail": "실패", "pending": "진행 중"}[review.ci]

    out = ["## 리뷰매숑이 AI 리뷰", ""]
    out += [f"> ⚠️ {n}" for n in review.notices] + ([""] if review.notices else [])
    out += ["### 01 변경 내용", review.summary or "-", "", "### 02 심각도별 결과"]
    if review.skipped:
        out.append(f"자동 리뷰를 하지 못했다: {review.skipped}")
    else:
        out.append(counts)
        for f in review.findings:
            where = f"`{f.path}:{f.line}`" if f.line else f"`{f.path}`"
            if f.inline:
                out.append(f"- ({f.severity}) {where} 인라인 코멘트 참고")
                continue
            rule = f" (근거: `{f.rule}`)" if f.rule else ""
            body = f.body.replace("\n", "\n  ")
            out.append(f"- ({f.severity}) {where}{rule}\n  {body}\n  "
                       + marker(severity=f.severity, rule=f.rule or "-", run=review.run_id))
    serious = "확인 못 함" if review.skipped else (f"Critical·High {review.serious}건" if review.serious else "없음")
    out += [
        "",
        f"### 03 최종 판단: {verdict}",
        f"- ① 허용 변경: {'예' if review.allowed else '아니오'} ({review.allowed_reason})",
        f"- ② 자동 검사: {ci_text}",
        f"- ③ 심각한 문제: {serious}",
        "",
        f"<sub>리뷰 기준 커밋 {review.pr.head_sha[:7]} · 재리뷰는 `@리뷰매숑이 review` 코멘트로 요청한다</sub>",
        "",
        # workflow_run 재판정이 ①③을 다시 읽는 마커
        f"{SUMMARY_MARKER} sha={review.pr.head_sha} allowed={int(review.allowed)} "
        f"serious={review.serious} skipped={int(bool(review.skipped))} run={review.run_id} -->",
    ]
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 게시


def publish(gh: GitHub, review: Review) -> None:
    pr = review.pr
    inline = [f for f in review.findings if f.inline]
    if inline:
        try:
            gh.send("POST", f"pulls/{pr.number}/reviews", {
                "commit_id": pr.head_sha,
                "event": "COMMENT",
                "comments": [{"path": f.path, "line": f.line, "side": "RIGHT",
                              "body": inline_body(review, f)} for f in inline],
            })
        except RuntimeError as e:
            print(f"[publish] 인라인 게시 실패, 요약으로 옮긴다: {e}")
            for f in inline:
                f.inline = False

    body = render_summary(review)
    existing = next(
        (c for c in gh.get_all(f"issues/{pr.number}/comments")
         if c["user"]["type"] == "Bot" and SUMMARY_MARKER in (c.get("body") or "")),
        None,
    )
    if existing:
        gh.send("PATCH", f"issues/comments/{existing['id']}", {"body": body})
    else:
        gh.send("POST", f"issues/{pr.number}/comments", {"body": body})

    verdict, conclusion = review.verdict
    gh.send("POST", "check-runs", {
        "name": CHECK_NAME,
        "head_sha": pr.head_sha,
        "status": "completed",
        "conclusion": conclusion,
        "output": {"title": verdict, "summary": body},
    })
    print(f"[publish] 인라인 {sum(f.inline for f in review.findings)}건, 요약 갱신, {CHECK_NAME}={conclusion}")


def print_dry_run(review: Review) -> None:
    verdict, conclusion = review.verdict
    for f in review.findings:
        if f.inline:
            print(f"\n=== 인라인 {f.path}:{f.line} ===\n{inline_body(review, f)}")
    print(f"\n=== 요약 코멘트 ===\n{render_summary(review)}")
    print(f"\n=== {CHECK_NAME} 체크: {conclusion} ({verdict}) ===")


# ---------------------------------------------------------------------------


def key_expiry_notice(review: Review) -> None:
    """만료일 variable로 키 만료를 판정한다. 만료됐으면 ReviewSkipped."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise ReviewSkipped("ANTHROPIC_API_KEY 시크릿이 없어 리뷰 생략")
    raw = os.environ.get("ANTHROPIC_API_KEY_EXPIRES_AT", "").strip()
    if not raw:
        return
    try:
        expires = dt.date.fromisoformat(raw)
    except ValueError:
        review.notices.append(f"ANTHROPIC_API_KEY_EXPIRES_AT 형식이 잘못됐다: {raw}")
        return
    days = (expires - dt.datetime.now(KST).date()).days
    if days <= 0:
        raise ReviewSkipped(f"API 키 만료({raw})로 리뷰 생략. 키와 만료일 variable을 함께 교체한다")
    if days <= KEY_EXPIRY_WARN_DAYS:
        review.notices.append(f"API 키 만료 D-{days}({raw}), 교체 필요")


def review_pull_request(gh: GitHub, number: int, run_id: str) -> Review:
    pr = fetch_pull_request(gh, number)
    types = [classify(f) for f in pr.files]
    allowed = bool(types) and all(types)
    if allowed:
        reason = ", ".join(sorted({TYPE_LABELS[t] for t in types}))
    else:
        reason = "기능 코드 변경"
    review = Review(pr=pr, run_id=run_id, allowed=allowed, allowed_reason=reason)
    review.ci = ci_status(gh, pr.head_sha)

    if allowed and set(types) <= NO_CLAUDE_TYPES:
        review.summary = f"{reason}. 자동 리뷰 대상이 아니다."
        return review

    files = [f for f in pr.files if not f.excluded_from_size]
    changed = sum(f.changed_lines for f in files)
    print(f"[collect] files={len(pr.files)} reviewed={len(files)} changed_lines={changed} ci={review.ci}")
    try:
        if len(files) > MAX_CHANGED_FILES or changed > MAX_CHANGED_LINES:
            raise ReviewSkipped(f"범위가 커서 자동 리뷰 생략(파일 {len(files)}개, {changed}줄)")
        key_expiry_notice(review)
        usage = Usage()
        try:
            result = call_claude(gh, pr, files, usage)
        except anthropic.APIError as e:
            print(f"[claude] {type(e).__name__}: {e}")
            raise ReviewSkipped(explain_api_error(e)) from e
        finally:
            print(f"[usage] {usage}")
        review.summary = str(result.get("summary", "")).strip()
        review.findings = place_findings(result.get("findings", []), pr.files)
    except ReviewSkipped as e:
        review.skipped = str(e)
    return review


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--pr", type=int, default=int(os.environ.get("PR_NUMBER") or 0))
    parser.add_argument("--dry-run", action="store_true", help="게시하지 않고 결과만 출력한다")
    args = parser.parse_args()
    if not args.repo or not args.pr:
        parser.error("--repo와 --pr이 필요하다")

    gh = GitHub(os.environ["GITHUB_TOKEN"], args.repo)
    run_id = os.environ.get("GITHUB_RUN_ID", "local")
    review = review_pull_request(gh, args.pr, run_id)
    if args.dry_run:
        print_dry_run(review)
    else:
        publish(gh, review)
    return 0


if __name__ == "__main__":
    sys.exit(main())
