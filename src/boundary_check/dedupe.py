"""중복 접기와 원장(ledger).

원장은 두 가지를 기억한다.
1) events/hashes — 이미 본 업무 이벤트(content_hash). 같은 이벤트가 다시 들어오면 R_DUP.
   단, 그 이벤트로 올라간 체크 항목이 아직 열려 있으면(미결·보류·이월·예약) 중복이 아니라
   '이월(carry)'이다. 미결 항목은 사라지지 않는다.
2) checks — 사업|규칙 단위의 체크 항목 상태.
   pending / held / deferred / reserved → 아직 열림
   confirmed → 확인 완료(다시 묻지 않음)
   na → 해당 없음(다시 묻지 않음)

B1 회귀 방지: 중복 재수신(R_DUP)은 events/hashes만 갱신하고 checks를 절대 건드리지 않는다.
같은 content_hash의 원장 줄을 덮어쓰지도 않는다(처음 본 event_id를 그대로 둔다).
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

LEDGER_VERSION = 2

OPEN_STATUSES = {"pending", "held", "deferred", "reserved"}
CLOSED_STATUSES = {"confirmed", "na"}


def check_key(project_id: str, rule_id: str) -> str:
    """체크 항목의 원장 키 — 사업과 규칙의 쌍."""
    return f"{project_id or '-'}|{rule_id}"


def content_hash(event: Event) -> str:
    """사건의 정체성을 만드는 값. 출처·유형·제목·본문·기한·scope가 같으면 같은 사건이다."""
    payload = "|".join(
        [
            event.source,
            event.type,
            event.title,
            event.body,
            event.deadline.isoformat() if event.deadline else "",
            json.dumps(event.scope.audit(), sort_keys=True, ensure_ascii=False),
        ]
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def empty_ledger() -> dict[str, Any]:
    return {"version": LEDGER_VERSION, "events": {}, "hashes": {}, "checks": {}}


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
    data.setdefault("checks", {})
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
    state: str  # new | dup | carry
    first_event_id: str | None = None


def _has_open_check(ledger: dict[str, Any], event_id: str) -> bool:
    for entry in (ledger.get("checks") or {}).values():
        if entry.get("event_id") == event_id and entry.get("status") in OPEN_STATUSES:
            return True
    return False


def dedupe(events: Iterable[Event], ledger: dict[str, Any]) -> list[DupResult]:
    results: list[DupResult] = []
    batch_seen: dict[str, str] = {}
    for event in events:
        if event.content_hash in batch_seen:
            results.append(DupResult(event=event, state="dup", first_event_id=batch_seen[event.content_hash]))
            continue
        batch_seen.setdefault(event.content_hash, event.event_id)
        known_key = (ledger.get("hashes") or {}).get(event.content_hash)
        if known_key is None:
            results.append(DupResult(event=event, state="new", first_event_id=event.event_id))
            continue
        entry = (ledger.get("events") or {}).get(known_key, {})
        first_event_id = entry.get("event_id", event.event_id)
        state = "carry" if _has_open_check(ledger, first_event_id) else "dup"
        results.append(DupResult(event=event, state=state, first_event_id=first_event_id))
    return results


def record_event(ledger: dict[str, Any], event: Event, now: datetime) -> None:
    """이벤트 원장 1줄. 같은 content_hash의 기존 줄은 덮어쓰지 않는다(B1 회귀 방지)."""
    hashes = ledger.setdefault("hashes", {})
    events = ledger.setdefault("events", {})
    key = hashes.get(event.content_hash)
    if key is None:
        key = event.event_id
        hashes[event.content_hash] = key
        events[key] = {
            "event_id": event.event_id,
            "content_hash": event.content_hash,
            "title": event.title,
            "first_seen": now.isoformat(),
            "last_seen": now.isoformat(),
        }
        return
    existing = events.setdefault(
        key,
        {
            "event_id": event.event_id,
            "content_hash": event.content_hash,
            "title": event.title,
            "first_seen": now.isoformat(),
        },
    )
    existing["last_seen"] = now.isoformat()


def record_check(
    ledger: dict[str, Any],
    key: str,
    *,
    project_id: str,
    rule_id: str,
    event_id: str,
    status: str,
    card_id: str | None,
    now: datetime,
) -> None:
    """체크 항목 1개의 상태를 갱신한다. 닫힌 상태(confirmed/na)는 열린 상태로 되돌리지 않는다."""
    checks = ledger.setdefault("checks", {})
    current = checks.get(key, {})
    if current.get("status") in CLOSED_STATUSES and status in OPEN_STATUSES:
        status = current["status"]
    checks[key] = {
        **current,
        "project_id": project_id,
        "rule_id": rule_id,
        "event_id": event_id or current.get("event_id", ""),
        "status": status,
        "card_id": card_id if card_id is not None else current.get("card_id"),
        "first_seen": current.get("first_seen", now.isoformat()),
        "last_seen": now.isoformat(),
    }
