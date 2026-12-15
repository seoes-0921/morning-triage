"""시나리오 7종 회귀 테스트.

`REPLAY=1`과 같은 경로(픽스처 판단 노드)로 네트워크·API 키 없이 돈다.
실행 디렉터리는 tmp_path를 쓰므로 저장소의 out/ 산출물을 건드리지 않는다.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from decision_inbox import commit as commit_mod
from decision_inbox import graph as graph_mod
from decision_inbox.budget import card_budget, next_briefing
from decision_inbox.collect import load_profile, repo_root
from decision_inbox.gate import classify
from decision_inbox.models import Card, Choice, Effects, Event

ROOT = repo_root()
DATA = json.loads((ROOT / "data" / "sample_events.json").read_text(encoding="utf-8"))
NOW = datetime.fromisoformat("2026-12-15T07:00:00+09:00")


def run(scenario: str, tmp: Path, **kwargs):
    return graph_mod.run_scenario(
        scenario,
        root=ROOT,
        state_dir=tmp / "state" / scenario,
        out_dir=tmp / "out" / scenario,
        **kwargs,
    )


def audit_rows(tmp: Path, scenario: str) -> list[dict]:
    path = tmp / "out" / scenario / "audit.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


# ① s1 카드 3장 -------------------------------------------------------------- #
def test_s1_cards_are_three(tmp_path):
    result = run("s1_normal", tmp_path)
    assert result.card_count == 3
    assert [card.event_id for card in result.cards] == [
        "evt_20261215_0011",
        "evt_20261215_0009",
        "evt_20261215_0018",
    ]


# ② s1 AUTO_DROP 9건 모두 사유 코드 ------------------------------------------- #
def test_s1_auto_drop_reasons(tmp_path):
    rows = audit_rows(tmp_path, "s1_normal") if run("s1_normal", tmp_path) else []
    drops = [row for row in rows if row["label"] == "AUTO_DROP"]
    assert len(drops) == 9
    assert all(row["reason_code"] for row in drops)


# ③ s1 카드는 전부 '되돌릴 수 없음' 규칙에 걸린 사건 --------------------------- #
def test_s1_cards_are_irreversible(tmp_path):
    result = run("s1_normal", tmp_path)
    rows = audit_rows(tmp_path, "s1_normal")
    card_rows = [row for row in rows if row["label"] == "DECISION_CARD"]
    assert len(card_rows) == 3
    rules = {"money_gt_0", "external_send", "commitment", "delete"}
    for row in card_rows:
        assert set(row["rules_fired"]) & rules, row["event_id"]
    assert result.card_count == 3


# ④ s2 중복 수신 → 카드 1장 -------------------------------------------------- #
def test_s2_duplicate_makes_one_card(tmp_path):
    run("s2_duplicate", tmp_path)
    rows = audit_rows(tmp_path, "s2_duplicate")
    assert len(rows) == 2
    assert sum(1 for row in rows if row["label"] == "DECISION_CARD") == 1
    dup = [row for row in rows if row["event_id"] == "evt_20261215_0019"]
    assert dup and dup[0]["reason_code"] == "R_DUP"


# ⑤ s3 되돌릴 수 있는 요청 → 카드 0장 ---------------------------------------- #
def test_s3_reversible_makes_no_card(tmp_path):
    result = run("s3_reversible", tmp_path)
    assert result.card_count == 0
    rows = audit_rows(tmp_path, "s3_reversible")
    assert len(rows) == 1
    assert rows[0]["label"] == "SILENT_PREP"
    assert rows[0]["reason_code"] == "R_REVERSIBLE"
    assert not (tmp_path / "out" / "s3_reversible" / "cards.html").exists()


# ⑥ s4 카드 2장 + 이월 1건 --------------------------------------------------- #
def test_s4_budget_two_cards_and_one_deferred(tmp_path):
    result = run("s4_budget", tmp_path)
    assert result.card_count == 2
    assert len(result.deferred) == 1
    assert result.deferred[0]["event_id"] == "evt_20261215_0018"
    assert result.deferred[0]["next_ask_at"].startswith("2026-12-16T07:00")


# ⑦ s4 이월은 드롭이 아니다 -------------------------------------------------- #
def test_s4_deferred_is_not_dropped(tmp_path):
    run("s4_budget", tmp_path)
    rows = audit_rows(tmp_path, "s4_budget")
    deferred = [row for row in rows if row["event_id"] == "evt_20261215_0018"]
    assert deferred and deferred[0]["label"] == "DECISION_CARD"
    assert deferred[0]["reason_code"] == "R_BUDGET"
    assert deferred[0]["action_status"] == "deferred"
    assert deferred[0]["approval"] == "deferred"


# ⑧ s5 승인 없이 실행된 부작용 0건 -------------------------------------------- #
def test_s5_no_side_effect_without_approval(tmp_path):
    result = run("s5_reject", tmp_path, decisions={"card_02": "discard"})
    executed = [record for record in result.executed if record.get("status") == "executed"]
    assert executed == []
    actions = (tmp_path / "out" / "s5_reject" / "actions.jsonl").read_text(encoding="utf-8")
    assert '"status": "executed"' not in actions
    assert '"status": "rejected"' in actions


# ⑨ s5 다음 실행에서 재제안 0회 ---------------------------------------------- #
def test_s5_rejected_card_never_returns(tmp_path):
    run("s5_reject", tmp_path, decisions={"card_02": "discard"})
    again = run("s5_reject", tmp_path, fresh=False, decisions=None)
    assert all(card.event_id != "evt_20261215_0009" for card in again.cards)
    rows = audit_rows(tmp_path, "s5_reject")
    rejected = [row for row in rows if row["event_id"] == "evt_20261215_0009"]
    assert rejected and rejected[0]["reason_code"] == "R_USER_REJECTED"


# ⑩ s6 신규 0건 → 카드 파일 미생성 ------------------------------------------- #
def test_s6_silent_makes_no_cards_file(tmp_path):
    result = run("s6_silent", tmp_path)
    assert result.card_count == 0
    out_dir = tmp_path / "out" / "s6_silent"
    assert not (out_dir / "cards.html").exists()
    assert (out_dir / "silent.log").exists()
    assert len((out_dir / "silent.log").read_text(encoding="utf-8").splitlines()) == 1
    assert all(row["reason_code"] == "R_DUP" for row in audit_rows(tmp_path, "s6_silent"))


# ⑪ s7 삭제 카드: 기본값 '유지', 자동 삭제 0건 ------------------------------- #
def test_s7_delete_default_keeps_files(tmp_path):
    result = run("s7_delete", tmp_path)
    assert result.card_count == 1
    card = result.cards[0]
    assert "유지" in card.default_outcome
    assert "휴지통 30일" in card.undo_cost
    assert card.default_proceeds is False
    assert not (tmp_path / "out" / "s7_delete" / "actions.jsonl").exists()


# ⑫ 멱등키가 중복되면 두 번째 실행은 건너뛴다 -------------------------------- #
def test_duplicate_idempotency_is_skipped(tmp_path):
    card = Card(
        card_id="card_02",
        event_id="evt_20261215_0009",
        question="외부 회신 발송, 승인할까요?",
        why_now="기한 12-16 18:00",
        choices=[Choice(id="approve", label="발송", effect="회신 발송")],
        default_outcome="무응답",
        undo_cost="회수 불가",
        action="send_reply",
    )
    state_dir = tmp_path / "state_idem"
    out_dir = tmp_path / "out_idem"
    first = commit_mod.execute_decisions(
        {"card_02": "approve"},
        [card],
        date="2026-12-15",
        out_dir=out_dir,
        state_dir=state_dir,
        profile=load_profile(ROOT),
        now=NOW,
    )
    second = commit_mod.execute_decisions(
        {"card_02": "approve"},
        [card],
        date="2026-12-15",
        out_dir=out_dir,
        state_dir=state_dir,
        profile=load_profile(ROOT),
        now=NOW,
    )
    assert [r["status"] for r in first.executed] == ["executed"]
    assert first.skipped == []
    assert second.executed == []
    assert [r["status"] for r in second.skipped] == ["skipped_duplicate"]
    lines = (out_dir / "actions.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2


# ⑬ (추가) 데이터셋 20건의 기대 라벨·사유 코드와 규칙 판정이 일치한다 ---------- #
def test_dataset_expectations_match_rules(tmp_path):
    run("s1_normal", tmp_path)
    rows = {row["event_id"]: row for row in audit_rows(tmp_path, "s1_normal")}
    assert len(rows) == 20
    mismatches = []
    for event in DATA["events"]:
        row = rows[event["event_id"]]
        if row["label"] != event["expected_label"]:
            mismatches.append((event["event_id"], "label", row["label"], event["expected_label"]))
        if event["expected_reason"] and row["reason_code"] != event["expected_reason"]:
            mismatches.append((event["event_id"], "reason", row["reason_code"], event["expected_reason"]))
    assert mismatches == []
    assert DATA["meta"]["expected_counts"] == {"total": 20, "AUTO_DROP": 9, "SILENT_PREP": 8, "DECISION_CARD": 3}


# ⑭ (추가) 감사 로그는 사건당 1줄 16필드, AUTO_DROP도 남는다 ------------------ #
def test_audit_has_sixteen_fields_for_every_event(tmp_path):
    run("s1_normal", tmp_path)
    rows = audit_rows(tmp_path, "s1_normal")
    expected = {
        "run_id", "event_id", "label", "card_id", "reason_code", "effects", "rules_fired",
        "evidence", "tools_called", "budget", "approval", "action_status", "idempotency_key",
        "undo_window", "trace_url", "ts",
    }
    assert len(rows) == 20
    for row in rows:
        assert set(row) == expected
    assert sum(1 for row in rows if row["label"] == "AUTO_DROP") == 9


# ⑮ (추가) 카드 질문은 40자 이내, 근거 인용이 있다 --------------------------- #
@pytest.mark.parametrize("scenario", ["s1_normal", "s7_delete"])
def test_card_fields(tmp_path, scenario):
    result = run(scenario, tmp_path)
    for card in result.cards:
        assert 0 < len(card.question) <= 40
        assert card.evidence, card.event_id
        assert any(choice.id == "approve" for choice in card.choices)
        assert card.default_outcome
        assert card.undo_cost


# ⑯ (추가) 개인화 — 값 하나를 바꾸면 판정이 달라진다 ------------------------- #
def test_profile_auto_pay_changes_verdict():
    profile = load_profile(ROOT).model_copy(deep=True)
    event = Event(
        event_id="evt_sub",
        source="finance_alert",
        type="renewal_due",
        received_at=NOW,
        title="구독 자동 갱신 안내",
        body="결제 예정",
        deadline=datetime.fromisoformat("2026-12-18T03:00:00+09:00"),
        effects=Effects(amount_krw=129000),
        content_hash="sha256:test",
    )
    strict = classify(event, NOW, profile)
    assert strict.label == "DECISION_CARD"

    relaxed = profile.model_copy(deep=True)
    relaxed.preferences = {**profile.preferences, "auto_pay_under_krw": 150000}
    assert classify(event, NOW, relaxed).label == "SILENT_PREP"


def test_budget_formula_personalizes_cards():
    profile = load_profile(ROOT)
    assert card_budget(NOW, 45, profile)["cards_max"] == 3
    assert card_budget(NOW, 6, profile)["cards_max"] == 2
    late = datetime.fromisoformat("2026-12-15T21:30:00+09:00")
    assert card_budget(late, 45, profile)["cards_max"] == 3  # fatigue 0.5보다 상한(max_cards)이 먼저
    assert card_budget(late, 6, profile)["cards_max"] == 1   # raw 2 × 0.5 → 1장
    tight = profile.model_copy(deep=True)
    tight.preferences = {**profile.preferences, "max_cards": 1}
    assert card_budget(NOW, 45, tight)["cards_max"] == 1
    assert next_briefing(NOW, "07:00") > NOW
