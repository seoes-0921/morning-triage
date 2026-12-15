"""결정함(Decision Inbox) 데이터 모델.

이 모듈은 값만 담는다. 되돌릴 수 있는지 없는지의 판정은 gate.py가 규칙으로만 정하고,
카드 문안만 judge.py가 쓴다. 모델(LLM)은 판정을 바꿀 수 없다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

Label = Literal["AUTO_DROP", "SILENT_PREP", "DECISION_CARD"]

REASON_CODES: tuple[str, ...] = (
    "R_REFERENCE",
    "R_PROMO",
    "R_EXPIRED",
    "R_ELIG_FAIL",
    "R_DONE",
    "R_DUP",
    "R_NO_ACTION",
    "R_REVERSIBLE",
    "R_NOT_YET",
    "R_USER_REJECTED",
    "R_BUDGET",
    "R_LOW_CONFIDENCE",
    "R_SOURCE_UNAVAILABLE",
)

ReasonCode = Literal[
    "R_REFERENCE",
    "R_PROMO",
    "R_EXPIRED",
    "R_ELIG_FAIL",
    "R_DONE",
    "R_DUP",
    "R_NO_ACTION",
    "R_REVERSIBLE",
    "R_NOT_YET",
    "R_USER_REJECTED",
    "R_BUDGET",
    "R_LOW_CONFIDENCE",
    "R_SOURCE_UNAVAILABLE",
]

ChoiceId = Literal["approve", "hold", "discard", "alt"]

MAX_QUESTION_CHARS = 40
MAX_QUOTE_CHARS = 200


class Effects(BaseModel):
    """되돌릴 수 있는지 계산하는 재료. 본문 해석이 아니라 수집 단계에서 구조화한다."""

    amount_krw: int | None = 0
    recipients: list[str] = Field(default_factory=list)
    attendees: int = 0
    deletes: int = 0

    def audit(self) -> dict[str, Any]:
        return {
            "amount_krw": self.amount_krw or 0,
            "recipients": list(self.recipients),
            "attendees": self.attendees,
            "deletes": self.deletes,
        }


class Event(BaseModel):
    event_id: str
    source: str
    type: str
    received_at: datetime
    title: str
    body: str = ""
    deadline: datetime | None = None
    effects: Effects = Field(default_factory=Effects)
    source_url: str = ""
    content_hash: str = ""

    @property
    def text(self) -> str:
        return f"{self.title} {self.body}"


class Evidence(BaseModel):
    url: str
    quote: str

    @field_validator("quote")
    @classmethod
    def _clip(cls, v: str) -> str:
        v = " ".join(v.split())
        return v[:MAX_QUOTE_CHARS]


class Choice(BaseModel):
    id: ChoiceId
    label: str
    effect: str = ""
    cost: str = ""

    @property
    def line(self) -> str:
        if self.cost:
            return f"{self.label} — {self.effect} ({self.cost})"
        return f"{self.label} — {self.effect}"


class Card(BaseModel):
    card_id: str
    event_id: str
    question: str
    why_now: str
    choices: list[Choice] = Field(default_factory=list)
    default_outcome: str
    undo_cost: str
    evidence: list[Evidence] = Field(default_factory=list)
    recommendation: str | None = None
    rank: int = 0
    warning: bool = False
    action: str = "noop"
    confidence: float = 1.0
    default_proceeds: bool = False  # 아무것도 안 하면 되돌릴 수 없는 일이 그대로 일어나는가

    @field_validator("question")
    @classmethod
    def _question_len(cls, v: str) -> str:
        v = " ".join(v.split())
        if len(v) > MAX_QUESTION_CHARS:
            raise ValueError(f"question over {MAX_QUESTION_CHARS} chars: {v!r}")
        return v

    @property
    def approve_choice(self) -> Choice | None:
        for c in self.choices:
            if c.id == "approve":
                return c
        return None


class AuditLine(BaseModel):
    """사건 1건 = 1줄, 16필드. AUTO_DROP도 반드시 남긴다."""

    run_id: str
    event_id: str
    label: Label
    card_id: str | None
    reason_code: str | None
    effects: dict[str, Any]
    rules_fired: list[str]
    evidence: list[Evidence]
    tools_called: list[str]
    budget: dict[str, Any]
    approval: str
    action_status: str
    idempotency_key: str | None
    undo_window: str
    trace_url: str | None
    ts: datetime

    FIELDS: tuple[str, ...] = (
        "run_id",
        "event_id",
        "label",
        "card_id",
        "reason_code",
        "effects",
        "rules_fired",
        "evidence",
        "tools_called",
        "budget",
        "approval",
        "action_status",
        "idempotency_key",
        "undo_window",
        "trace_url",
        "ts",
    )

    def line(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        return {k: data[k] for k in self.FIELDS}


class Profile(BaseModel):
    display_name: str = "예제 사용자"
    goals: list[str] = Field(default_factory=list)
    preferences: dict[str, Any] = Field(default_factory=dict)
    self_addresses: list[str] = Field(default_factory=list)
    eligibility: dict[str, Any] = Field(default_factory=dict)
    commute_min: int = 0
    meal_min: int = 0
    history: list[str] = Field(default_factory=list)

    # 편의 접근자 — 값은 profile.yaml에서만 바꾼다.
    @property
    def max_cards(self) -> int:
        return int(self.preferences.get("max_cards", 3))

    @property
    def per_card_min(self) -> int:
        return int(self.preferences.get("per_card_min", 3))

    @property
    def decision_window_days(self) -> float:
        return float(self.preferences.get("decision_window_days", 4))

    @property
    def auto_pay_under_krw(self) -> int:
        return int(self.preferences.get("auto_pay_under_krw", 0))

    @property
    def decline_resurface(self) -> int:
        return int(self.preferences.get("decline_resurface", 1))

    @property
    def briefing_at(self) -> str:
        return str(self.preferences.get("briefing_at", "07:00"))

    @property
    def quiet_hours(self) -> tuple[str, str]:
        q = self.preferences.get("quiet_hours", ["22:00", "07:00"])
        return (str(q[0]), str(q[1]))


def new_evidence(url: str, quote: str) -> Evidence:
    return Evidence(url=url, quote=quote)
