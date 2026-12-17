"""카드 조립·검증·정렬.

카드에 들어가는 6가지: 질문(40자), 기한(why_now), 선택지 3개, 기본값, 되돌리기 비용, 근거 1개.
검증기 규칙
  - 근거가 없으면 recommendation = None (추천 없이 질문만)
  - confidence < 0.6 → 카드 대신 보류(R_LOW_CONFIDENCE)
  - question이 40자를 넘으면 잘라 쓰지 않고 보류
정렬: ① 기한 임박 ② 룰 우선순위(priority) ③ rule_id.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .budget import deferral_entry, deferral_time
from .dedupe import check_key
from .models import MAX_QUESTION_CHARS, Card, Choice, Event, Evidence, Profile, Rule

MIN_CONFIDENCE = 0.6


@dataclass
class DraftIssue:
    event_id: str
    reason: str


@dataclass
class Selection:
    cards: list[Card] = field(default_factory=list)
    deferred: list[dict[str, Any]] = field(default_factory=list)
    issues: list[DraftIssue] = field(default_factory=list)


def build_card(draft: dict[str, Any], event: Event, rule: Rule) -> tuple[Card | None, str]:
    """판단 노드의 초안 → 검증된 Card. 실패하면 (None, 사유)."""
    confidence = float(draft.get("confidence", 1.0))
    if confidence < MIN_CONFIDENCE:
        return None, "R_LOW_CONFIDENCE"

    evidence = [
        Evidence(url=e.get("url") or rule.source_url, quote=e.get("quote", ""))
        for e in draft.get("evidence") or []
        if (e.get("quote") or "").strip()
    ]
    choices = [
        Choice(id=c["id"], label=c["label"], effect=c.get("effect", ""), cost=c.get("cost", ""))
        for c in draft.get("choices") or []
    ]
    if not choices:
        return None, "missing_choices"
    if not any(c.id == "approve" for c in choices):
        return None, "missing_approve"

    question = " ".join(str(draft.get("question", "")).split())
    if not question or len(question) > MAX_QUESTION_CHARS:
        return None, "question_too_long"

    try:
        card = Card(
            card_id="",
            event_id=event.event_id,
            rule_id=rule.rule_id,
            check_key=check_key(event.scope.project_id or event.event_id, rule.rule_id),
            domain=rule.domain,
            axis=rule.axis,
            priority=rule.priority,
            question=question,
            why_now=str(draft.get("why_now", "")),
            choices=choices,
            default_outcome=str(draft.get("default_outcome", "")),
            undo_cost=str(draft.get("undo_cost", "확인 필요")),
            evidence=evidence,
            recommendation=str(draft["recommendation"]) if draft.get("recommendation") else None,
            warning=bool(draft.get("warning", False)),
            action=str(draft.get("action", "noop")),
            confidence=confidence,
            default_proceeds=bool(draft.get("default_proceeds", False)),
        )
    except ValueError:
        return None, "schema_invalid"

    if not card.evidence:
        # 근거 인용을 못 찾으면 추천을 비운다. 추측하지 않는다.
        card.recommendation = None
    return card, ""


def rank_key(card: Card, event: Event) -> tuple:
    deadline = event.deadline or datetime.max.replace(tzinfo=event.received_at.tzinfo)
    return (deadline, card.priority, card.rule_id)


def select(
    drafts: list[tuple[Card, Event]],
    cards_max: int,
    now: datetime,
    profile: Profile,
) -> Selection:
    """정렬 후 상한까지만 보여주고, 넘친 카드는 이월한다(드롭 아님)."""
    selection = Selection()
    ordered = sorted(drafts, key=lambda pair: rank_key(pair[0], pair[1]))
    ask_at = deferral_time(now, profile)
    for index, (card, _event) in enumerate(ordered):
        card.card_id = f"card_{index + 1:02d}"
        if index < cards_max:
            card.rank = index + 1
            selection.cards.append(card)
        else:
            card.rank = index + 1
            selection.deferred.append(
                deferral_entry(
                    card.card_id, card.event_id, card.check_key, card.rule_id, card.question, ask_at
                )
            )
    return selection
