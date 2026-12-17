"""시나리오 8종 회귀 테스트 + 판정 순서·원장 회귀 테스트.

재현 모드(픽스처 판단 노드)로 네트워크·API 키 없이 돈다.
실행 디렉터리는 tmp_path를 쓰므로 저장소의 out/ 산출물을 건드리지 않는다.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from pathlib import Path

import pytest

from boundary_check import commit as commit_mod
from boundary_check import gate as gate_mod
from boundary_check import graph as graph_mod
from boundary_check.budget import card_budget, next_briefing
from boundary_check.collect import load_events_file, load_profile, load_ruleset, repo_root
from boundary_check.dedupe import check_key
from boundary_check.models import Card, Choice, Event, ProjectScope

ROOT = repo_root()
DATA = json.loads((ROOT / "data" / "sample_events.json").read_text(encoding="utf-8"))
ADV = json.loads((ROOT / "data" / "adversarial_events.json").read_text(encoding="utf-8"))
NOW = datetime.fromisoformat("2026-12-17T07:00:00+09:00")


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


def rows_of(rows: list[dict], event_id: str) -> list[dict]:
    return [row for row in rows if row["event_id"] == event_id]


# ① s1 카드 3장 -------------------------------------------------------------- #
def test_s1_cards_are_three(tmp_path):
    result = run("s1_normal", tmp_path)
    assert result.card_count == 3
    assert [card.rule_id for card in result.cards] == ["DEPT-FAC", "LAW-FIRE", "BID-AMT"]
    assert [card.card_id for card in result.cards] == ["card_01", "card_02", "card_03"]
    assert all(card.domain for card in result.cards)


# ② s1 판정 분포와 사유 코드 -------------------------------------------------- #
def test_s1_counts_and_reasons(tmp_path):
    run("s1_normal", tmp_path)
    rows = audit_rows(tmp_path, "s1_normal")
    assert len(rows) == 28
    assert Counter(row["label"] for row in rows) == {"CHECK_CARD": 3, "AUTO_PASS": 9, "SKIP": 16}
    skip_reasons = Counter(row["reason_code"] for row in rows if row["label"] == "SKIP")
    assert skip_reasons == {
        "R_NOTICE": 5,
        "R_OUT_OF_SCOPE": 5,
        "R_AD": 2,
        "R_STAGE_DONE": 2,
        "R_DUP": 1,
        "R_NO_ACTION": 1,
    }
    auto_rows = [row for row in rows if row["label"] == "AUTO_PASS"]
    assert all(row["reason_code"] == "R_NOT_YET" for row in auto_rows)
    assert all(row["action_status"] == "reserved" for row in auto_rows)


# ③ 데이터셋 20건의 기대 판정과 일치한다 -------------------------------------- #
def test_dataset_expectations_match_rules(tmp_path):
    run("s1_normal", tmp_path)
    rows = audit_rows(tmp_path, "s1_normal")
    mismatches = []
    expected_rows = 0
    for event in DATA["events"]:
        expected = event["expected"]
        actual = rows_of(rows, event["event_id"])
        if "checks" in expected:
            expected_rows += len(expected["checks"])
            got = {}
            for row in actual:
                rule_id = next((r for r in row["rules_fired"] if not r.startswith(("skip:", "dup:"))), None)
                got[rule_id] = row
            for rule_id, want in expected["checks"].items():
                row = got.get(rule_id)
                if row is None:
                    mismatches.append((event["event_id"], rule_id, "missing"))
                    continue
                if want == "CHECK_CARD":
                    if row["label"] != "CHECK_CARD":
                        mismatches.append((event["event_id"], rule_id, row["label"], want))
                elif row["label"] != "AUTO_PASS" or row["reason_code"] != want:
                    mismatches.append((event["event_id"], rule_id, row["label"], row["reason_code"]))
        else:
            expected_rows += 1
            if len(actual) != 1:
                mismatches.append((event["event_id"], "row_count", len(actual)))
                continue
            if actual[0]["label"] != expected["label"] or actual[0]["reason_code"] != expected["reason"]:
                mismatches.append(
                    (event["event_id"], actual[0]["label"], actual[0]["reason_code"], expected)
                )
    assert mismatches == []
    assert expected_rows == 28
    assert DATA["meta"]["expected_counts"] == {
        "events": 20,
        "rows": 28,
        "CHECK_CARD": 3,
        "AUTO_PASS": 9,
        "SKIP": 16,
        "cards": 3,
        "deferred": 0,
    }


# ④ s2 중복 수신 → 카드 추가 0장 --------------------------------------------- #
def test_s2_duplicate_makes_no_extra_card(tmp_path):
    result = run("s2_duplicate", tmp_path)
    rows = audit_rows(tmp_path, "s2_duplicate")
    assert len(rows) == 4
    assert result.card_count == 3
    dup = rows_of(rows, "evt_20261217_0002")
    assert len(dup) == 1 and dup[0]["label"] == "SKIP" and dup[0]["reason_code"] == "R_DUP"


# ⑤ s3 원장 기억 — 이미 확인·해당 없음 한 항목은 다시 묻지 않는다 -------------- #
def test_s3_ledger_memory_skips_closed_checks(tmp_path):
    result = run("s3_memory", tmp_path)
    rows = audit_rows(tmp_path, "s3_memory")
    assert result.card_count == 1
    assert [card.rule_id for card in result.cards] == ["LAW-FIRE"]
    confirmed = [row for row in rows if row["reason_code"] == "R_ALREADY_CONFIRMED"]
    na = [row for row in rows if row["reason_code"] == "R_ALREADY_NA"]
    assert len(confirmed) == 1 and confirmed[0]["rules_fired"][0] == "DEPT-FAC"
    assert len(na) == 1 and na[0]["rules_fired"][0] == "BID-AMT"
    assert confirmed[0]["label"] == "AUTO_PASS" and na[0]["label"] == "AUTO_PASS"


# ⑥ s4 카드 2장 + 이월 1건 ---------------------------------------------------- #
def test_s4_budget_two_cards_and_one_deferred(tmp_path):
    result = run("s4_budget", tmp_path)
    assert result.card_count == 2
    assert len(result.deferred) == 1
    assert result.deferred[0]["rule_id"] == "BID-AMT"
    assert result.deferred[0]["next_ask_at"].startswith("2026-12-18T07:00")


# ⑦ s4 이월은 드롭이 아니다 --------------------------------------------------- #
def test_s4_deferred_is_not_dropped(tmp_path):
    run("s4_budget", tmp_path)
    rows = audit_rows(tmp_path, "s4_budget")
    deferred = [row for row in rows if row["reason_code"] == "R_BUDGET"]
    assert len(deferred) == 1
    assert deferred[0]["label"] == "CHECK_CARD"
    assert deferred[0]["approval"] == "deferred"
    assert deferred[0]["action_status"] == "deferred"
    assert deferred[0]["card_id"] == "card_03"


# ⑧ s5 해당 없음 → 실행 0건 -------------------------------------------------- #
def test_s5_na_records_no_side_effect(tmp_path):
    result = run("s5_na", tmp_path)
    assert [record.get("status") for record in result.executed] == ["na_recorded"]
    actions = (tmp_path / "out" / "s5_na" / "actions.jsonl").read_text(encoding="utf-8")
    assert '"status": "executed"' not in actions
    assert '"status": "na_recorded"' in actions
    rows = audit_rows(tmp_path, "s5_na")
    law = next(row for row in rows if row["rules_fired"][0] == "LAW-FIRE")
    assert law["approval"] == "na" and law["action_status"] == "na_recorded"


# ⑨ s5 다음 실행에서 재질문 0회 ---------------------------------------------- #
def test_s5_na_never_returns(tmp_path):
    run("s5_na", tmp_path)
    again = run("s5_na", tmp_path, fresh=False, decisions={})
    assert [card.rule_id for card in again.cards] == ["DEPT-FAC", "BID-AMT"]
    rows = audit_rows(tmp_path, "s5_na")
    law = [row for row in rows if row["event_id"] == "evt_20261217_0001" and row["rules_fired"][0] == "LAW-FIRE"]
    assert law and law[0]["label"] == "AUTO_PASS" and law[0]["reason_code"] == "R_ALREADY_NA"


# ⑩ s6 신규 체크 0건 → 카드 파일 미생성 -------------------------------------- #
def test_s6_silent_makes_no_cards_file(tmp_path):
    result = run("s6_silent", tmp_path)
    assert result.card_count == 0
    out_dir = tmp_path / "out" / "s6_silent"
    assert not (out_dir / "cards.html").exists()
    assert (out_dir / "silent.log").exists()
    assert len((out_dir / "silent.log").read_text(encoding="utf-8").splitlines()) == 1
    rows = audit_rows(tmp_path, "s6_silent")
    assert len(rows) == 12
    assert all(row["label"] == "SKIP" for row in rows)


# ⑪ s7 대금지급 카드: 기본값 '지급 요청 안 함', 자동 지급 0건 ------------------ #
def test_s7_payment_default_holds(tmp_path):
    result = run("s7_payment", tmp_path)
    assert result.card_count == 1
    card = result.cards[0]
    assert card.rule_id == "PAY-01" and card.domain == "대금지급"
    assert "지급 요청을 하지 않" in card.default_outcome
    assert card.default_proceeds is False
    assert not (tmp_path / "out" / "s7_payment" / "actions.jsonl").exists()


# ⑫ 멱등키가 중복되면 두 번째 실행은 건너뛴다 -------------------------------- #
def test_duplicate_idempotency_is_skipped(tmp_path):
    card = Card(
        card_id="card_02",
        event_id="evt_20261217_0001",
        rule_id="LAW-FIRE",
        check_key="PRJ-2026-IT-041|LAW-FIRE",
        question="천장 공사 포함 — 소방시설 검토를 받으셨나요?",
        why_now="천장 공사 포함",
        choices=[Choice(id="approve", label="검토 완료", effect="원장에 기록")],
        default_outcome="검토 없이 착수될 수 있음",
        undo_cost="재시공 비용",
        action="record_confirm",
    )
    state_dir = tmp_path / "state_idem"
    out_dir = tmp_path / "out_idem"
    kwargs = dict(
        date="2026-12-17",
        out_dir=out_dir,
        state_dir=state_dir,
        profile=load_profile(ROOT),
        now=NOW,
    )
    first = commit_mod.execute_decisions({"card_02": "approve"}, [card], **kwargs)
    second = commit_mod.execute_decisions({"card_02": "approve"}, [card], **kwargs)
    assert [r["status"] for r in first.executed] == ["executed"]
    assert first.skipped == []
    assert second.executed == []
    assert [r["status"] for r in second.skipped] == ["skipped_duplicate"]
    lines = (out_dir / "actions.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2


# ⑬ 감사 로그는 판정 단위 1줄 16필드, SKIP도 남는다 --------------------------- #
def test_audit_has_sixteen_fields_for_every_row(tmp_path):
    run("s1_normal", tmp_path)
    rows = audit_rows(tmp_path, "s1_normal")
    expected = {
        "run_id", "event_id", "label", "card_id", "reason_code", "effects", "rules_fired",
        "evidence", "tools_called", "budget", "approval", "action_status", "idempotency_key",
        "undo_window", "trace_url", "ts",
    }
    assert len(rows) == 28
    for row in rows:
        assert set(row) == expected
    assert sum(1 for row in rows if row["label"] == "SKIP") == 16
    assert all(row["effects"]["project_id"] is not None for row in rows)


# ⑭ 카드 질문은 40자 이내, 근거 인용이 있다 ---------------------------------- #
@pytest.mark.parametrize("scenario", ["s1_normal", "s7_payment"])
def test_card_fields(tmp_path, scenario):
    result = run(scenario, tmp_path)
    for card in result.cards:
        assert 0 < len(card.question) <= 40
        assert card.evidence, card.rule_id
        assert any(choice.id == "approve" for choice in card.choices)
        assert card.default_outcome
        assert card.undo_cost


# ⑮ 개인화 — 값을 바꾸면 판정이 달라진다 ------------------------------------- #
def test_profile_threshold_and_always_na_change_verdict():
    rules = load_ruleset(ROOT)
    profile = load_profile(ROOT)
    event = next(e for e in load_events_file(ROOT / "data" / "sample_events.json") if e.event_id == "evt_20261217_0001")
    baseline = gate_mod.evaluate_event(event, now=NOW, profile=profile, ruleset=rules)
    assert [r.rule.rule_id for r in baseline] == ["DEPT-FAC", "LAW-FIRE", "BID-AMT"]
    assert all(r.label == "CHECK_CARD" for r in baseline)

    high = profile.model_copy(deep=True)
    high.preferences = {**profile.preferences, "bid_review_threshold_krw": 500_000_000}
    assert [r.rule.rule_id for r in gate_mod.evaluate_event(event, now=NOW, profile=high, ruleset=rules)] == [
        "DEPT-FAC",
        "LAW-FIRE",
    ]

    na_profile = profile.model_copy(deep=True)
    na_profile.preferences = {**profile.preferences, "always_na_rules": ["LAW-FIRE"]}
    result = gate_mod.evaluate_event(event, now=NOW, profile=na_profile, ruleset=rules)
    law = next(r for r in result if r.rule.rule_id == "LAW-FIRE")
    assert law.label == "AUTO_PASS" and law.reason_code == "R_ALREADY_NA"
    assert "profile:always_na" in law.rules_fired


def test_budget_formula_personalizes_cards():
    profile = load_profile(ROOT)
    assert card_budget(NOW, 45, profile)["cards_max"] == 3
    assert card_budget(NOW, 6, profile)["cards_max"] == 2
    late = datetime.fromisoformat("2026-12-17T21:30:00+09:00")
    assert card_budget(late, 45, profile)["cards_max"] == 3  # fatigue 0.5보다 상한(max_cards)이 먼저
    assert card_budget(late, 6, profile)["cards_max"] == 1  # raw 2 × 0.5 → 1장
    tight = profile.model_copy(deep=True)
    tight.preferences = {**profile.preferences, "max_cards": 1}
    assert card_budget(NOW, 45, tight)["cards_max"] == 1
    assert next_briefing(NOW, "07:00") > NOW


# ⑯ 적대적 홀드아웃 5건 — 문구·금액 위치 때문에 체크 항목이 사라지지 않는다 ----- #
def test_adversarial_holdout_rows_are_all_check_cards():
    rules = load_ruleset(ROOT)
    profile = load_profile(ROOT)
    events = load_events_file(ROOT / "data" / "adversarial_events.json")
    assert len(events) == 5
    total = 0
    for event, raw in zip(events, ADV["events"], strict=True):
        results = gate_mod.evaluate_event(event, now=NOW, profile=profile, ruleset=rules)
        total += len(results)
        got = {r.rule.rule_id: r.label for r in results}
        assert got == raw["expected_checks"], (event.event_id, got)
        assert all(r.label == "CHECK_CARD" for r in results), event.event_id
    assert total == ADV["meta"]["expected_rows"] == 10
    # 본문에만 금액이 있던 발주 요청 — 금액을 읽어 입찰 검토 항목이 걸린다
    adv4 = next(e for e in events if e.event_id == "evt_adv_0004")
    assert adv4.scope.amount_krw == 150_000_000
    # 광고·회신 불필요·이미 처리·공지 문구가 제목에 있어도 체크 항목이 걸리면 카드다
    for event_id in ("evt_adv_0001", "evt_adv_0002", "evt_adv_0003", "evt_adv_0005"):
        ev = next(e for e in events if e.event_id == event_id)
        assert all(r.label == "CHECK_CARD" for r in gate_mod.evaluate_event(
            ev, now=NOW, profile=profile, ruleset=rules
        ))


# ⑰ B1 회귀 — 중복 재수신이 미결 항목을 덮어쓰지 않는다 ----------------------- #
def test_pending_check_survives_duplicate_and_partial_decision(tmp_path):
    run("s1_normal", tmp_path, decisions={"card_01": "approve"})
    ledger = json.loads((tmp_path / "state" / "s1_normal" / "ledger.json").read_text(encoding="utf-8"))
    assert ledger["checks"]["PRJ-2026-IT-041|DEPT-FAC"]["status"] == "confirmed"
    assert ledger["checks"]["PRJ-2026-IT-041|LAW-FIRE"]["status"] == "pending"
    assert ledger["checks"]["PRJ-2026-IT-041|BID-AMT"]["status"] == "pending"
    # 중복 재수신(0002)이 와도 이벤트 원장 줄은 0001 그대로다
    assert ledger["hashes"][ledger["events"]["evt_20261217_0001"]["content_hash"]] == "evt_20261217_0001"

    again = run("s1_normal", tmp_path, fresh=False, decisions={})
    assert [card.rule_id for card in again.cards] == ["LAW-FIRE", "BID-AMT"]
    rows = audit_rows(tmp_path, "s1_normal")
    dept = next(row for row in rows if row["event_id"] == "evt_20261217_0001" and row["rules_fired"][0] == "DEPT-FAC")
    assert dept["label"] == "AUTO_PASS" and dept["reason_code"] == "R_ALREADY_CONFIRMED"
    dup = rows_of(rows, "evt_20261217_0002")
    assert dup and dup[0]["reason_code"] == "R_DUP"
    ledger2 = json.loads((tmp_path / "state" / "s1_normal" / "ledger.json").read_text(encoding="utf-8"))
    assert ledger2["checks"]["PRJ-2026-IT-041|LAW-FIRE"]["status"] == "pending"


# ⑱ 이번 실행 안에서 같은 사업·같은 체크 항목은 한 번만 카드로 올린다 --------- #
def test_same_check_key_is_asked_once_per_run(tmp_path):
    rules = load_ruleset(ROOT)
    profile = load_profile(ROOT)
    events = load_events_file(ROOT / "data" / "sample_events.json")
    base = next(e for e in events if e.event_id == "evt_20261217_0001")
    second = base.model_copy(
        update={
            "event_id": "evt_20261217_0901",
            "title": "전산실 통신공사 착수 — 견적 전 확인 요청",
            "received_at": datetime.fromisoformat("2026-12-17T06:00:00+09:00"),
        }
    )
    from boundary_check.dedupe import content_hash

    second.content_hash = content_hash(second)
    seen: set[str] = set()
    first_rows = gate_mod.evaluate_event(base, now=NOW, profile=profile, ruleset=rules, seen_checks=seen)
    second_rows = gate_mod.evaluate_event(second, now=NOW, profile=profile, ruleset=rules, seen_checks=seen)
    assert [r.label for r in first_rows] == ["CHECK_CARD"] * 3
    assert [r.label for r in second_rows] == ["SKIP"] * 3
    assert {r.reason_code for r in second_rows} == {"R_DUP_CHECK"}


# ⑲ 기한 창이 열리면 예약해 둔 체크 항목이 카드 후보가 된다 -------------------- #
def test_reserved_check_opens_when_window_opens():
    rules = load_ruleset(ROOT)
    profile = load_profile(ROOT)
    event = next(e for e in load_events_file(ROOT / "data" / "sample_events.json") if e.event_id == "evt_20261217_0004")
    closed = gate_mod.evaluate_event(event, now=NOW, profile=profile, ruleset=rules)
    assert all(r.label == "AUTO_PASS" and r.reason_code == "R_NOT_YET" for r in closed)
    assert closed[0].reserved_at is not None
    assert closed[0].reserved_at.isoformat().startswith("2026-12-23T07:00")
    later = datetime.fromisoformat("2026-12-23T07:00:00+09:00")
    opened = gate_mod.evaluate_event(event, now=later, profile=profile, ruleset=rules)
    assert all(r.label == "CHECK_CARD" for r in opened)
    assert {r.rule.rule_id for r in opened} == {"DEMO-EXT", "SEC-REVIEW", "DEPT-PLATFORM"}


# ⑳ s8 확인·보류 기록: 승인 실행 1건 + 보류 1건 ------------------------------- #
def test_s8_approve_and_hold_are_recorded(tmp_path):
    result = run("s8_approve", tmp_path)
    actions = [
        json.loads(line)
        for line in (tmp_path / "out" / "s8_approve" / "actions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [a["status"] for a in actions] == ["executed", "held"]
    assert actions[1]["re_ask_at"].startswith("2026-12-18T07:00")
    rows = audit_rows(tmp_path, "s8_approve")
    dept = next(row for row in rows if row["event_id"] == "evt_20261217_0001" and row["rules_fired"][0] == "DEPT-FAC")
    law = next(row for row in rows if row["event_id"] == "evt_20261217_0001" and row["rules_fired"][0] == "LAW-FIRE")
    bid = next(row for row in rows if row["event_id"] == "evt_20261217_0001" and row["rules_fired"][0] == "BID-AMT")
    assert dept["approval"] == "approved" and dept["action_status"] == "executed"
    assert dept["idempotency_key"] and dept["idempotency_key"].startswith("chk_20261217_")
    assert law["approval"] == "held" and law["action_status"] == "held_for_reask"
    assert bid["approval"] == "pending" and bid["action_status"] == "proposed"
    assert len(result.executed) == 2


# ㉑ make decide 경로 — 체크포인트에서 이어서 확인한다 ------------------------- #
def test_decide_resumes_interrupted_run(tmp_path):
    run("s1_normal", tmp_path)
    state_dir = tmp_path / "state" / "s1_normal"
    assert (tmp_path / "out" / "s1_normal" / "actions.jsonl").exists() is False
    result = graph_mod.decide("card_01", "approve", root=ROOT, state_dir=state_dir)
    executed = [record for record in result.executed if record.get("status") == "executed"]
    assert len(executed) == 1 and executed[0]["rule_id"] == "DEPT-FAC"
    rows = audit_rows(tmp_path, "s1_normal")
    dept = next(row for row in rows if row["event_id"] == "evt_20261217_0001" and row["rules_fired"][0] == "DEPT-FAC")
    assert dept["approval"] == "approved"
    ledger = json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))
    assert ledger["checks"]["PRJ-2026-IT-041|DEPT-FAC"]["status"] == "confirmed"
    assert ledger["checks"]["PRJ-2026-IT-041|LAW-FIRE"]["status"] == "pending"
    assert check_key("PRJ-2026-IT-041", "LAW-FIRE") == "PRJ-2026-IT-041|LAW-FIRE"
    assert isinstance(
        Event(
            event_id="e",
            source="s",
            type="t",
            received_at=NOW,
            title="t",
            scope=ProjectScope(project_id="p"),
        ),
        Event,
    )
