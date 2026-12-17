"""바운더리 게이트 — 룰셋 매칭과 판정 순서. 모델은 이 판정을 바꿀 수 없다.

순서(고정):
  ① 중복(이벤트 해시·이번 실행 내 같은 체크 키)                 → SKIP
  ② 기한 지남                                                  → SKIP (R_STAGE_DONE)
  ③ 룰셋의 when에 맞는 체크 항목을 만든다.
     맞는 항목이 하나라도 있으면 문구 규칙(광고·공지 등)으로 버리지 않는다.  ← B2 가드
  ④ 항목마다 원장(사업|규칙) 확인:
        확인 완료 → AUTO_PASS (R_ALREADY_CONFIRMED)
        해당 없음 → AUTO_PASS (R_ALREADY_NA)
        기한 창 밖 → AUTO_PASS (R_NOT_YET, 다음 브리핑 예약)
        나머지     → CHECK_CARD
  ⑤ 맞는 항목이 없을 때만 문구 규칙으로 SKIP (광고·공지·알림·업무 범위 밖).

판정에 쓰는 값은 구조화된 scope(유형·단계·금액·플래그)뿐이다. 제목·본문 문구는
어떤 체크 항목이 걸리는지를 정하지 못한다(문구 규칙은 '걸린 항목이 없을 때'의 제외에만 쓴다).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import rag as rag_mod
from .budget import next_briefing
from .dedupe import check_key
from .models import Event, Label, Profile, Rule


# --------------------------------------------------------------------------- #
# 룰셋 매칭
# --------------------------------------------------------------------------- #
def rule_matches(rule: Rule, event: Event, profile: Profile) -> bool:
    w = rule.when
    scope = event.scope
    has_condition = bool(
        w.kinds or w.stages or w.event_types or w.flags_any or w.flags_all
        or w.min_amount_krw is not None or w.amount_gte_pref
    )
    if not has_condition:
        return False
    if w.kinds and scope.kind not in w.kinds:
        return False
    if w.stages and scope.stage not in w.stages:
        return False
    if w.event_types and event.type not in w.event_types:
        return False
    if w.flags_any and not any(f in scope.flags for f in w.flags_any):
        return False
    if w.flags_all and not all(f in scope.flags for f in w.flags_all):
        return False
    if w.min_amount_krw is not None and scope.amount_krw < w.min_amount_krw:
        return False
    if w.amount_gte_pref:
        threshold = int(profile.preferences.get(w.amount_gte_pref, 0) or 0)
        if threshold <= 0 or scope.amount_krw < threshold:
            return False
    return True


def match_rules(event: Event, ruleset: list[Rule], profile: Profile) -> list[Rule]:
    matched = [r for r in ruleset if rule_matches(r, event, profile)]
    return sorted(matched, key=lambda r: (r.priority, r.rule_id))


def window_open(event: Event, profile: Profile, now: datetime) -> bool:
    """기한이 `stage_notice_days` 안으로 들어왔는가. 기한이 없으면 지금 묻는다."""
    if event.deadline is None:
        return True
    return (event.deadline - now) <= timedelta(days=profile.stage_notice_days)


# --------------------------------------------------------------------------- #
# 문구 규칙 — 걸리는 체크 항목이 없을 때만 쓴다
# --------------------------------------------------------------------------- #
AD_MARKERS = ("광고", "프로모션", "얼리버드", "할인 쿠폰", "웨비나", "홍보", "수신 거부")
NOTICE_MARKERS = ("공지", "안내", "점검", "통지", "알림")
NO_ACTION_MARKERS = ("회신 불필요", "회신이 필요 없", "수신 확인만")

REASON_ACTIONS: dict[str, str] = {
    "R_DUP": "같은 업무 이벤트라 카드 추가 없이 1줄만 남긴다",
    "R_DUP_CHECK": "같은 사업·같은 체크 항목이 이번 실행에서 이미 카드로 올라가 생략한다",
    "R_STAGE_DONE": "기한·단계가 지나 기록만 남긴다",
    "R_AD": "광고·홍보라 기록만 한다",
    "R_NOTICE": "단순 공지·안내라 기록만 한다",
    "R_NO_ACTION": "알림성 통지, 짚을 경계가 없어 1줄만 남긴다",
    "R_OUT_OF_SCOPE": "업무 진행 이벤트가 아니거나 걸리는 체크 항목이 없어 기록만 한다",
    "R_ALREADY_CONFIRMED": "이미 확인 완료한 항목이라 다시 묻지 않는다",
    "R_ALREADY_NA": "이미 해당 없음으로 처리한 항목이라 다시 묻지 않는다",
    "R_NOT_YET": "기한이 멀어 예약만 하고 오늘은 묻지 않는다",
    "R_BUDGET": "오늘은 묻지 않고 다음 브리핑으로 이월",
    "R_LOW_CONFIDENCE": "근거 부족으로 추천 없이 보류, 다음 실행에서 원문을 다시 읽는다",
    "R_SOURCE_UNAVAILABLE": "소스를 읽지 못해 추측하지 않고 보류",
}


def text_skip_reason(event: Event) -> str:
    text = event.text
    if event.type in {"ad", "promo"} or any(m in text for m in AD_MARKERS):
        return "R_AD"
    if event.type == "notice" or any(m in text for m in NOTICE_MARKERS):
        return "R_NOTICE"
    if any(m in text for m in NO_ACTION_MARKERS):
        return "R_NO_ACTION"
    return "R_OUT_OF_SCOPE"


@dataclass
class ItemResult:
    label: Label
    reason_code: str | None
    rules_fired: list[str]
    action: str
    detail: str = ""
    rule: Rule | None = None
    check_key: str | None = None
    reserved_at: datetime | None = None
    carry: bool = False
    citations: list[dict[str, Any]] = field(default_factory=list)


def citations_for(rule: Rule, event: Event, profile: Profile) -> list[dict[str, Any]]:
    """걸린 체크 항목에 대한 규정 조항·부서 소관 인용(근거 ID 포함).

    판정을 바꾸지 않는다. 색인을 못 만들면 인용 없이 판정만 남긴다.
    """
    try:
        found = rag_mod.retrieve(
            rule,
            event,
            top_k=profile.rag_top_k,
            min_score=profile.rag_min_score,
        )
    except Exception:  # 색인 손상이 판정을 막지 않게 한다
        return []
    return [citation.as_evidence() for citation in found]


def evaluate_event(
    event: Event,
    *,
    now: datetime,
    profile: Profile,
    ruleset: list[Rule],
    dup_state: str = "new",
    ledger_checks: dict | None = None,
    seen_checks: set[str] | None = None,
) -> list[ItemResult]:
    """한 업무 이벤트를 판정한다. 결과는 체크 항목 단위(0개 이상)의 목록이다."""
    ledger_checks = ledger_checks or {}
    if seen_checks is None:
        seen_checks = set()

    # ① 같은 업무 이벤트 중복 수신
    if dup_state == "dup":
        return [
            ItemResult(
                label="SKIP",
                reason_code="R_DUP",
                rules_fired=["dup:content_hash"],
                action=REASON_ACTIONS["R_DUP"],
                detail="같은 content_hash의 업무 이벤트를 이미 처리했다",
            )
        ]

    matched = match_rules(event, ruleset, profile)

    # ② 기한 지남 — 맞는 항목이 있어도 버리는 유일한 안전 스킵
    if event.deadline is not None and event.deadline < now:
        fired = [r.rule_id for r in matched] or ["skip:r_stage_done"]
        return [
            ItemResult(
                label="SKIP",
                reason_code="R_STAGE_DONE",
                rules_fired=[*fired, "skip:r_stage_done"],
                action=REASON_ACTIONS["R_STAGE_DONE"],
                detail=f"기한 {event.deadline.isoformat()} 경과",
            )
        ]

    # ⑤ 맞는 체크 항목이 없을 때만 문구 규칙으로 SKIP
    if not matched:
        code = text_skip_reason(event)
        return [
            ItemResult(
                label="SKIP",
                reason_code=code,
                rules_fired=[f"skip:{code.lower()}"],
                action=REASON_ACTIONS[code],
                detail="룰셋의 when 조건에 맞는 체크 항목 없음",
            )
        ]

    # ③④ 맞는 항목마다 원장과 기한 창을 본다
    results: list[ItemResult] = []
    for rule in matched:
        ck = check_key(event.scope.project_id or event.event_id, rule.rule_id)
        state = ledger_checks.get(ck) or {}
        status = state.get("status")
        # 걸린 항목마다 규정 조항·부서 소관을 원문에서 찾아 둔다(판정은 바꾸지 않는다).
        citations = citations_for(rule, event, profile)
        if status == "confirmed":
            results.append(
                ItemResult(
                    label="AUTO_PASS",
                    reason_code="R_ALREADY_CONFIRMED",
                    rules_fired=[rule.rule_id, "ledger:confirmed"],
                    action=REASON_ACTIONS["R_ALREADY_CONFIRMED"],
                    detail=f"원장 {ck} 상태=confirmed",
                    rule=rule,
                    check_key=ck,
                    citations=citations,
                )
            )
            continue
        if status == "na":
            results.append(
                ItemResult(
                    label="AUTO_PASS",
                    reason_code="R_ALREADY_NA",
                    rules_fired=[rule.rule_id, "ledger:na"],
                    action=REASON_ACTIONS["R_ALREADY_NA"],
                    detail=f"원장 {ck} 상태=na",
                    rule=rule,
                    check_key=ck,
                    citations=citations,
                )
            )
            continue
        if rule.rule_id in profile.always_na_rules:
            results.append(
                ItemResult(
                    label="AUTO_PASS",
                    reason_code="R_ALREADY_NA",
                    rules_fired=[rule.rule_id, "profile:always_na"],
                    action=REASON_ACTIONS["R_ALREADY_NA"],
                    detail=f"프로필 always_na_rules에 {rule.rule_id} 포함",
                    rule=rule,
                    check_key=ck,
                    citations=citations,
                )
            )
            continue
        if not window_open(event, profile, now):
            assert event.deadline is not None
            opens_at = event.deadline - timedelta(days=profile.stage_notice_days)
            reserved_at = next_briefing(now, profile.briefing_at, opens_at)
            results.append(
                ItemResult(
                    label="AUTO_PASS",
                    reason_code="R_NOT_YET",
                    rules_fired=[rule.rule_id, "window_closed"],
                    action=(
                        f"{REASON_ACTIONS['R_NOT_YET']} "
                        f"({reserved_at:%m-%d %H:%M})"
                    ),
                    detail=f"기한 창 {opens_at:%Y-%m-%d %H:%M} 열림",
                    rule=rule,
                    check_key=ck,
                    citations=citations,
                    reserved_at=reserved_at,
                )
            )
            continue
        if ck in seen_checks:
            results.append(
                ItemResult(
                    label="SKIP",
                    reason_code="R_DUP_CHECK",
                    rules_fired=[rule.rule_id, "dup:check_key"],
                    action=REASON_ACTIONS["R_DUP_CHECK"],
                    detail=f"이번 실행에서 이미 카드로 올린 항목 {ck}",
                    rule=rule,
                    check_key=ck,
                    citations=citations,
                )
            )
            continue
        seen_checks.add(ck)
        results.append(
            ItemResult(
                label="CHECK_CARD",
                reason_code=None,
                rules_fired=[rule.rule_id],
                action="확인 카드로 올린다",
                rule=rule,
                check_key=ck,
                citations=citations,
                carry=status in {"pending", "held", "deferred"},
            )
        )
    return results
