"""확인 예산 — 한 번에 올리는 확인 카드 수를 계산한다.

체크 항목이 12개면 실무자는 다시 "무엇부터 체크할까"를 고민해야 하고, 그 순간 에이전트는
또 하나의 할 일 목록이 된다. 그래서 한 번에 볼 카드 수를 오늘 남은 시간과 피로도로 계산한다.

    available_min = 오늘 남아 있는 시간(분)
    raw           = available_min // per_card_min
    fatigue       = 1.0 (12시 이전) | 0.7 (12시 이후) | 0.5 (21시 이후 또는 전날 전부 보류)
    budget        = clamp(round(raw × fatigue), 0, max_cards)

상한을 넘은 카드는 **드롭이 아니라 이월**이다. `R_BUDGET`으로 원장에 남고 다음 브리핑 시각을
`deferred.json`에 남긴다. 기한이 `stage_notice_days`보다 멀면 오늘 묻지 않고 예약만 한다.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .models import Profile


def next_briefing(now: datetime, at: str = "07:00", not_before: datetime | None = None) -> datetime:
    """다음 브리핑 시각. `now`보다 뒤, `not_before`가 있으면 그 뒤의 첫 브리핑."""
    hh, mm = (int(x) for x in at.split(":"))
    floor = max(now, not_before) if not_before else now
    candidate = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    while candidate <= floor:
        candidate += timedelta(days=1)
    return candidate


def card_budget(
    now: datetime,
    available_min: int,
    profile: Profile,
    *,
    yesterday_all_held: bool = False,
    override: int | None = None,
) -> dict[str, Any]:
    free = max(0, available_min)
    raw = free // max(1, profile.per_card_min)
    fatigue = 1.0 if now.hour < 12 else 0.7
    if now.hour >= 21 or yesterday_all_held:
        fatigue = 0.5
    natural = max(0, min(round(raw * fatigue), profile.max_cards))
    cards_max = natural if override is None else max(0, min(int(override), profile.max_cards))
    return {
        "available_min": available_min,
        "free_min": free,
        "per_card_min": profile.per_card_min,
        "raw": raw,
        "fatigue": fatigue,
        "natural": natural,
        "cards_max": cards_max,
        "override": override,
    }


def deferral_time(now: datetime, profile: Profile) -> datetime:
    return next_briefing(now, profile.briefing_at)


def deferral_entry(
    card_id: str, event_id: str, check_key: str, rule_id: str, question: str, ask_at: datetime
) -> dict[str, Any]:
    return {
        "card_id": card_id,
        "event_id": event_id,
        "check_key": check_key,
        "rule_id": rule_id,
        "question": question,
        "reason_code": "R_BUDGET",
        "next_ask_at": ask_at.isoformat(),
    }


def hold_time(now: datetime, deadline: datetime | None, profile: Profile) -> datetime:
    """보류: 다음 브리핑과 '기한 − 1시간' 중 이른 쪽."""
    candidates = [next_briefing(now, profile.briefing_at)]
    if deadline is not None:
        candidates.append(deadline - timedelta(hours=1))
    future = [c for c in candidates if c > now]
    return min(future) if future else candidates[0]
