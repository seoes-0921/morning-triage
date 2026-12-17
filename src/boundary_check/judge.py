"""판단 노드 — Deep Agents가 맡는 지점은 '문안'뿐이다.

판단 노드에 주는 도구는 읽기 4종뿐이다(`read_source`, `read_rule`, `read_ledger`,
`read_profile`). 쓰기 도구가 없다. 그래서 프롬프트로 "하지 마"라고 부탁하지 않아도
발주·계약·지급이 조용히 지나갈 수 없다. 실행은 확인 카드(interrupt) 뒤 commit 노드가 한다.

재현 모드에서는 모델을 부르지 않고 `fixtures/llm/cards.json`의 기록을 쓰며,
`read_source`는 `fixtures/pages/`를 읽는다. 인용 검증은 재현 모드에서도 실제로 한다.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import rag
from .cards import DraftIssue, build_card
from .dedupe import check_key
from .models import Card, Event, Evidence, Profile, Rule

DEFAULT_MODEL = os.environ.get("BOUNDARY_CHECK_MODEL", "anthropic:claude-sonnet-4-5")

JUDGE_PROMPT = """너는 '업무 바운더리 체크리스트'의 문안 작성 노드다. 어떤 체크 항목이 지금 단계에 걸리는지는 이미 규칙이 끝냈다.

① 판정을 바꾸지 말고 문안만 쓴다. 항목을 더하거나 빼지 않는다.
② 근거 인용을 원문에서 찾지 못하면 recommendation을 null로 둔다. 추측하지 않는다.
③ 질문은 40자 이내 한 문장. 무엇을 확인할지 하나만 묻는다.
④ 기본값과 되돌리기 비용은 원문에 있는 것만 쓴다. 없으면 "확인 필요"로 적는다.
⑤ 근거는 search_regulations로 규정 조항을, search_org_chart로 소관 부서를 찾아 `chunk_id`·`article`·`dept`와 함께 적는다. 검색 결과에 없는 조항 번호를 만들지 않는다.
"""

SUBAGENT_PROMPT = """긴 규정·분장표 원문에서 질문 하나에 필요한 조문·문장만 그대로 인용해 돌려준다.
원문에 없는 값은 null로 둔다. 추측해서 채우지 않는다."""

CARD_SCHEMA_HINT = """다음 JSON 하나만 출력한다.
{"question": "...", "why_now": "...", "choices": [{"id":"approve","label":"...","effect":"...","cost":"..."},
 {"id":"hold","label":"...","effect":"..."}, {"id":"discard","label":"...","effect":"..."}],
 "default_outcome": "...", "undo_cost": "...", "evidence": [{"url": "...", "quote": "...",
 "chunk_id": "REG-CONTRACT#제11조", "article": "제11조", "dept": "..."}],
 "recommendation": null, "action": "record_confirm|prepare_payment_request|noop",
 "default_proceeds": false, "confidence": 0.0}
