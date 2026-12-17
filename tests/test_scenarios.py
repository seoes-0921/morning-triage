"""시나리오 13종 회귀 테스트 + 3대 사고지점 게이트·판정 순서·원장 회귀 테스트.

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
from boundary_check.dedupe import check_key, content_hash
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


def rule_of(row: dict) -> str | None:
    return next((r for r in row["rules_fired"] if not r.startswith(("skip:", "dup:"))), None)


# ① s1 카드 3장 — 사고지점(계약유형)·유관부서·법규 ---------------------------- #
def test_s1_cards_are_three(tmp_path):
    result = run("s1_normal", tmp_path)
    assert result.card_count == 3
    assert [card.rule_id for card in result.cards] == ["AXIS-TYPE", "DEPT-OWNER", "LAW-FIRE"]
    assert [card.card_id for card in result.cards] == ["card_01", "card_02", "card_03"]
    assert result.cards[0].axis == "계약유형"
    assert all(card.domain for card in result.cards)


# ② s1 판정 분포와 사유 코드 -------------------------------------------------- #
def test_s1_counts_and_reasons(tmp_path):
    run("s1_normal", tmp_path)
    rows = audit_rows(tmp_path, "s1_normal")
    assert len(rows) == 56
    assert Counter(row["label"] for row in rows) == {"CHECK_CARD": 8, "AUTO_PASS": 37, "SKIP": 11}
    skip_reasons = Counter(row["reason_code"] for row in rows if row["label"] == "SKIP")
    assert skip_reasons == {
        "R_NOTICE": 3,
        "R_AD": 2,
        "R_OUT_OF_SCOPE": 2,
        "R_STAGE_DONE": 2,
        "R_DUP": 1,
        "R_NO_ACTION": 1,
    }
    auto_rows = [row for row in rows if row["label"] == "AUTO_PASS"]
    assert all(row["reason_code"] == "R_NOT_YET" for row in auto_rows)
    assert all(row["action_status"] == "reserved" for row in auto_rows)
    deferred = [row for row in rows if row["reason_code"] == "R_BUDGET"]
    assert len(deferred) == 5 and all(row["label"] == "CHECK_CARD" for row in deferred)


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
            got = {rule_of(row): row for row in actual}
            assert set(got) == set(expected["checks"]), (event["event_id"], set(got))
            for rule_id, want in expected["checks"].items():
                row = got[rule_id]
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
    assert expected_rows == 56
    assert DATA["meta"]["expected_counts"] == {
        "events": 20, "rows": 56, "CHECK_CARD": 8, "AUTO_PASS": 37, "SKIP": 11,
        "cards": 3, "deferred": 5, "reserved": 37,
    }


# ④ s2 전산실 공사·증설 — 후보 8개, 카드 3장 + 이월 5개, 재수신 R_DUP -------- #
def test_s2_datacenter_scenario(tmp_path):
    result = run("s2_datacenter", tmp_path)
    rows = audit_rows(tmp_path, "s2_datacenter")
    assert len(rows) == 9
    assert result.card_count == 3
    assert len(result.deferred) == 5
    assert {d["rule_id"] for d in result.deferred} == {
        "SEC-ZONE", "LAW-BUILD", "OPS-DOWNTIME", "BID-SEPARATE", "BID-AMT",
    }
    dup = rows_of(rows, "evt_20261217_0002")
    assert len(dup) == 1 and dup[0]["label"] == "SKIP" and dup[0]["reason_code"] == "R_DUP"
    fired = {rule_of(row) for row in rows_of(rows, "evt_20261217_0001")}
    assert fired == {
        "AXIS-TYPE", "DEPT-OWNER", "LAW-FIRE", "SEC-ZONE", "LAW-BUILD",
        "OPS-DOWNTIME", "BID-SEPARATE", "BID-AMT",
    }


# ⑤ s3 정보보호시스템 도입 ---------------------------------------------------- #
def test_s3_security_scenario(tmp_path):
    result = run("s3_security", tmp_path)
    rows = audit_rows(tmp_path, "s3_security")
    assert len(rows) == 10
    assert [card.rule_id for card in result.cards] == ["AXIS-TYPE", "AXIS-PAY", "BID-AMT"]
    assert len(result.deferred) == 7
    fired = {rule_of(row) for row in rows}
    assert fired == {
        "AXIS-TYPE", "SEC-REVIEW", "BID-SW-SPLIT", "MNT-FEE", "LIC-UNIT", "OPS-YEAREND",
        "BID-AMT", "AXIS-PAY", "PAY-CERT", "PAY-ADVANCE",
    }


# ⑥ s4 정보화 개발 용역(SI) ------------------------------------------------- #
def test_s4_si_scenario(tmp_path):
    result = run("s4_si", tmp_path)
    rows = audit_rows(tmp_path, "s4_si")
    assert len(rows) == 9
    assert [card.rule_id for card in result.cards] == ["AXIS-CHANGE", "AXIS-PAY", "SI-TASK"]
    assert len(result.deferred) == 6
    fired = {rule_of(row) for row in rows}
    assert fired == {
        "AXIS-CHANGE", "AXIS-PAY", "SI-TASK", "SI-SUPERVISION", "SI-PRIVACY",
        "SI-IP", "SI-CHANGE", "SI-EXIT", "PAY-SI",
    }


# ⑦ s5 유지보수·보안관제 연간 용역 갱신 -------------------------------------- #
def test_s5_maintenance_scenario(tmp_path):
    result = run("s5_maintenance", tmp_path)
    rows = audit_rows(tmp_path, "s5_maintenance")
    assert len(rows) == 7
    assert [card.rule_id for card in result.cards] == ["MNT-CONTINUITY", "MNT-LABOR", "MNT-SLA"]
    assert len(result.deferred) == 4
    fired = {rule_of(row) for row in rows}
    assert fired == {
        "MNT-CONTINUITY", "MNT-LABOR", "MNT-SLA", "MNT-STAFF", "MNT-PRICE",
        "PRIV-01", "BID-LONGTERM",
    }


# ⑧ s6 SaaS·생성형 AI 구독 -------------------------------------------------- #
def test_s6_saas_scenario(tmp_path):
    result = run("s6_saas", tmp_path)
    rows = audit_rows(tmp_path, "s6_saas")
    assert len(rows) == 8
    assert [card.rule_id for card in result.cards] == ["SAAS-TERMS", "SAAS-CARD", "SAAS-USERS"]
    assert len(result.deferred) == 5
    fired = {rule_of(row) for row in rows}
    assert fired == {
        "SAAS-TERMS", "SAAS-CARD", "SAAS-USERS", "SAAS-TRAIN", "SAAS-RETURN",
        "SAAS-PREPAY", "PRIV-OVERSEAS", "AI-GUIDE",
    }


# ⑨ 3대 사고지점 — 선행 확인 없는 대금지급 게이트 ---------------------------- #
def test_s7_payment_gate_blocks(tmp_path):
    tmp = tmp_path
    result = run("s7_payment_gate", tmp)
    rows = audit_rows(tmp, "s7_payment_gate")
    assert len(rows) == 3 and result.card_count == 3
    assert [card.rule_id for card in result.cards] == ["AXIS-PAY", "PAY-FIRE", "PAY-ELEC"]
    assert all(card.axis == "선행확인" for card in result.cards)
    assert all(card.domain == "대금지급" for card in result.cards)
    # 카드 문안에 '정보보안 담당부서 확인'이 근거로 들어간다
    assert "정보보안 담당부서의 확인" in result.cards[0].evidence[0].quote


# ⑩ 3대 사고지점 — 변경계약 누락 게이트 -------------------------------------- #
def test_s8_change_gate_blocks(tmp_path):
    result = run("s8_change_gate", tmp_path)
    rows = audit_rows(tmp_path, "s8_change_gate")
    assert len(rows) == 2 and result.card_count == 2
    assert [card.rule_id for card in result.cards] == ["AXIS-CHANGE", "SI-CHANGE"]
    assert all(card.axis == "변경계약" for card in result.cards)


# ⑪ 3대 사고지점 — 계약유형 판단 오류 (룰셋 축 존재 확인) --------------------- #
def test_three_axes_are_defined_in_ruleset():
    rules = load_ruleset(ROOT)
    by_axis: dict[str, list[str]] = {}
    for rule in rules:
        if rule.axis:
            by_axis.setdefault(rule.axis, []).append(rule.rule_id)
    assert set(by_axis) == {"계약유형", "변경계약", "선행확인"}
    assert "AXIS-TYPE" in by_axis["계약유형"] and "BID-SEPARATE" in by_axis["계약유형"]
    assert "AXIS-CHANGE" in by_axis["변경계약"]
    assert "AXIS-PAY" in by_axis["선행확인"]
    # 대금지급·준공·변경 게이트 규칙은 모두 사고지점 축을 갖는다
    for rule in rules:
        if rule.rule_id.startswith(("AXIS-", "PAY-")) or rule.rule_id == "SI-CHANGE":
            assert rule.axis, rule.rule_id


# ⑫ s9 제외 — 카드 파일 미생성 ----------------------------------------------- #
def test_s9_silent_makes_no_cards_file(tmp_path):
    result = run("s9_silent", tmp_path)
    assert result.card_count == 0
    out_dir = tmp_path / "out" / "s9_silent"
    assert not (out_dir / "cards.html").exists()
    assert (out_dir / "silent.log").exists()
    assert len((out_dir / "silent.log").read_text(encoding="utf-8").splitlines()) == 1
    rows = audit_rows(tmp_path, "s9_silent")
    assert len(rows) == 10
    assert all(row["label"] == "SKIP" for row in rows)


# ⑬ s10 원장 기억 — 이미 확인·해당 없음 한 항목은 다시 묻지 않는다 ----------- #
def test_s10_ledger_memory_skips_closed_checks(tmp_path):
    result = run("s10_memory", tmp_path)
    rows = audit_rows(tmp_path, "s10_memory")
    assert len(rows) == 8
    assert result.card_count == 3 and len(result.deferred) == 3
    confirmed = [row for row in rows if row["reason_code"] == "R_ALREADY_CONFIRMED"]
    na = [row for row in rows if row["reason_code"] == "R_ALREADY_NA"]
    assert len(confirmed) == 1 and rule_of(confirmed[0]) == "AXIS-TYPE"
    assert len(na) == 1 and rule_of(na[0]) == "LAW-FIRE"
    assert confirmed[0]["label"] == "AUTO_PASS" and na[0]["label"] == "AUTO_PASS"
    assert {card.rule_id for card in result.cards} == {"DEPT-OWNER", "SEC-ZONE", "LAW-BUILD"}


# ⑭ s11 예산 — 카드 2장 + 6개 이월, 이월은 드롭이 아니다 -------------------- #
def test_s11_budget_two_cards_and_six_deferred(tmp_path):
    result = run("s11_budget", tmp_path)
    rows = audit_rows(tmp_path, "s11_budget")
    assert result.card_count == 2 and len(result.deferred) == 6
    assert [card.rule_id for card in result.cards] == ["AXIS-TYPE", "DEPT-OWNER"]
    assert result.deferred[0]["next_ask_at"].startswith("2026-12-18T07:00")
    deferred = [row for row in rows if row["reason_code"] == "R_BUDGET"]
    assert len(deferred) == 6
    assert all(row["label"] == "CHECK_CARD" and row["approval"] == "deferred" for row in deferred)
    assert all(row["action_status"] == "deferred" for row in deferred)


# ⑮ s12 확인·보류 기록 ------------------------------------------------------ #
def test_s12_approve_and_hold_are_recorded(tmp_path):
    result = run("s12_approve", tmp_path)
    actions = [
        json.loads(line)
        for line in (tmp_path / "out" / "s12_approve" / "actions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [a["status"] for a in actions] == ["executed", "held"]
    assert actions[1]["re_ask_at"].startswith("2026-12-18T07:00")
    rows = audit_rows(tmp_path, "s12_approve")
    card_rows = {rule_of(row): row for row in rows if row["card_id"] and row["reason_code"] is None}
    assert card_rows["AXIS-TYPE"]["approval"] == "approved"
    assert card_rows["AXIS-TYPE"]["action_status"] == "executed"
    assert card_rows["AXIS-TYPE"]["idempotency_key"].startswith("chk_20261217_")
    assert card_rows["DEPT-OWNER"]["approval"] == "held"
    assert card_rows["DEPT-OWNER"]["action_status"] == "held_for_reask"
    assert card_rows["LAW-FIRE"]["approval"] == "pending"
    assert card_rows["LAW-FIRE"]["action_status"] == "proposed"
    assert len(result.executed) == 2


# ⑯ s13 해당 없음 → 실행 0건, 다음 실행에서 재질문 0회 ----------------------- #
def test_s13_na_records_no_side_effect_and_never_returns(tmp_path):
    result = run("s13_na", tmp_path)
    assert [record.get("status") for record in result.executed] == ["na_recorded"]
    actions = (tmp_path / "out" / "s13_na" / "actions.jsonl").read_text(encoding="utf-8")
    assert '"status": "executed"' not in actions
    assert '"status": "na_recorded"' in actions

    again = run("s13_na", tmp_path, fresh=False, decisions={})
    assert [card.rule_id for card in again.cards] == ["AXIS-TYPE", "LAW-FIRE", "SEC-ZONE"]
    rows = audit_rows(tmp_path, "s13_na")
    dept = [row for row in rows if rule_of(row) == "DEPT-OWNER"]
    assert dept and dept[0]["label"] == "AUTO_PASS" and dept[0]["reason_code"] == "R_ALREADY_NA"


# ⑰ 멱등키가 중복되면 두 번째 실행은 건너뛴다 -------------------------------- #
def test_duplicate_idempotency_is_skipped(tmp_path):
    card = Card(
        card_id="card_02",
        event_id="evt_20261217_0001",
        rule_id="AXIS-TYPE",
        check_key="PRJ-2026-IT-101|AXIS-TYPE",
        question="물품·공사·용역 중 어떤 계약 유형으로 발주하나요?",
        why_now="기획·착수 단계",
        choices=[Choice(id="approve", label="확인 완료", effect="원장에 기록")],
        default_outcome="계약 유형이 섞인 채로 진행될 수 있음",
        undo_cost="절차를 다시 밟아야 함",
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


# ⑱ 감사 로그는 판정 단위 1줄 16필드, SKIP도 남는다 --------------------------- #
def test_audit_has_sixteen_fields_for_every_row(tmp_path):
    run("s1_normal", tmp_path)
    rows = audit_rows(tmp_path, "s1_normal")
    expected = {
        "run_id", "event_id", "label", "card_id", "reason_code", "effects", "rules_fired",
        "evidence", "tools_called", "budget", "approval", "action_status", "idempotency_key",
        "undo_window", "trace_url", "ts",
    }
    assert len(rows) == 56
    for row in rows:
        assert set(row) == expected
    assert sum(1 for row in rows if row["label"] == "SKIP") == 11
    assert all(row["effects"]["project_id"] is not None for row in rows)


# ⑲ 카드 질문은 40자 이내, 근거 인용이 있다 ---------------------------------- #
@pytest.mark.parametrize("scenario", ["s1_normal", "s6_saas", "s7_payment_gate"])
def test_card_fields(tmp_path, scenario):
    result = run(scenario, tmp_path)
    assert result.cards
    for card in result.cards:
        assert 0 < len(card.question) <= 40
        assert card.evidence, card.rule_id
        assert any(choice.id == "approve" for choice in card.choices)
        assert card.default_outcome
        assert card.undo_cost


# ⑳ 개인화 — 값을 바꾸면 판정이 달라진다 ------------------------------------- #
def test_profile_threshold_and_always_na_change_verdict():
    rules = load_ruleset(ROOT)
    profile = load_profile(ROOT)
    event = next(e for e in load_events_file(ROOT / "data" / "sample_events.json") if e.event_id == "evt_20261217_0001")
    baseline = gate_mod.evaluate_event(event, now=NOW, profile=profile, ruleset=rules)
    assert [r.rule.rule_id for r in baseline] == [
        "AXIS-TYPE", "DEPT-OWNER", "LAW-FIRE", "SEC-ZONE", "LAW-BUILD",
        "OPS-DOWNTIME", "BID-SEPARATE", "BID-AMT",
    ]
    assert all(r.label == "CHECK_CARD" for r in baseline)

    high = profile.model_copy(deep=True)
    high.preferences = {**profile.preferences, "bid_review_threshold_krw": 500_000_000}
    ids = [r.rule.rule_id for r in gate_mod.evaluate_event(event, now=NOW, profile=high, ruleset=rules)]
    assert "BID-AMT" not in ids and len(ids) == 7

    na_profile = profile.model_copy(deep=True)
    na_profile.preferences = {**profile.preferences, "always_na_rules": ["AXIS-TYPE"]}
    result = gate_mod.evaluate_event(event, now=NOW, profile=na_profile, ruleset=rules)
    axis = next(r for r in result if r.rule.rule_id == "AXIS-TYPE")
    assert axis.label == "AUTO_PASS" and axis.reason_code == "R_ALREADY_NA"
    assert "profile:always_na" in axis.rules_fired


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


# ㉑ 적대적 홀드아웃 5건 — 문구·금액 위치 때문에 체크 항목이 사라지지 않는다 --- #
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
    assert total == ADV["meta"]["expected_rows"] == 12
    adv4 = next(e for e in events if e.event_id == "evt_adv_0004")
    assert adv4.scope.amount_krw == 150_000_000
    assert "BID-AMT" in ADV["events"][3]["expected_checks"]


# ㉒ B1 회귀 — 중복 재수신이 미결 항목을 덮어쓰지 않는다 ----------------------- #
def test_pending_check_survives_duplicate_and_partial_decision(tmp_path):
    run("s2_datacenter", tmp_path, decisions={"card_01": "approve"})
    ledger_path = tmp_path / "state" / "s2_datacenter" / "ledger.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert ledger["checks"]["PRJ-2026-IT-101|AXIS-TYPE"]["status"] == "confirmed"
    assert ledger["checks"]["PRJ-2026-IT-101|DEPT-OWNER"]["status"] == "pending"
    assert ledger["checks"]["PRJ-2026-IT-101|LAW-FIRE"]["status"] == "pending"
    assert ledger["checks"]["PRJ-2026-IT-101|SEC-ZONE"]["status"] == "deferred"
    # 중복 재수신(0002)이 와도 이벤트 원장 줄은 0001 그대로다
    assert ledger["hashes"][ledger["events"]["evt_20261217_0001"]["content_hash"]] == "evt_20261217_0001"

    again = run("s2_datacenter", tmp_path, fresh=False, decisions={})
    assert [card.rule_id for card in again.cards] == ["DEPT-OWNER", "LAW-FIRE", "SEC-ZONE"]
    rows = audit_rows(tmp_path, "s2_datacenter")
    axis = next(r for r in rows if rule_of(r) == "AXIS-TYPE")
    assert axis["label"] == "AUTO_PASS" and axis["reason_code"] == "R_ALREADY_CONFIRMED"
    dup = rows_of(rows, "evt_20261217_0002")
    assert dup and dup[0]["reason_code"] == "R_DUP"
    ledger2 = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert ledger2["checks"]["PRJ-2026-IT-101|LAW-FIRE"]["status"] == "pending"
    assert ledger2["checks"]["PRJ-2026-IT-101|AXIS-TYPE"]["status"] == "confirmed"


# ㉓ 이번 실행 안에서 같은 사업·같은 체크 항목은 한 번만 카드로 올린다 --------- #
def test_same_check_key_is_asked_once_per_run():
    rules = load_ruleset(ROOT)
    profile = load_profile(ROOT)
    events = load_events_file(ROOT / "data" / "sample_events.json")
    base = next(e for e in events if e.event_id == "evt_20261217_0001")
    second = base.model_copy(
        update={
            "event_id": "evt_20261217_0901",
            "title": "전산실 공사·증설 착수 — 발주 전 확인 요청",
            "received_at": datetime.fromisoformat("2026-12-17T06:00:00+09:00"),
        }
    )
    second.content_hash = content_hash(second)
    seen: set[str] = set()
    first_rows = gate_mod.evaluate_event(base, now=NOW, profile=profile, ruleset=rules, seen_checks=seen)
    second_rows = gate_mod.evaluate_event(second, now=NOW, profile=profile, ruleset=rules, seen_checks=seen)
    assert [r.label for r in first_rows] == ["CHECK_CARD"] * 8
    assert [r.label for r in second_rows] == ["SKIP"] * 8
    assert {r.reason_code for r in second_rows} == {"R_DUP_CHECK"}


# ㉔ 기한 창이 열리면 예약해 둔 체크 항목이 카드 후보가 된다 -------------------- #
def test_reserved_check_opens_when_window_opens():
    rules = load_ruleset(ROOT)
    profile = load_profile(ROOT)
    event = next(e for e in load_events_file(ROOT / "data" / "sample_events.json") if e.event_id == "evt_20261217_0004")
    closed = gate_mod.evaluate_event(event, now=NOW, profile=profile, ruleset=rules)
    assert all(r.label == "AUTO_PASS" and r.reason_code == "R_NOT_YET" for r in closed)
    assert closed[0].reserved_at is not None
    assert closed[0].reserved_at.isoformat().startswith("2026-12-20T07:00")
    later = datetime.fromisoformat("2026-12-20T07:00:00+09:00")
    opened = gate_mod.evaluate_event(event, now=later, profile=profile, ruleset=rules)
    assert all(r.label == "CHECK_CARD" for r in opened)
    assert {r.rule.rule_id for r in opened} == {
        "AXIS-TYPE", "SEC-REVIEW", "BID-SW-SPLIT", "MNT-FEE", "LIC-UNIT", "OPS-YEAREND", "BID-AMT",
    }


# ㉕ make decide 경로 — 체크포인트에서 이어서 확인한다 ------------------------- #
def test_decide_resumes_interrupted_run(tmp_path):
    run("s2_datacenter", tmp_path)
    state_dir = tmp_path / "state" / "s2_datacenter"
    assert (tmp_path / "out" / "s2_datacenter" / "actions.jsonl").exists() is False
    result = graph_mod.decide("card_01", "approve", root=ROOT, state_dir=state_dir)
    executed = [record for record in result.executed if record.get("status") == "executed"]
    assert len(executed) == 1 and executed[0]["rule_id"] == "AXIS-TYPE"
    rows = audit_rows(tmp_path, "s2_datacenter")
    axis = next(r for r in rows if rule_of(r) == "AXIS-TYPE")
    assert axis["approval"] == "approved"
    ledger = json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))
    assert ledger["checks"]["PRJ-2026-IT-101|AXIS-TYPE"]["status"] == "confirmed"
    assert ledger["checks"]["PRJ-2026-IT-101|DEPT-OWNER"]["status"] == "pending"
    assert check_key("PRJ-2026-IT-101", "AXIS-TYPE") == "PRJ-2026-IT-101|AXIS-TYPE"
    assert isinstance(
        Event(event_id="e", source="s", type="t", received_at=NOW, title="t", scope=ProjectScope(project_id="p")),
        Event,
    )
