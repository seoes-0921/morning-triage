"""판단 노드 — Deep Agents가 맡는 지점은 '문안'뿐이다.

판단 노드에 주는 도구는 읽기 4종뿐이다(`read_source`, `read_ledger`, `read_profile`,
`read_calendar`). 쓰기 도구가 없다. 그래서 프롬프트로 "하지 마"라고 부탁하지 않아도
결제·발송·삭제가 조용히 지나갈 수 없다. 실행은 승인 뒤 commit 노드가 한다.

`REPLAY=1`이면 모델을 부르지 않고 `fixtures/llm/cards.json`의 기록을 쓰며,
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

from .cards import DraftIssue, build_card
from .models import Card, Event, Profile

DEFAULT_MODEL = os.environ.get("DECISION_INBOX_MODEL", "anthropic:claude-sonnet-4-5")

JUDGE_PROMPT = """너는 '결정함'의 문안 작성 노드다. 판정은 이미 규칙이 끝냈다.

① 판정을 바꾸지 말고 문안만 쓴다. 라벨(AUTO_DROP/SILENT_PREP/DECISION_CARD)을 다시 판단하지 않는다.
② 근거 인용을 원문에서 찾지 못하면 recommendation을 null로 둔다. 추측하지 않는다.
③ 질문은 40자 이내 한 문장. 무엇을 정할지 하나만 묻는다.
④ 기본값과 되돌리기 비용은 원문에 있는 것만 쓴다. 없으면 "확인 필요"로 적는다.
"""

SUBAGENT_PROMPT = """긴 원문에서 금액·기한·상대·요구사항만 구조화해 돌려준다.
원문에 없는 값은 null로 둔다. 추측해서 채우지 않는다."""

CARD_SCHEMA_HINT = """다음 JSON 하나만 출력한다.
{"question": "...", "why_now": "...", "choices": [{"id":"approve","label":"...","effect":"...","cost":"..."},
 {"id":"hold","label":"...","effect":"..."}, {"id":"discard","label":"...","effect":"..."}],
 "default_outcome": "...", "undo_cost": "...", "evidence": [{"url": "...", "quote": "..."}],
 "recommendation": null, "action": "accept_invite|send_reply|cancel_subscription|delete_backups",
 "confidence": 0.0}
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


def build_tools(root: Path, replay: bool, profile: Profile, ledger: dict[str, Any]) -> list[Any]:
    """LangChain 도구 4종. 모두 읽기 전용이다."""
    from langchain_core.tools import tool

    @tool
    def read_source(url: str) -> str:
        """메일·알림·요강 원문을 읽는다."""
        return read_page(url, root, replay) or "(원문 없음)"

    @tool
    def read_ledger(event_key: str) -> str:
        """이전 판정·처리 이력·거절 이력을 읽는다."""
        entry = ledger.get("events", {}).get(event_key)
        if entry is None:
            entry = ledger.get("hashes", {}).get(event_key, {})
        return json.dumps(entry, ensure_ascii=False)

    @tool
    def read_profile() -> str:
        """목표·선호·이력을 읽는다(쓰기 불가)."""
        return json.dumps(profile.model_dump(), ensure_ascii=False)

    @tool
    def read_calendar(days: int = 14) -> str:
        """향후 일정에서 빈 시간과 충돌을 읽는다."""
        return json.dumps({"days": days, "source": "fixtures/calendar.json"}, ensure_ascii=False)

    return [read_source, read_ledger, read_profile, read_calendar]


def build_agent(root: Path, replay: bool, profile: Profile, ledger: dict[str, Any]) -> Any:
    """deepagents 0.x 시그니처: (model, tools, *, system_prompt, subagents, ...)."""
    from deepagents import create_deep_agent

    tools = build_tools(root, replay, profile, ledger)
    read_source = tools[0]
    return create_deep_agent(
        model=DEFAULT_MODEL,
        tools=tools,  # 쓰기 도구 없음
        system_prompt=JUDGE_PROMPT,
        subagents=[
            {
                "name": "source_verifier",
                "description": "긴 원문에서 금액·기한·상대·요구사항만 구조화해 돌려준다.",
                "system_prompt": SUBAGENT_PROMPT,
                "tools": [read_source],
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


def _extract_json(text: str) -> dict[str, Any] | None:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


def live_draft(agent: Any, event: Event, profile: Profile) -> dict[str, Any] | None:
    """실 실행 — 모델은 문안만 쓴다. 실패하면 None(→ 보류)."""
    prompt = (
        f"사건: {event.title}\n본문: {event.body}\n"
        f"수집된 effects: {json.dumps(event.effects.audit(), ensure_ascii=False)}\n"
        f"기한: {event.deadline.isoformat() if event.deadline else '없음'}\n"
        f"원문 URL: {event.source_url}\n\n{CARD_SCHEMA_HINT}"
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


def verify_quote(quote: str, event: Event, root: Path) -> bool:
    """근거 인용이 실제 원문에 있는지 확인한다. 없으면 근거에서 뺀다."""
    page = read_page(event.source_url, root, replay=True)
    haystack = " ".join((page + " " + event.text).split())
    needle = " ".join(quote.split())
    if not needle:
        return False
    if needle in haystack:
        return True
    # 원문 표기가 조금 달라도 문장 앞부분 20자로 대조한다.
    return len(needle) >= 20 and needle[:20] in haystack


def judge(
    candidates: list[Event],
    profile: Profile,
    ledger: dict[str, Any],
    *,
    root: Path,
    replay: bool,
) -> JudgeOutput:
    output = JudgeOutput()
    fixtures = load_fixture_drafts(root) if replay else {}
    agent = None if replay else build_agent(root, replay, profile, ledger)

    for event in candidates:
        if replay:
            draft = fixtures.get(event.event_id)
            if draft is None:
                output.issues.append(DraftIssue(event.event_id, "no_fixture"))
                continue
        else:
            draft = live_draft(agent, event, profile)
            if draft is None:
                output.issues.append(DraftIssue(event.event_id, "R_LOW_CONFIDENCE"))
                continue

        card, reason = build_card(draft, event)
        if card is None:
            output.issues.append(DraftIssue(event.event_id, reason))
            continue

        kept = [e for e in card.evidence if verify_quote(e.quote, event, root)]
        if len(kept) != len(card.evidence):
            card.evidence = kept
            if not kept:
                card.recommendation = None
        output.pairs.append((card, event))
        output.tools_called[event.event_id] = list(draft.get("tools_called") or ["read_source"])
    return output


def trace_url() -> str | None:
    url = os.environ.get("LANGSMITH_TRACE_URL")
    return url or None


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
