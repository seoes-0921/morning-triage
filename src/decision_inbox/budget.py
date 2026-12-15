"""인지 예산 — 카드 수를 계산한다.

카드가 12장이면 사람은 다시 "무엇부터 볼까"를 결정해야 하고, 그 순간 결정함은 알림판이 된다.
그래서 하루 카드 수를 오늘 남은 시간과 피로도로 계산한다.

    available_min = 캘린더 빈 시간 − 이동 − 식사
    raw           = available_min // per_card_min
    fatigue       = 1.0 (12시 이전) | 0.7 (12시 이후) | 0.5 (21시 이후 또는 전날 전부 보류)
    budget        = clamp(round(raw × fatigue), 0, max_cards)

상한을 넘은 카드는 **드롭이 아니라 이월**이다. `R_BUDGET`으로 원장에 남고 다음 질문 시각을
`deferred.json`에 남긴다.
"""

from __future__ import annotations

from collections.abc import Iterable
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


def free_minutes_today(now: datetime, busy: Iterable[tuple[datetime, datetime]] | None = None,
                       day_end: str = "23:00") -> int:
    """오늘 남은 빈 시간(분). 달력 사건이 없으면 지금부터 day_end까지 전부 빈 시간이다."""
    hh, mm = (int(x) for x in day_end.split(":"))
    end = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if end <= now:
        return 0
    total = int((end - now).total_seconds() // 60)
    busy_min = 0
    for start, stop in busy or []:
        lo, hi = max(start, now), min(stop, end)
        if hi > lo:
            busy_min += int((hi - lo).total_seconds() // 60)
    return max(0, total - busy_min)


def card_budget(
    now: datetime,
    available_min: int,
    profile: Profile,
    *,
    yesterday_all_held: bool = False,
    override: int | None = None,
) -> dict[str, Any]:
    free = max(0, available_min - profile.commute_min - profile.meal_min)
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


def deferral_entry(card_id: str, event_id: str, question: str, ask_at: datetime) -> dict[str, Any]:
    return {
        "card_id": card_id,
        "event_id": event_id,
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
