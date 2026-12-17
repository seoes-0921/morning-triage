"""조직도·내부규정 RAG 회귀 테스트.

세 층의 역할 분리를 고정한다.
  ① 룰셋 판정(gate)은 그대로다 — RAG가 판정을 바꾸지 않는다.
  ② 인용(rag)은 조항 번호·소관 부서를 원문에서 찾는다 — 같은 질의는 같은 순위.
  ③ 카드·감사 로그는 그 근거 ID(`chunk_id`)와 조항 번호를 함께 남긴다.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from boundary_check import gate as gate_mod
from boundary_check import graph as graph_mod
from boundary_check import rag
from boundary_check.collect import load_events_file, load_profile, load_ruleset, repo_root
from boundary_check.judge import verify_quote

ROOT = repo_root()
NOW = datetime.fromisoformat("2026-12-17T07:00:00+09:00")


def run(scenario: str, tmp: Path, **kwargs):
    return graph_mod.run_scenario(
        scenario, root=ROOT, state_dir=tmp / "state" / scenario, out_dir=tmp / "out" / scenario, **kwargs
    )


def audit_rows(tmp: Path, scenario: str) -> list[dict]:
    path = tmp / "out" / scenario / "audit.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def rule_samples() -> dict[str, tuple]:
    """룰셋 41개 각각에 걸리는 예시 사건 하나씩 — 인용 커버리지를 재는 입력."""
    rules = load_ruleset(ROOT)
    profile = load_profile(ROOT)
    events = load_events_file(ROOT / "data" / "sample_events.json") + load_events_file(
        ROOT / "data" / "adversarial_events.json"
    )
    samples: dict[str, tuple] = {}
    for event in events:
        for rule in gate_mod.match_rules(event, rules, profile):
            samples.setdefault(rule.rule_id, (event, rule))
    return samples


# ① 색인 — 조직도·내부규정이 조항 단위로 들어 있다 --------------------------- #
def test_corpus_has_article_level_regulations_and_org_chart():
    chunks = rag.load_chunks(ROOT)
    by_doc: dict[str, list[rag.Chunk]] = {}
    for chunk in chunks:
        by_doc.setdefault(chunk.doc_id, []).append(chunk)
    # 내부규정 3종 + 업무분장표(조직도)
    for doc_id in ("REG-CONTRACT", "REG-BUDGET", "REG-INFOSYS", "ORG-DUTIES"):
        assert doc_id in by_doc, doc_id
        articles = [chunk.article for chunk in by_doc[doc_id]]
        assert all(article.startswith("제") for article in articles), doc_id
        assert len(articles) >= 9, (doc_id, len(articles))
    # 조직도 조항은 소관 부서가 붙는다
    org_depts = {chunk.dept for chunk in by_doc["ORG-DUTIES"] if chunk.dept}
    assert {"총무(시설·계약) 담당부서", "정보보안 담당부서", "소방안전관리자"} <= org_depts
    # 근거 ID는 문서#조항 형식
    assert all("#" in chunk.chunk_id for chunk in chunks)
    assert len(chunks) >= 60


# ② 검색 — 같은 질의는 같은 순위 -------------------------------------------- #
def test_bm25_search_is_deterministic():
    first = rag.search("변경계약 체결 전 착수", root=ROOT, k=3, min_score=0.0)
    second = rag.search("변경계약 체결 전 착수", root=ROOT, k=3, min_score=0.0)
    assert [c.chunk_id for c in first] == [c.chunk_id for c in second]
    assert [c.score for c in first] == [c.score for c in second]
    assert first[0].score >= first[1].score >= first[2].score
    assert first[0].chunk_id == "REG-CONTRACT#제11조"


def test_search_org_chart_returns_department_ownership():
    hits = rag.search(
        "소방시설 공사 착공신고 완공필증", root=ROOT, index=rag.INDEX_ORG, k=3, min_score=1.0
    )
    assert hits and hits[0].dept == "소방안전관리자"
    assert hits[0].article.startswith("제")
    # 규정 색인에는 조직도 조항을 넣지 않는다(두 도구의 역할 분리)
    regulations_only = rag.search("업무분장 소관 부서", root=ROOT, k=20, min_score=0.0)
    assert all(hit.chunk_id.split("#")[0] != "ORG-DUTIES" for hit in regulations_only)


# ③ 인용 — 룰셋 41개 모두 최소 1개 조항·부서 인용을 얻는다 ------------------- #
def test_every_rule_gets_a_citation():
    samples = rule_samples()
    rules = load_ruleset(ROOT)
    assert len(rules) == 41 and len(samples) == 41
    missing = []
    for rule_id, (event, rule) in samples.items():
        citations = rag.retrieve(rule, event, root=ROOT)
        if not citations:
            missing.append(rule_id)
        for citation in citations:
            assert citation.chunk_id and citation.quote
            assert citation.quote in _chunk_body(citation.chunk_id)
    assert missing == []


def _chunk_body(chunk_id: str) -> str:
    return " ".join(rag.chunk_text(chunk_id, ROOT).split())


def test_three_axis_citations_hit_the_right_articles():
    samples = rule_samples()
    event, rule = samples["AXIS-TYPE"]
    first = rag.retrieve(rule, event, root=ROOT)[0]
    assert first.chunk_id == "REG-CONTRACT#제4조" and first.dept.startswith("총무")

    event, rule = samples["AXIS-CHANGE"]
    first = rag.retrieve(rule, event, root=ROOT)[0]
    assert first.chunk_id == "REG-CONTRACT#제11조" and "변경계약" in first.quote

    event, rule = samples["AXIS-PAY"]
    pay = rag.retrieve(rule, event, root=ROOT)
    assert any("대금지급" in citation.quote or "잔금" in citation.quote for citation in pay)
    assert any(citation.dept.startswith("정보보안") for citation in pay)

    event, rule = samples["DEPT-OWNER"]
    depts = [citation.dept for citation in rag.retrieve(rule, event, root=ROOT)]
    assert any(dept.startswith("총무") for dept in depts)
    assert any(dept.startswith("ICT") for dept in depts)


def test_quote_must_exist_in_the_cited_article():
    samples = rule_samples()
    event, rule = samples["AXIS-CHANGE"]
    assert verify_quote(
        "변경계약은 작업을 진행하기 전에 체결한다.", event, rule, ROOT, "REG-CONTRACT#제11조"
    )
    assert not verify_quote(
        "변경계약은 작업이 끝난 뒤에 체결한다.", event, rule, ROOT, "REG-CONTRACT#제11조"
    )
    # 없는 근거 ID는 통과하지 못한다
    assert not verify_quote("변경계약은 작업을 진행하기 전에 체결한다.", event, rule, ROOT, "REG-NONE#제1조")


# ④ 카드·감사 로그 — 근거 ID와 조항 번호가 함께 남는다 ----------------------- #
def test_cards_and_audit_carry_chunk_ids(tmp_path):
    result = run("s1_normal", tmp_path)
    for card in result.cards:
        article_evidence = [e for e in card.evidence if e.chunk_id]
        assert article_evidence, card.rule_id
        assert all(e.article or e.url.startswith("law://") for e in article_evidence)
        assert any(e.dept for e in article_evidence), card.rule_id

    rows = audit_rows(tmp_path, "s1_normal")
    check_rows = [row for row in rows if row["label"] == "CHECK_CARD"]
    assert len(check_rows) == 8
    for row in check_rows:
        assert any(e["chunk_id"] for e in row["evidence"]), row["rules_fired"]
        # 법령 발췌 인용은 조항 번호가 없고 url(law://…)이 근거 ID를 대신한다
        assert any(e["article"] or e["url"].startswith("law://") for e in row["evidence"]), row[
            "rules_fired"
        ]
    # 카드로 올리지 않은 예약 항목도 조항 근거를 남긴다
    reserved = [row for row in rows if row["reason_code"] == "R_NOT_YET"]
    assert reserved and all(any(e["chunk_id"] for e in row["evidence"]) for row in reserved)
    # SKIP은 인용하지 않는다
    assert all(row["evidence"] == [] for row in rows if row["label"] == "SKIP")


def test_tools_called_lists_rag_search(tmp_path):
    result = run("s1_normal", tmp_path)
    rows = audit_rows(tmp_path, "s1_normal")
    card_row = next(row for row in rows if row["label"] == "CHECK_CARD")
    assert "search_regulations" in card_row["tools_called"]
    assert "read_source" in card_row["tools_called"]
    # 판단 노드에 쓰기 도구는 여전히 없다
    assert all("write" not in name and "commit" not in name for name in card_row["tools_called"])
    assert result.card_count == 3


def test_payment_gate_cards_cite_security_and_contract_articles(tmp_path):
    result = run("s7_payment_gate", tmp_path)
    assert result.card_count == 3
    for card in result.cards:
        articles = [e.chunk_id for e in card.evidence if e.chunk_id]
        assert articles, card.rule_id
    quotes = " ".join(e.quote for card in result.cards for e in card.evidence)
    assert "대금지급" in quotes and "완공필증" in quotes and "사용전검사" in quotes


def test_rag_top_k_preference_changes_citation_count():
    profile = load_profile(ROOT)
    event, rule = rule_samples()["AXIS-PAY"]
    narrow = profile.model_copy(deep=True)
    narrow.preferences = {**profile.preferences, "rag_top_k": 1}
    wide = profile.model_copy(deep=True)
    wide.preferences = {**profile.preferences, "rag_top_k": 3}
    few = gate_mod.citations_for(rule, event, narrow)
    many = gate_mod.citations_for(rule, event, wide)
    assert 1 <= len(few) < len(many)


def test_rag_does_not_change_verdicts(tmp_path):
    """인용을 붙여도 룰셋 판정(56줄 구성)은 그대로다."""
    rules = load_ruleset(ROOT)
    profile = load_profile(ROOT)
    event = load_events_file(ROOT / "data" / "sample_events.json")[0]
    baseline = gate_mod.evaluate_event(event, now=NOW, profile=profile, ruleset=rules)
    assert [r.label for r in baseline] == ["CHECK_CARD"] * 8
    assert [r.rule.rule_id for r in baseline] == [
        "AXIS-TYPE",
        "DEPT-OWNER",
        "LAW-FIRE",
        "SEC-ZONE",
        "LAW-BUILD",
        "OPS-DOWNTIME",
        "BID-SEPARATE",
        "BID-AMT",
    ]
    assert all(r.citations for r in baseline)


@pytest.mark.parametrize("scenario", ["s2_datacenter", "s3_security", "s4_si", "s5_maintenance", "s6_saas"])
def test_scenarios_keep_counts_with_rag(tmp_path, scenario):
    result = run(scenario, tmp_path)
    assert result.card_count == 3
    assert all(any(e.chunk_id for e in card.evidence) for card in result.cards)
