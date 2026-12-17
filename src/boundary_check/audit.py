"""감사 로그와 결과물 쓰기 — 판정 단위(체크 항목) 1개당 1줄, 16필드. SKIP도 반드시 남긴다.

`무엇을 하지 않았는지`가 통제·추적의 핵심이다. 그래서 체크리스트에 올리지 않은 사건과
이미 확인·해당 없음으로 처리해 다시 묻지 않은 항목도 사유 코드와 함께 한 줄씩 남는다.

원장 갱신도 여기서 한다.
  - 이벤트 원장(events/hashes): record_event — 같은 content_hash의 기존 줄을 덮어쓰지 않는다.
  - 체크 원장(checks): record_check — 사업|규칙 단위 상태(확인/해당 없음/미결/보류/이월/예약).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from . import compose
from .dedupe import record_check, record_event, save_ledger
from .models import AuditLine, Card, Event, Evidence, Profile


def _undo_window(event: Event, card: Card | None) -> str:
    if card is not None:
        return card.undo_cost
    return "해당 없음(자동 처리)"


def _auto_status(reason_code: str | None) -> str:
    if reason_code == "R_ALREADY_CONFIRMED":
        return "already_confirmed"
    if reason_code == "R_ALREADY_NA":
        return "already_na"
    if reason_code == "R_NOT_YET":
        return "reserved"
    if reason_code == "R_LOW_CONFIDENCE":
        return "held_for_review"
    return "auto_passed"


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
    card_by_key = {card.check_key: card for card in cards}
    lines: list[AuditLine] = []
    for row in labeled:
        event = events_by_id[row["event_id"]]
        card = card_by_key.get(row.get("check_key") or "")
        evidence = [
            Evidence(
                url=str(e.get("url") or ""),
                quote=str(e.get("quote") or ""),
                chunk_id=str(e.get("chunk_id") or ""),
                doc=str(e.get("doc") or ""),
                article=str(e.get("article") or ""),
                dept=str(e.get("dept") or ""),
                source=str(e.get("source") or ""),
            )
            for e in row.get("evidence") or []
        ]
        check_key_value = row.get("check_key") or ""
        if card is not None:
            card_id: str | None = card.card_id
            approval_value = approval.get(card.card_id, "pending")
            if approval_value == "na":
                row["reason_code"] = "R_ALREADY_NA"
            status_value = action_status.get(card.card_id, "proposed")
            idem: str | None = idempotency_keys.get(card.card_id)
            budget_slice = {
                "available_min": budget.get("available_min"),
                "cards_max": budget.get("cards_max"),
                "shown": len(cards),
                "rank": card.rank,
                "fatigue": budget.get("fatigue"),
            }
        else:
            card_id = row.get("card_id")
            reason = row.get("reason_code")
            if row["label"] == "SKIP":
                approval_value = "not_required"
                status_value = "dropped"
            elif reason == "R_BUDGET":
                approval_value = "deferred"
                status_value = "deferred"
            else:  # AUTO_PASS
                approval_value = "not_required"
                status_value = _auto_status(reason)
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
                effects=event.scope.audit(),
                rules_fired=list(row.get("rules_fired") or []),
                evidence=evidence,
                tools_called=list(tools_called.get(check_key_value) or []),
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
    events_by_id: dict[str, Event] = {}
    for row in labeled:
        event = row.get("event")
        if isinstance(event, Event):
            events_by_id.setdefault(event.event_id, event)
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
            "project_id": row.get("project_id") or "-",
            "rule_id": row.get("rule_id") or "-",
            "label": row["label"],
            "reason_code": row.get("reason_code"),
            "action": row.get("action", ""),
        }
        for row in labeled
        if row["label"] != "CHECK_CARD"
    ]
    paths["auto_log"] = str(
        compose.write_text(out_dir / "auto_log.md", compose.render_auto_log(date, auto_rows))
    )

    reserved = [
        {
            "event_id": row["event_id"],
            "check_key": row.get("check_key"),
            "rule_id": row.get("rule_id"),
            "question": row.get("rule_title") or row.get("title"),
            "next_ask_at": row.get("reserved_at"),
        }
        for row in labeled
        if row.get("reason_code") == "R_NOT_YET" and row.get("reserved_at")
    ]
    paths["deferred"] = str(
        compose.write_json(
            out_dir / "deferred.json",
            {"deferred": deferred, "held": held, "reserved": reserved},
        )
    )

    auto_count = len([r for r in labeled if r["label"] != "CHECK_CARD"])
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
            reserved=reserved,
            auto_count=auto_count,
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
                    "reserved": reserved,
                    "auto_count": auto_count,
                },
            )
        )
    else:
        for stale in (cards_html, cards_json):
            if stale.exists():
                stale.unlink()  # 이 실행 디렉터리의 이전 산출물만 지운다
        silent_line = (
            f"{now:%Y-%m-%d %H:%M} · 새 체크 항목 0건 또는 전부 자동 처리 "
            f"· 카드 없음 · 자동 처리 {len(labeled)}줄 · 사유: "
            + ", ".join(sorted({r.get("reason_code") or r["label"] for r in labeled}))[:160]
        )
        paths["silent"] = str(compose.write_text(out_dir / "silent.log", silent_line + "\n"))

    # 원장 갱신 — 이벤트는 해시 기준으로 한 줄만, 체크 항목은 사업|규칙 상태로.
    card_id_by_key = {card.check_key: card.card_id for card in cards}
    for row in labeled:
        event = events_by_id.get(row["event_id"])
        if event is None:
            continue
        record_event(ledger, event, now)
        ck = row.get("check_key")
        if not ck or row["label"] == "SKIP":
            continue
        reason = row.get("reason_code")
        cid = row.get("card_id") or card_id_by_key.get(ck)
        approval_for_card = approval.get(cid or "", "pending")
        if row["label"] == "CHECK_CARD":
            if reason == "R_BUDGET":
                status = "deferred"
            else:
                status = {
                    "approved": "confirmed",
                    "approved_duplicate_skipped": "confirmed",
                    "held": "held",
                    "na": "na",
                    "pending": "pending",
                }.get(approval_for_card, "pending")
        else:  # AUTO_PASS
            status = {
                "R_ALREADY_CONFIRMED": "confirmed",
                "R_ALREADY_NA": "na",
                "R_NOT_YET": "reserved",
                "R_LOW_CONFIDENCE": "pending",
            }.get(reason or "", "")
            if not status:
                continue
        record_check(
            ledger,
            ck,
            project_id=event.scope.project_id,
            rule_id=str(row.get("rule_id") or ""),
            event_id=event.event_id,
            status=status,
            card_id=cid,
            now=now,
        )
    save_ledger(state_dir / "ledger.json", ledger)
    paths["ledger"] = str(state_dir / "ledger.json")
    return paths
