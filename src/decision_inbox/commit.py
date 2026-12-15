"""승인 뒤 실행 — 멱등 원장과 되돌리기 비용 기록.

승인 게이트(`interrupt`) 뒤에서만 이 모듈이 불린다. 그래서 승인 없이 부작용이 0건이다.

  승인: 카드의 제안(approve 선택지)을 멱등키로 1회 실행
  보류: 실행 없음, `re_ask_at` 예약
  버림: 실행 없음, 임시 초안 삭제, `R_USER_REJECTED` + 기본값 유지 기록(재제안 금지)

결제·발송 자체는 이 에이전트가 하지 않는다(SPEC.md 9장 한계 4). 실행 기록과 초안까지만
남기고, 실제 결제·발송은 사용자가 그 화면에서 한다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .budget import hold_time
from .models import Card, Profile


@dataclass
class CommitResult:
    executed: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    held: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    undecided: list[str] = field(default_factory=list)

    @property
    def side_effects(self) -> list[dict[str, Any]]:
        return self.executed


def idempotency_key(date: str, card: Card) -> str:
    return f"act_{date.replace('-', '')}_{card.event_id}_{card.action}"


def load_idempotency(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_idempotency(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _draft_path(out_dir: Path, card: Card) -> Path:
    return out_dir / "drafts" / f"{card.card_id}.md"


def write_draft(out_dir: Path, card: Card, event_title: str, body: str) -> Path:
    """발송 초안. 승인 전에는 여기까지만 한다(네트워크 전송 없음)."""
    path = _draft_path(out_dir, card)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"# {card.question}\n\n대상 사건: {event_title}\n\n{body}\n\n"
        f"- 되돌리기: {card.undo_cost}\n- 기본값: {card.default_outcome}\n",
        encoding="utf-8",
    )
    return path


def execute_decisions(
    decisions: dict[str, str],
    cards: list[Card],
    *,
    date: str,
    out_dir: Path,
    state_dir: Path,
    profile: Profile,
    now: datetime,
    events_by_id: dict[str, Any] | None = None,
) -> CommitResult:
    """카드별 결정을 처리한다. 실행은 승인된 카드에서만 일어난다."""
    result = CommitResult()
    idem_path = state_dir / "idempotency.json"
    idem = load_idempotency(idem_path)
    actions_path = out_dir / "actions.jsonl"
    events_by_id = events_by_id or {}

    for card in cards:
        choice = (decisions or {}).get(card.card_id)
        key = idempotency_key(date, card)
        if choice in (None, ""):
            result.undecided.append(card.card_id)
            continue

        if choice == "approve":
            if key in idem:
                record = {
                    "ts": now.isoformat(),
                    "card_id": card.card_id,
                    "event_id": card.event_id,
                    "action": card.action,
                    "idempotency_key": key,
                    "status": "skipped_duplicate",
                }
                result.skipped.append(record)
                _append_jsonl(actions_path, record)
                continue
            approve = card.approve_choice
            record = {
                "ts": now.isoformat(),
                "card_id": card.card_id,
                "event_id": card.event_id,
                "action": card.action,
                "effect": approve.effect if approve else "",
                "idempotency_key": key,
                "status": "executed",
                "undo_window": card.undo_cost,
                "delivery": "제안 실행 기록 + 화면 연결(실제 결제·발송은 사용자가 실행)",
            }
            idem[key] = {"ts": now.isoformat(), "card_id": card.card_id, "event_id": card.event_id}
            result.executed.append(record)
            _append_jsonl(actions_path, record)

        elif choice == "hold":
            event = events_by_id.get(card.event_id)
            re_ask_at = hold_time(now, getattr(event, "deadline", None), profile)
            record = {
                "ts": now.isoformat(),
                "card_id": card.card_id,
                "event_id": card.event_id,
                "action": card.action,
                "idempotency_key": key,
                "status": "held",
                "re_ask_at": re_ask_at.isoformat(),
            }
            result.held.append(record)
            _append_jsonl(actions_path, record)

        elif choice == "discard":
            draft = _draft_path(out_dir, card)
            deleted = False
            if draft.exists():
                draft.unlink()
                deleted = True
            record = {
                "ts": now.isoformat(),
                "card_id": card.card_id,
                "event_id": card.event_id,
                "action": card.action,
                "idempotency_key": key,
                "status": "rejected",
                "draft_deleted": deleted,
                "default_proceeded": card.default_proceeds,
                "reason_code": "R_USER_REJECTED",
            }
            result.rejected.append(record)
            _append_jsonl(actions_path, record)

    save_idempotency(idem_path, idem)
    return result


def approval_map(result: CommitResult, cards: list[Card]) -> dict[str, str]:
    """카드별 승인 상태 — 감사 로그의 approval 필드."""
    out: dict[str, str] = {}
    for record in result.executed:
        out[record["card_id"]] = "approved"
    for record in result.skipped:
        out[record["card_id"]] = "approved_duplicate_skipped"
    for record in result.held:
        out[record["card_id"]] = "held"
    for record in result.rejected:
        out[record["card_id"]] = "rejected"
    for card in cards:
        out.setdefault(card.card_id, "pending")
    return out


def action_status_map(result: CommitResult) -> dict[str, str]:
    out: dict[str, str] = {}
    for record in result.executed:
        out[record["card_id"]] = "executed"
    for record in result.skipped:
        out[record["card_id"]] = "skipped_duplicate"
    for record in result.held:
        out[record["card_id"]] = "held_for_reask"
    for record in result.rejected:
        out[record["card_id"]] = "default_proceeded" if record["default_proceeded"] else "no_action"
    return out
