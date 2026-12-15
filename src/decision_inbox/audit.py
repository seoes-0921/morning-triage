"""감사 로그와 결과물 쓰기 — 사건 1건당 1줄, 16필드. AUTO_DROP도 반드시 남긴다.

`무엇을 하지 않았는지`가 통제·추적의 핵심이다. 그래서 자동 제외된 사건도 사유 코드와 함께
한 줄씩 남는다.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from . import compose
from .dedupe import record as ledger_record
from .dedupe import save_ledger
from .models import AuditLine, Card, Event, Evidence, Profile


def _undo_window(event: Event, card: Card | None) -> str:
    if card is not None:
        return card.undo_cost
    if event.effects.deletes:
        return "휴지통 보관 기간 확인 필요"
    return "해당 없음(자동 처리)"


def build_lines(
    *,
    run_id: str,
    labeled: list[dict[str, Any]],
    cards: list[Card],
    events_by_id: dict[str, Event],
    tools_called: dict[str, list[str]],
    budget: dict[str, Any],
    approval: dict[str, str],
    action_status: dict[str, str],
    idempotency_keys: dict[str, str],
    trace_url: str | None,
    ts: datetime,
) -> list[AuditLine]:
    card_by_event = {card.event_id: card for card in cards}
    lines: list[AuditLine] = []
    for row in labeled:
        event = events_by_id[row["event_id"]]
        card = card_by_event.get(event.event_id)
        evidence = [Evidence(url=e["url"], quote=e["quote"]) for e in row.get("evidence") or []]
        card_id = card.card_id if card else row.get("card_id")
        if card is not None:
            approval_value = approval.get(card.card_id, "pending")
            if approval_value == "rejected":
                row["reason_code"] = "R_USER_REJECTED"
            status_value = action_status.get(card.card_id, "proposed")
            idem = idempotency_keys.get(card.card_id)
            budget_slice = {
                "available_min": budget.get("available_min"),
                "cards_max": budget.get("cards_max"),
                "shown": len(cards),
                "rank": card.rank,
                "fatigue": budget.get("fatigue"),
            }
        else:
            approval_value = "not_required"
            status_value = "dropped" if row["label"] == "AUTO_DROP" else "prepared"
            if row.get("reason_code") == "R_BUDGET":
                # 이월: 드롭이 아니라 다음 질문 시각으로 넘긴 카드다.
                approval_value = "deferred"
                status_value = "deferred"
            idem = None
            budget_slice = {
                "available_min": budget.get("available_min"),
                "cards_max": budget.get("cards_max"),
                "shown": len(cards),
                "rank": None,
                "fatigue": budget.get("fatigue"),
            }
        lines.append(
            AuditLine(
                run_id=run_id,
                event_id=event.event_id,
                label=row["label"],
                card_id=card_id,
                reason_code=row.get("reason_code"),
                effects=event.effects.audit(),
                rules_fired=list(row.get("rules_fired") or []),
                evidence=evidence,
                tools_called=list(tools_called.get(event.event_id) or []),
                budget=budget_slice,
                approval=approval_value,
                action_status=status_value,
                idempotency_key=idem,
                undo_window=_undo_window(event, card),
                trace_url=trace_url,
                ts=ts,
            )
        )
    return lines


def write_audit_jsonl(path: Path, lines: list[AuditLine]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(line.line(), ensure_ascii=False) + "\n" for line in lines)
    path.write_text(body, encoding="utf-8")
    return path


def write_outputs(
    *,
    root: Path,
    out_dir: Path,
    state_dir: Path,
    date: str,
    scenario: str,
    run_id: str,
    now: datetime,
    profile: Profile,
    labeled: list[dict[str, Any]],
    cards: list[Card],
    deferred: list[dict[str, Any]],
    held: list[dict[str, Any]],
    budget: dict[str, Any],
    tools_called: dict[str, list[str]],
    approval: dict[str, str],
    action_status: dict[str, str],
    idempotency_keys: dict[str, str],
    trace_url: str | None,
    ledger: dict[str, Any],
) -> dict[str, str]:
    """결과물 5종을 쓰고 만든 경로를 돌려준다. 카드가 0장이면 cards.html을 만들지 않는다."""
    events_by_id: dict[str, Event] = {
        row["event"].event_id: row["event"] for row in labeled if isinstance(row.get("event"), Event)
    }
    for row in labeled:
        if row["event_id"] not in events_by_id:
            raise KeyError(f"감사 로그에 필요한 사건 본문이 없다: {row['event_id']}")
    lines = build_lines(
        run_id=run_id,
        labeled=labeled,
        cards=cards,
        events_by_id=events_by_id,
        tools_called=tools_called,
        budget=budget,
        approval=approval,
        action_status=action_status,
        idempotency_keys=idempotency_keys,
        trace_url=trace_url,
        ts=now,
    )
    paths: dict[str, str] = {}
    paths["audit"] = str(write_audit_jsonl(out_dir / "audit.jsonl", lines))

    auto_rows = [
        {
            "title": row["title"],
            "label": row["label"],
            "reason_code": row.get("reason_code"),
            "action": row.get("action", ""),
        }
        for row in labeled
    ]
    paths["auto_log"] = str(compose.write_text(out_dir / "auto_log.md", compose.render_auto_log(date, auto_rows)))

    paths["deferred"] = str(
        compose.write_json(out_dir / "deferred.json", {"deferred": deferred, "held": held})
    )

    cards_html = out_dir / "cards.html"
    cards_json = out_dir / "cards.json"
    if cards:
        deadlines = {eid: ev.deadline for eid, ev in events_by_id.items()}
        html = compose.render_cards_html(
            date=date,
            run_time=now.strftime("%H:%M"),
            scenario=scenario,
            cards=cards,
            deadlines=deadlines,
            deferred=deferred,
            auto_count=len([r for r in labeled if r["label"] != "DECISION_CARD"]),
        )
        paths["cards_html"] = str(compose.write_text(cards_html, html))
        paths["cards_json"] = str(
            compose.write_json(
                cards_json,
                {
                    "date": date,
                    "run_time": now.strftime("%H:%M"),
                    "scenario": scenario,
                    "cards": [
                        {
                            **card.model_dump(mode="json"),
                            "deadline": deadlines.get(card.event_id).isoformat()
                            if deadlines.get(card.event_id)
                            else None,
                            "approval": approval.get(card.card_id, "pending"),
                            "action_status": action_status.get(card.card_id, "proposed"),
                        }
                        for card in cards
                    ],
                    "deferred": deferred,
                    "auto_count": len([r for r in labeled if r["label"] != "DECISION_CARD"]),
                },
            )
        )
    else:
        for stale in (cards_html, cards_json):
            if stale.exists():
                stale.unlink()  # 이 실행 디렉터리의 이전 산출물만 지운다
        silent_line = (
            f"{now:%Y-%m-%d %H:%M} · 신규 사건 0건 또는 전부 자동 처리 "
            f"· 카드 없음 · 자동 처리 {len(labeled)}건 · 사유: "
            + ", ".join(sorted({r.get('reason_code') or 'DECISION_CARD' for r in labeled}))[:160]
        )
        paths["silent"] = str(compose.write_text(out_dir / "silent.log", silent_line + "\n"))

    # 원장 갱신 — 다음 실행의 중복·재제안 판정에 쓰인다.
    for row in labeled:
        event = events_by_id.get(row["event_id"])
        if event is None:
            continue
        card_id = next((c.card_id for c in cards if c.event_id == event.event_id), None)
        ledger_record(
            ledger,
            event,
            label=row["label"],
            reason_code=row.get("reason_code"),
            card_id=card_id,
            approval=approval.get(card_id, "") if card_id else "",
            action_status=action_status.get(card_id, "") if card_id else ("dropped" if row["label"] == "AUTO_DROP" else "prepared"),
            first_seen=now,
        )
    save_ledger(state_dir / "ledger.json", ledger)
    paths["ledger"] = str(state_dir / "ledger.json")
    return paths