"""


# --------------------------------------------------------------------------- #
# 읽기 도구 4종
# --------------------------------------------------------------------------- #
def load_page_index(root: Path) -> dict[str, str]:
    path = root / "fixtures" / "pages" / "index.json"
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def read_page(url: str, root: Path, replay: bool) -> str:
    """read_source의 구현. 없으면 빈 문자열 — 없는 내용을 지어내지 않는다."""
    index = load_page_index(root)
    filename = index.get(url)
    if filename:
        path = root / "fixtures" / "pages" / filename
        if path.exists():
            return path.read_text(encoding="utf-8")
    if replay:
        return ""
    try:
        import httpx

        from .collect import mask_text

        resp = httpx.get(url, timeout=5.0)
        resp.raise_for_status()
        return mask_text(resp.text)
    except Exception:  # 원문을 못 읽으면 카드에 "확인 필요"로 남긴다
        return ""


def build_tools(
    root: Path, replay: bool, profile: Profile, ledger: dict[str, Any], rules: list[Rule]
) -> list[Any]:
    """LangChain 도구 — 읽기 4종 + 조직도·내부규정 RAG 검색 2종. 모두 읽기 전용이다."""
    from langchain_core.tools import tool

    rules_by_id = {r.rule_id: r for r in rules}

    @tool
    def read_source(url: str) -> str:
        """사내 분장표·규정·법령 발췌 원문을 읽는다."""
        return read_page(url, root, replay) or "(원문 없음)"

    @tool
    def read_rule(rule_id: str) -> str:
        """룰셋에서 체크 항목의 정의(도메인·제목·근거 URL)를 읽는다."""
        rule = rules_by_id.get(rule_id)
        return rule.model_dump_json() if rule else "{}"

    @tool
    def read_ledger(key: str) -> str:
        """이전 체크 상태(확인 완료·해당 없음·미결)를 읽는다."""
        entry = (ledger.get("checks") or {}).get(key)
        return json.dumps(entry or {}, ensure_ascii=False)

    @tool
    def read_profile() -> str:
        """목표·선호·이력을 읽는다(쓰기 불가)."""
        return json.dumps(profile.model_dump(), ensure_ascii=False)

    @tool
    def search_regulations(query: str) -> str:
        """조직도·내부규정 색인에서 규정 조항을 찾는다. 결과마다 chunk_id·조항 번호·소관 부서가 붙는다."""
        hits = rag.search(query, root=root, index=rag.INDEX_REGULATIONS, k=3, min_score=1.0)
        return json.dumps([citation.as_evidence() | {"score": citation.score} for citation in hits], ensure_ascii=False)

    @tool
    def search_org_chart(query: str) -> str:
        """업무분장표(조직도) 색인에서 이 일의 소관 부서를 찾는다."""
        hits = rag.search(query, root=root, index=rag.INDEX_ORG, k=3, min_score=1.0)
        return json.dumps([citation.as_evidence() | {"score": citation.score} for citation in hits], ensure_ascii=False)

    return [read_source, read_rule, read_ledger, read_profile, search_regulations, search_org_chart]


def build_agent(
    root: Path, replay: bool, profile: Profile, ledger: dict[str, Any], rules: list[Rule]
) -> Any:
    """deepagents 0.x 시그니처: (model, tools, *, system_prompt, subagents, ...)."""
    from deepagents import create_deep_agent

    tools = build_tools(root, replay, profile, ledger, rules)
    read_source = tools[0]
    return create_deep_agent(
        model=DEFAULT_MODEL,
        tools=tools,  # 쓰기 도구 없음 — 읽기 4종 + RAG 검색 2종
        system_prompt=JUDGE_PROMPT,
        subagents=[
            {
                "name": "source_verifier",
                "description": "긴 규정·분장표 원문에서 질문 하나에 필요한 문장만 그대로 인용해 돌려준다.",
                "system_prompt": SUBAGENT_PROMPT,
                "tools": [read_source, tools[4], tools[5]],
            }
        ],
    )


# --------------------------------------------------------------------------- #
# 재현 모드 — 기록된 카드 초안
# --------------------------------------------------------------------------- #
def load_fixture_drafts(root: Path) -> dict[str, Any]:
    path = root / "fixtures" / "llm" / "cards.json"
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return data.get("cards", {})


def fixture_key(event: Event, rule: Rule) -> str:
    return f"{event.event_id}::{rule.rule_id}"


def _extract_json(text: str) -> dict[str, Any] | None:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


def live_draft(
    agent: Any, event: Event, rule: Rule, profile: Profile, citations: list[dict[str, Any]] | None = None
) -> dict[str, Any] | None:
    """실 실행 — 모델은 문안만 쓴다. 실패하면 None(→ 보류)."""
    searched_lines = []
    for item in citations or []:
        quote = item.get("quote") or ""
        dept = item.get("dept") or "-"
        searched_lines.append(
            f"- [{item.get('chunk_id')}] {item.get('doc')} {item.get('article')} (소관: {dept}) \"{quote}\""
        )
    searched = "\n".join(searched_lines)
    prompt = (
        f"업무 이벤트: {event.title}\n본문: {event.body}\n"
        f"scope: {json.dumps(event.scope.audit(), ensure_ascii=False)}\n"
        f"기한: {event.deadline.isoformat() if event.deadline else '없음'}\n"
        f"걸린 체크 항목: {rule.rule_id} · {rule.domain} · {rule.title}\n"
        f"근거 원문 URL: {rule.source_url}\n"
        f"규정 색인 검색 결과(먼저 검색된 조항 — 이 번호만 인용한다):\n{searched or '(검색 결과 없음)'}\n"
        f"프로필 이력: {json.dumps(profile.history, ensure_ascii=False)}\n\n{CARD_SCHEMA_HINT}"
    )
    try:
        result = agent.invoke({"messages": [{"role": "user", "content": prompt}]})
    except Exception:  # 모델 실패는 카드 실패로 남기고 보류한다
        return None
    messages = result.get("messages", [])
    if not messages:
        return None
    draft = _extract_json(str(messages[-1].content))
    if draft is None:
        return None
    draft.setdefault("action", "noop")
    return draft


# --------------------------------------------------------------------------- #
# 인용 검증과 조립
# --------------------------------------------------------------------------- #
@dataclass
class JudgeOutput:
    pairs: list[tuple[Card, Event]] = field(default_factory=list)
    tools_called: dict[str, list[str]] = field(default_factory=dict)
    issues: list[DraftIssue] = field(default_factory=list)


def verify_quote(quote: str, event: Event, rule: Rule, root: Path, chunk_id: str = "") -> bool:
    """근거 인용이 실제 원문에 있는지 확인한다. 없으면 근거에서 뺀다.

    RAG 인용은 `chunk_id`가 가리키는 조항 본문과 대조한다 — 조항 번호와 문장이 함께 맞아야 한다.
    발췌 인용은 기존대로 규칙의 원문 페이지와 사건 본문에서 찾는다.
    """
    needle = " ".join(quote.split())
    if not needle:
        return False
    if chunk_id:
        body = " ".join(rag.chunk_text(chunk_id, root).split())
        if not body:
            return False
        return needle in body or (len(needle) >= 20 and needle[:20] in body)
    page = read_page(rule.source_url, root, replay=True)
    haystack = " ".join((page + " " + event.text).split())
    if needle in haystack:
        return True
    # 원문 표기가 조금 달라도 문장 앞부분 20자로 대조한다.
    return len(needle) >= 20 and needle[:20] in haystack


def _merge_citations(
    card: Card, event: Event, rule: Rule, citations: list[dict[str, Any]], root: Path
) -> None:
    """색인에서 찾은 조항 인용을 카드 근거에 붙인다. 원문에 없는 인용은 붙이지 않는다."""
    seen = {e.chunk_id for e in card.evidence if e.chunk_id}
    merged = list(card.evidence)
    for item in citations:
        chunk_id = str(item.get("chunk_id") or "")
        if not chunk_id or chunk_id in seen:
            continue
        evidence = Evidence(
            url=str(item.get("url") or ""),
            quote=str(item.get("quote") or ""),
            chunk_id=chunk_id,
            doc=str(item.get("doc") or ""),
            article=str(item.get("article") or ""),
            dept=str(item.get("dept") or ""),
            source=str(item.get("source") or ""),
        )
        if not verify_quote(evidence.quote, event, rule, root, chunk_id=chunk_id):
            continue
        merged.append(evidence)
        seen.add(chunk_id)
    card.evidence = merged


def judge(
    candidates: list[dict[str, Any]],
    profile: Profile,
    ledger: dict[str, Any],
    *,
    root: Path,
    replay: bool,
    rules: list[Rule] | None = None,
) -> JudgeOutput:
    """candidates: [{"event": Event, "rule": Rule, "citations": [...]}, ...]"""
    output = JudgeOutput()
    fixtures = load_fixture_drafts(root) if replay else {}
    rules = rules or []
    agent = None if replay else build_agent(root, replay, profile, ledger, rules)

    for candidate in candidates:
        event: Event = candidate["event"]
        rule: Rule = candidate["rule"]
        citations: list[dict[str, Any]] = list(candidate.get("citations") or [])
        ck = check_key(event.scope.project_id or event.event_id, rule.rule_id)
        if replay:
            draft = fixtures.get(fixture_key(event, rule))
            if draft is None:
                output.issues.append(DraftIssue(ck, "no_fixture"))
                continue
        else:
            draft = live_draft(agent, event, rule, profile, citations)
            if draft is None:
                output.issues.append(DraftIssue(ck, "R_LOW_CONFIDENCE"))
                continue

        card, reason = build_card(draft, event, rule)
        if card is None:
            output.issues.append(DraftIssue(ck, reason))
            continue

        kept = [e for e in card.evidence if verify_quote(e.quote, event, rule, root, e.chunk_id)]
        if len(kept) != len(card.evidence):
            card.evidence = kept
            if not kept:
                card.recommendation = None
        _merge_citations(card, event, rule, citations, root)
        if not card.evidence:
            card.recommendation = None
        output.pairs.append((card, event))
        tools = list(draft.get("tools_called") or ["read_source"])
        for name, present in (
            ("search_regulations", any(item.get("source") == "regulations" for item in citations)),
            ("search_org_chart", any(item.get("source") == "org" for item in citations)),
        ):
            if present and name not in tools:
                tools.append(name)
        output.tools_called[ck] = tools
    return output


def trace_url() -> str | None:
    url = os.environ.get("LANGSMITH_TRACE_URL")
    return url or None


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
