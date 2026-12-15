"""중복 접기 — content_hash + 원장(ledger) 대조.

같은 사건이 두 번 들어오면 두 번째는 `R_DUP`으로 접는다. 카드가 두 장이 되지 않는다.
단, 아직 결정되지 않은 카드(보류·미결)는 중복이 아니라 '이월'이다. 사라지면 안 된다.
사용자가 '버림'을 고른 사건은 `R_USER_REJECTED`로 남아 다시 묻지 않는다.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import Event

LEDGER_VERSION = 1


def content_hash(event: Event) -> str:
    """사건의 정체성을 만드는 값. 제목·본문·기한·effects가 같으면 같은 사건이다."""
    payload = "|".join(
        [
            event.source,
            event.title,
            event.body,
            event.deadline.isoformat() if event.deadline else "",
            json.dumps(event.effects.audit(), sort_keys=True, ensure_ascii=False),
        ]
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def empty_ledger() -> dict[str, Any]:
    return {"version": LEDGER_VERSION, "events": {}, "hashes": {}}


def load_ledger(path: Path) -> dict[str, Any]:
    if not path.exists():
        return empty_ledger()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, OSError):
        return empty_ledger()
    data.setdefault("events", {})
    data.setdefault("hashes", {})
    return data


def save_ledger(path: Path, ledger: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(ledger, fh, ensure_ascii=False, indent=2, sort_keys=True)
    tmp.replace(path)


@dataclass
class DupResult:
    event: Event
    state: str  # new | dup | carry | rejected
    first_event_id: str | None = None


def _entry_for(ledger: dict[str, Any], event: Event) -> dict[str, Any] | None:
    event_id = ledger.get("hashes", {}).get(event.content_hash)
    if event_id:
        return ledger["events"].get(event_id)
    return ledger["events"].get(event.event_id)


def _classify_known(entry: dict[str, Any]) -> str:
    approval = (entry.get("approval") or "").lower()
    if approval == "rejected":
        return "rejected"
    if entry.get("label") == "DECISION_CARD" and approval in {"pending", "held", ""}:
        return "carry"  # 미결 카드는 다음 실행에서도 카드다
    return "dup"  # 처리 완료·자동 제외·이미 승인 실행


def dedupe(events: Iterable[Event], ledger: dict[str, Any]) -> list[DupResult]:
    results: list[DupResult] = []
    batch_seen: dict[str, str] = {}
    for event in events:
        if event.content_hash in batch_seen:
            results.append(DupResult(event=event, state="dup", first_event_id=batch_seen[event.content_hash]))
            continue
        batch_seen.setdefault(event.content_hash, event.event_id)
        entry = _entry_for(ledger, event)
        if entry is None:
            results.append(DupResult(event=event, state="new", first_event_id=event.event_id))
            continue
        results.append(
            DupResult(
                event=event,
                state=_classify_known(entry),
                first_event_id=entry.get("event_id", event.event_id),
            )
        )
    return results


def record(
    ledger: dict[str, Any],
    event: Event,
    *,
    label: str,
    reason_code: str | None,
    card_id: str | None,
    approval: str,
    action_status: str,
    first_seen: datetime,
    resurfaced: int = 0,
) -> None:
    """원장 1건을 갱신한다. 같은 해시는 한 줄로 유지한다(카드가 두 장이 되지 않게)."""
    key = ledger["hashes"].get(event.content_hash) or event.event_id
    existing = ledger["events"].get(key, {})
    ledger["hashes"][event.content_hash] = key
    ledger["events"][key] = {
        "event_id": event.event_id,
        "content_hash": event.content_hash,
        "title": event.title,
        "first_seen": existing.get("first_seen", first_seen.isoformat()),
        "last_seen": first_seen.isoformat(),
        "label": label,
        "reason_code": reason_code,
        "card_id": card_id,
        "approval": approval,
        "action_status": action_status,
        "resurfaced": resurfaced,
    }


def mark_rejected(ledger: dict[str, Any], event: Event, now: datetime, card_id: str | None) -> None:
    record(
        ledger,
        event,
        label="AUTO_DROP",
        reason_code="R_USER_REJECTED",
        card_id=card_id,
        approval="rejected",
        action_status="default_proceeded",
        first_seen=now,
    )
