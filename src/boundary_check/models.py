"""업무 바운더리 체크리스트 데이터 모델.

이 모듈은 값만 담는다. 어떤 체크 항목이 지금 단계에 걸리는지는 gate.py가 룰셋과
규칙으로만 정하고, 카드 문안만 judge.py가 쓴다. 모델(LLM)은 판정을 바꿀 수 없다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

Label = Literal["SKIP", "AUTO_PASS", "CHECK_CARD"]

REASON_CODES: tuple[str, ...] = (
    "R_DUP",
    "R_DUP_CHECK",
    "R_STAGE_DONE",
    "R_AD",
    "R_NOTICE",
    "R_NO_ACTION",
    "R_OUT_OF_SCOPE",
    "R_ALREADY_CONFIRMED",
    "R_ALREADY_NA",
    "R_NOT_YET",
    "R_BUDGET",
    "R_LOW_CONFIDENCE",
    "R_SOURCE_UNAVAILABLE",
)

ReasonCode = Literal[
    "R_DUP",
    "R_DUP_CHECK",
    "R_STAGE_DONE",
    "R_AD",
    "R_NOTICE",
    "R_NO_ACTION",
    "R_OUT_OF_SCOPE",
    "R_ALREADY_CONFIRMED",
    "R_ALREADY_NA",
    "R_NOT_YET",
    "R_BUDGET",
    "R_LOW_CONFIDENCE",
    "R_SOURCE_UNAVAILABLE",
]

ChoiceId = Literal["approve", "hold", "discard", "alt"]

MAX_QUESTION_CHARS = 40
MAX_QUOTE_CHARS = 200


class ProjectScope(BaseModel):
    """판정 재료 — 사업 식별자, 업무 유형, 단계, 금액, 플래그. 본문 해석이 아니라 수집 단계에서 구조화한다."""

    project_id: str = ""
    project_name: str = ""
    kind: str = ""  # construction | goods | service | outsourcing | software
    stage: str = ""  # planning | procurement | contract | execution | acceptance | payment
    amount_krw: int = 0
    flags: list[str] = Field(default_factory=list)  # ceiling, personal_data, internal_network ...

    def audit(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "kind": self.kind,
            "stage": self.stage,
            "amount_krw": self.amount_krw,
            "flags": list(self.flags),
        }


class Event(BaseModel):
    event_id: str
    source: str
    type: str
    received_at: datetime
    title: str
    body: str = ""
    deadline: datetime | None = None
    scope: ProjectScope = Field(default_factory=ProjectScope)
    source_url: str = ""
    content_hash: str = ""

    @property
    def text(self) -> str:
        return f"{self.title} {self.body}"


class RuleWhen(BaseModel):
    kinds: list[str] = Field(default_factory=list)
    stages: list[str] = Field(default_factory=list)
    event_types: list[str] = Field(default_factory=list)
    flags_any: list[str] = Field(default_factory=list)
    flags_all: list[str] = Field(default_factory=list)
    min_amount_krw: int | None = None
    amount_gte_pref: str | None = None  # profile.preferences 값 이름(예: bid_review_threshold_krw)


class Rule(BaseModel):
    rule_id: str
    domain: str
    title: str
    when: RuleWhen
    source_url: str
    priority: int = 50
    # 3대 사고 지점 축: ""(일반) | "계약유형" | "변경계약" | "선행확인"
    axis: str = ""


class Evidence(BaseModel):
    """카드·감사 로그의 근거 1건.

    발췌 문서 인용은 `url`+`quote`만, RAG 조항 인용은 `chunk_id`(근거 ID)·`article`(조항 번호)·
    `dept`(소관 부서)까지 남긴다. 그래서 "어느 규정 제○조, 어느 부서 소관"인지가 카드와 감사 로그에서
    같은 값으로 추적된다.
    """

    url: str
    quote: str
    chunk_id: str = ""  # 예: REG-CONTRACT#제11조
    doc: str = ""  # 문서 이름
    article: str = ""  # 조항 번호 (예: 제11조)
    dept: str = ""  # 소관 부서
    source: str = ""  # regulations | org | ""(발췌)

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
    rule_id: str = ""
    check_key: str = ""
    domain: str = ""
    axis: str = ""
    priority: int = 50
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
    default_proceeds: bool = False  # 아무것도 안 하면 되돌리기 어려운 일이 그대로 일어나는가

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
    """판정 단위(체크 항목) 1개 = 1줄, 16필드. SKIP도 반드시 남긴다."""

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
    history: list[str] = Field(default_factory=list)

    # 편의 접근자 — 값은 profile.yaml에서만 바꾼다.
    @property
    def max_cards(self) -> int:
        return int(self.preferences.get("max_cards", 3))

    @property
    def per_card_min(self) -> int:
        return int(self.preferences.get("per_card_min", 3))

    @property
    def stage_notice_days(self) -> float:
        return float(self.preferences.get("stage_notice_days", 7))

    @property
    def bid_review_threshold_krw(self) -> int:
        return int(self.preferences.get("bid_review_threshold_krw", 0))

    @property
    def rag_top_k(self) -> int:
        """카드 하나에 붙일 규정 조항 인용 수(조직도는 소관 부서별로 최대 +1)."""
        return int(self.preferences.get("rag_top_k", 2))

    @property
    def rag_min_score(self) -> float:
        """RAG 인용으로 인정할 최소 BM25 점수. 낮추면 인용이 늘고 근거가 약해진다."""
        return float(self.preferences.get("rag_min_score", 32))

    @property
    def always_na_rules(self) -> list[str]:
        value = self.preferences.get("always_na_rules") or []
        return [str(v) for v in value]

    @property
    def briefing_at(self) -> str:
        return str(self.preferences.get("briefing_at", "07:00"))

    @property
    def quiet_hours(self) -> tuple[str, str]:
        q = self.preferences.get("quiet_hours", ["22:00", "07:00"])
        return (str(q[0]), str(q[1]))


def new_evidence(url: str, quote: str) -> Evidence:
    return Evidence(url=url, quote=quote)
