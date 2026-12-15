"""결정 게이트 — 규칙 4항과 판정 순서. 모델은 이 판정을 바꿀 수 없다.

순서(고정):
  ① 중복·처리 완료·기한 지남·자격 미달          → AUTO_DROP
  ② 되돌릴 수 없음 4항에 하나도 안 걸림          → SILENT_PREP (R_REVERSIBLE)
  ③ 걸리지만 결정 기한이 아직 열리지 않음        → SILENT_PREP (R_NOT_YET, 카드 예약)
  ④ 나머지                                        → DECISION_CARD

되돌릴 수 없음 4항:
  amount_krw > 0 / 본인 주소 외 recipients / attendees > 1 / deletes > 0
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .budget import next_briefing
from .models import Event, Label, Profile


# 되돌릴 수 없음 4항 — 이름은 감사 로그의 rules_fired에 그대로 남는다.
def irreversible_rules(event: Event, profile: Profile) -> list[str]:
    self_addresses = {a.lower() for a in profile.self_addresses}
    fired: list[str] = []
    if (event.effects.amount_krw or 0) > 0:
        fired.append("money_gt_0")
    if any(r.lower() not in self_addresses for r in event.effects.recipients):
        fired.append("external_send")
    if event.effects.attendees > 1:
        fired.append("commitment")
    if event.effects.deletes > 0:
        fired.append("delete")
    return fired


def decision_window_open(event: Event, profile: Profile, now: datetime) -> bool:
    """기한이 `decision_window_days` 안으로 들어왔는가. 기한이 없으면 지금 묻는다."""
    if event.deadline is None:
        return True
    return (event.deadline - now) <= timedelta(days=profile.decision_window_days)


# --- 결정이 아닌 것을 걸러내는 문구 규칙(결정론) ------------------------------ #
DONE_MARKERS = ("병합 완료", "처리 완료", "이미 처리", "조치 완료")
PROMO_MARKERS = ("광고", "얼리버드", "뉴스레터", "수신 거부", "할인 쿠폰")
REFERENCE_MARKERS = ("결정할 것도", "기한도 없다", "참고용")
NO_ACTION_MARKERS = ("회신 불필요", "회신이 필요 없", "수신 확인만")
NOTIFICATION_TYPES = ("delivery_update",)

# 요강 자격 문구 → profile.eligibility 키
ELIGIBILITY_RULES: tuple[tuple[str, str], ...] = (
    ("재학 중인", "enrolled_student"),
    ("졸업생은 참가할 수 없", "enrolled_student"),
    ("지도교수", "enrolled_student"),
)


@dataclass
class GateResult:
    label: Label
    reason_code: str | None
    rules_fired: list[str]
    action: str  # 실제로 한 일 / 할 일(auto_log 한 줄)
    detail: str = ""
    evidence_quote: str = ""
    reserved_at: datetime | None = None
    carry: bool = False
    extra: dict = field(default_factory=dict)


def _quote(text: str, marker: str) -> str:
    """인용문 1개 — 마커가 있는 문장을 최대 200자로 잘라 돌려준다."""
    idx = text.find(marker)
    if idx < 0:
        return text.strip()[:200]
    start = max(0, idx - 60)
    end = min(len(text), idx + len(marker) + 120)
    return " ".join(text[start:end].split())[:200]


def _eligibility_failure(event: Event, profile: Profile) -> str | None:
    lowered = event.text
    for marker, key in ELIGIBILITY_RULES:
        if marker not in lowered:
            continue
        required = profile.eligibility.get(key)
        if required is False:
            return _quote(event.text, marker)
    return None


def drop_reason(event: Event, profile: Profile, now: datetime) -> tuple[str, str, str] | None:
    """AUTO_DROP 사유 (사유 코드, 실제로 한 일, 상세) 또는 None."""
    if event.deadline is not None and event.deadline < now:
        return ("R_EXPIRED", "기록만 하고 다음 시즌 후보로 남긴다", f"기한 {event.deadline.isoformat()} 경과")
    quote = _eligibility_failure(event, profile)
    if quote:
        return ("R_ELIG_FAIL", "자격 문구를 인용해 제외한다", quote)
    text = event.text
    if any(m in text for m in DONE_MARKERS):
        return ("R_DONE", "1줄 기록만 한다", "이미 처리된 일")
    if any(m in text for m in PROMO_MARKERS):
        return ("R_PROMO", "기록만 한다", "광고·홍보, 결제·회신 요구 없음")
    if any(m in text for m in REFERENCE_MARKERS):
        return ("R_REFERENCE", "색인에만 넣는다", "참고용 메모, 결정할 것이 없음")
    if event.type in NOTIFICATION_TYPES or any(m in text for m in NO_ACTION_MARKERS):
        return ("R_NO_ACTION", "1줄 기록만 한다", "알림성 통지, 사용자가 할 일 없음")
    return None


# 처리 문구는 source/type으로만 정한다(본문 해석 없이 결정론).
REVERSIBLE_ACTIONS: dict[str, str] = {
    "sync_summary": "노트에 저장하고 요약 3줄만 브리핑 하단에 남긴다",
    "note_captured": "노트 색인에 넣고 복습 목록에 추가한다",
    "mail_received": "처리 표시하고 체크리스트 항목을 갱신한다",
    "invite_received": "후보 시각만 개인 캘린더에 임시로 표시한다",
    "calendar_changed": "개인 캘린더에만 반영하고 출발 알림을 다시 계산한다",
    "deadline_scan": "체크리스트를 갱신한다",
    "renewal_due": "가계부에 예정 지출로 기록한다",
    "delivery_update": "수령 기록만 남긴다",
}

REASON_ACTIONS: dict[str, str] = {
    "R_DUP": "카드 추가 없이 1줄 기록",
    "R_USER_REJECTED": "재제안하지 않고 기본값 유지로 기록",
    "R_BUDGET": "오늘은 묻지 않고 다음 질문 시각으로 이월",
    "R_LOW_CONFIDENCE": "추천 없이 보류, 다음 실행에서 원문을 다시 읽는다",
    "R_SOURCE_UNAVAILABLE": "추측으로 채우지 않고 보류",
    "R_NOT_YET": "준비만 하고 카드 날짜를 예약",
}


def classify(
    event: Event,
    now: datetime,
    profile: Profile,
    *,
    dup_state: str = "new",
    resurfaced: int = 0,
) -> GateResult:
    """한 사건의 판정. 순서를 바꾸면 데이터셋 검증이 깨진다."""

    # 이월: 아직 결정되지 않은 카드는 중복이 아니다. 계속 카드다.
    carry = dup_state == "carry"
    if dup_state == "rejected":
        return GateResult(
            label="AUTO_DROP",
            reason_code="R_USER_REJECTED",
            rules_fired=["user_rejected"],
            action=REASON_ACTIONS["R_USER_REJECTED"],
            detail="사용자가 버린 사건 — 다시 묻지 않는다",
        )
    if dup_state == "dup":
        return GateResult(
            label="AUTO_DROP",
            reason_code="R_DUP",
            rules_fired=["duplicate_content_hash"],
            action=REASON_ACTIONS["R_DUP"],
            detail="같은 사건을 이미 처리했다",
        )

    fired = irreversible_rules(event, profile)

    # ① 기한 지남·자격 미달·처리 완료·광고·참고용·알림성
    drop = drop_reason(event, profile, now)
    if drop is not None:
        code, action, detail = drop
        return GateResult(
            label="AUTO_DROP",
            reason_code=code,
            rules_fired=["auto_drop:" + code.lower()],
            action=action,
            detail=detail,
        )

    # ②' 개인화 — auto_pay_under_krw 이하 결제는 '되돌릴 수 있는 일'로 취급한다
    amount = event.effects.amount_krw or 0
    if (
        fired == ["money_gt_0"]
        and profile.auto_pay_under_krw > 0
        and amount <= profile.auto_pay_under_krw
    ):
        return GateResult(
            label="SILENT_PREP",
            reason_code="R_REVERSIBLE",
            rules_fired=[*fired, "auto_pay_under_krw"],
            action="결제를 그대로 진행하고 가계부에 기록한다",
            detail=f"auto_pay_under_krw={profile.auto_pay_under_krw} 이하 결제",
        )

    # ② 되돌릴 수 있는 일 — 묻지 않는다
    if not fired:
        return GateResult(
            label="SILENT_PREP",
            reason_code="R_REVERSIBLE",
            rules_fired=["reversible"],
            action=REVERSIBLE_ACTIONS.get(event.type, "되돌릴 수 있는 준비만 하고 기록한다"),
        )

    # ③ 되돌릴 수 없지만 결정 기한이 아직
    if not decision_window_open(event, profile, now):
        assert event.deadline is not None
        opens_at = event.deadline - timedelta(days=profile.decision_window_days)
        return GateResult(
            label="SILENT_PREP",
            reason_code="R_NOT_YET",
            rules_fired=[*fired, "window_closed"],
            action=(
                f"{REASON_ACTIONS['R_NOT_YET']} "
                f"({next_briefing(now, profile.briefing_at, opens_at):%m-%d %H:%M})"
            ),
            reserved_at=next_briefing(now, profile.briefing_at, opens_at),
        )

    # ④ 나머지 — 카드
    return GateResult(
        label="DECISION_CARD",
        reason_code=None,
        rules_fired=fired,
        action="카드로 올린다",
        carry=carry,
    )
