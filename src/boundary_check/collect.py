"""업무 진행 이벤트 수집과 정규화.

수집 단계의 일은 세 가지다.
1) 여러 업무 소스를 같은 Event 형태로 만든다.
2) `scope`(사업 식별자·유형·단계·금액·플래그)를 구조화한다. 본문을 모델이 읽어
   "중요한가"를 판단하게 두지 않는다. 어떤 체크 항목이 걸리는지의 재료만 여기서 뽑는다.
3) 금액이 구조화되지 않았으면 본문의 금액 표기에서 보수적으로 읽어낸다(금액이 본문에만
   있어도 입찰 기준을 놓치지 않게).

실 연동이 없거나 실패한 소스는 추측으로 채우지 않고 사유를 남긴다.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

from .models import Event, Profile, ProjectScope, Rule, RuleWhen

SOURCES: tuple[str, ...] = (
    "work_log",
    "mail_work",
    "calendar",
    "erp",
    "doc_flow",
    "reminder",
)

# 실 본문이 모델로 들어가기 전에 지나가는 마스킹 패턴.
MASK_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b01[0-9]-?\d{3,4}-?\d{4}\b"), "[전화번호]"),
    (re.compile(r"\b\d{2,3}-\d{3,4}-\d{4}\b"), "[전화번호]"),
    (re.compile(r"[\w.+-]+@(?!example\.com)[\w-]+\.[\w.-]+"), "[이메일]"),
    (re.compile(r"\b\d{6}-?[1-4]\d{6}\b"), "[주민번호]"),
    (re.compile(r"\b(?:\d{4}[- ]?){3}\d{4}\b"), "[카드번호]"),
    (re.compile(r"\b\d{2,6}-\d{2,6}-\d{4,8}\b"), "[계좌번호]"),
    (re.compile(r"\b(?:10|172|192|198)\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"), "[내부IP]"),
)

# 금액 표기 — "2억 3천만 원", "1억 5천만 원", "4,200만 원", "150,000,000원", "8천만 원"
_EOK_RE = re.compile(r"(\d+(?:\.\d+)?)\s*억(?:\s*(\d+(?:\.\d+)?)\s*(천만|만|천)?\s*원?)?")
_CHEONMAN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*천만\s*원?")
_MAN_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*만\s*원")
_WON_RE = re.compile(r"(\d[\d,]{2,})\s*원")

_UNIT = {"천만": 10_000_000, "만": 10_000, "천": 1_000}


def parse_amount_krw(text: str) -> int:
    """본문 금액 표기에서 원 단위 금액을 읽는다. 못 읽으면 0."""
    best = 0
    for m in _EOK_RE.finditer(text):
        eok = float(m.group(1)) * 100_000_000
        rest = 0.0
        if m.group(2):
            unit = m.group(3) or "만"
            rest = float(m.group(2)) * _UNIT.get(unit, 10_000)
        best = max(best, round(eok + rest))
    for m in _CHEONMAN_RE.finditer(text):
        best = max(best, round(float(m.group(1)) * 10_000_000))
    for m in _MAN_RE.finditer(text):
        num = float(m.group(1).replace(",", ""))
        best = max(best, round(num * 10_000))
    for m in _WON_RE.finditer(text):
        num = m.group(1).replace(",", "")
        if num.isdigit():
            best = max(best, int(num))
    return best


class SourceUnavailable(RuntimeError):
    """소스가 응답하지 않았다. 없는 내용을 추측해 채우지 않는다."""


@dataclass
class Collection:
    events: list[Event] = field(default_factory=list)
    unavailable: dict[str, str] = field(default_factory=dict)  # source -> 사유
    notes: list[str] = field(default_factory=list)


def repo_root() -> Path:
    env = os.environ.get("BOUNDARY_CHECK_HOME")
    if env:
        return Path(env).resolve()
    return Path(__file__).resolve().parents[2]


def mask_text(text: str) -> str:
    out = text
    for pattern, repl in MASK_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def load_profile(root: Path | None = None) -> Profile:
    root = root or repo_root()
    with open(root / "profile.yaml", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    return Profile.model_validate(raw)


def load_ruleset(root: Path | None = None) -> list[Rule]:
    """업무 바운더리 룰셋. 판정의 근거는 이 파일 하나다."""
    root = root or repo_root()
    path = root / "data" / "boundary_rules.json"
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    rules: list[Rule] = []
    for item in raw.get("rules", []):
        rules.append(
            Rule(
                rule_id=str(item["rule_id"]),
                domain=str(item.get("domain", "")),
                title=str(item.get("title", "")),
                when=RuleWhen.model_validate(item.get("when") or {}),
                source_url=str(item.get("source_url", "")),
                priority=int(item.get("priority", 50)),
                axis=str(item.get("axis", "")),
            )
        )
    return rules


# --------------------------------------------------------------------------- #
# 실 소스 어댑터 — 자리만 있다. 자격증명이 없으면 SourceUnavailable로 남긴다.
# --------------------------------------------------------------------------- #
def _http_json(url: str, *, headers: dict[str, str] | None = None) -> Any:
    last: Exception | None = None
    for delay in (0, 1, 4):  # 1초·4초 간격 2회 재시도
        if delay:
            import time

            time.sleep(delay)
        try:
            resp = httpx.get(url, headers=headers, timeout=5.0)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # 소스별 실패를 그 소스만의 사유로 남긴다
            last = exc
    raise SourceUnavailable(str(last))


def _adapter(source: str) -> Callable[[], list[dict[str, Any]]]:
    def _fetch() -> list[dict[str, Any]]:
        endpoint = os.environ.get(f"BOUNDARY_CHECK_SOURCE_{source.upper()}")
        if not endpoint:
            raise SourceUnavailable("연동 자격증명·엔드포인트 없음")
        payload = _http_json(endpoint)
        if not isinstance(payload, list):
            raise SourceUnavailable("응답 형식이 Event 목록이 아님")
        return payload

    _fetch.__name__ = f"fetch_{source}"
    return _fetch


def collect_live(now: datetime) -> Collection:
    """소스를 순회한다. 실패한 소스는 unavailable에 남기고 나머지로 계속한다."""
    result = Collection()
    for source in SOURCES:
        try:
            raw_events = _adapter(source)()
        except SourceUnavailable as exc:
            result.unavailable[source] = str(exc)
            continue
        for raw in raw_events:
            result.events.append(normalize_event({"source": source, **raw}, now))
    return result


# --------------------------------------------------------------------------- #
# 정규화
# --------------------------------------------------------------------------- #
def _scope_from(raw: dict[str, Any]) -> ProjectScope:
    scope_raw = raw.get("scope")
    if isinstance(scope_raw, dict):
        return ProjectScope(
            project_id=str(scope_raw.get("project_id", "")),
            project_name=str(scope_raw.get("project_name", "")),
            kind=str(scope_raw.get("kind", "")),
            stage=str(scope_raw.get("stage", "")),
            amount_krw=int(scope_raw.get("amount_krw") or 0),
            flags=[str(f) for f in (scope_raw.get("flags") or [])],
        )
    return ProjectScope()


def normalize_event(raw: dict[str, Any], now: datetime | None = None) -> Event:
    scope = _scope_from(raw)
    title = mask_text(str(raw.get("title", "")))
    body = mask_text(str(raw.get("body", "")))
    if scope.amount_krw <= 0:
        parsed = parse_amount_krw(f"{title} {body}")
        if parsed > 0:
            scope = scope.model_copy(update={"amount_krw": parsed})
    event = Event(
        event_id=str(raw["event_id"]),
        source=str(raw.get("source", "unknown")),
        type=str(raw.get("type", "unknown")),
        received_at=raw.get("received_at") or now or datetime.now().astimezone(),
        title=title,
        body=body,
        deadline=raw.get("deadline"),
        scope=scope,
        source_url=str(raw.get("source_url", "")),
        content_hash=str(raw.get("content_hash", "")),
    )
    if not event.content_hash:
        from .dedupe import content_hash

        event.content_hash = content_hash(event)
    return event


def load_events_file(path: Path, now: datetime | None = None) -> list[Event]:
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    items = raw["events"] if isinstance(raw, dict) else raw
    return [normalize_event(item, now) for item in items]


def load_scenario(name: str, root: Path | None = None) -> dict[str, Any]:
    root = root or repo_root()
    path = root / "fixtures" / "scenarios" / f"{name}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"시나리오 파일이 없다: {path}")
    with open(path, encoding="utf-8") as fh:
        scenario = yaml.safe_load(fh)
    scenario.setdefault("id", name)
    return scenario


def scenario_events(scenario: dict[str, Any], root: Path | None = None) -> list[Event]:
    """시나리오 정의에서 Event 목록을 만든다(재현 모드의 입력)."""
    root = root or repo_root()
    run_at = datetime.fromisoformat(str(scenario["run_at"]))
    events: list[Event] = []
    if scenario.get("events_from"):
        events = load_events_file(root / scenario["events_from"], run_at)
    if scenario.get("events"):
        events.extend(normalize_event(item, run_at) for item in scenario["events"])
    select = scenario.get("events_select")
    if select:
        wanted = list(select)
        events = [e for e in events if e.event_id in wanted]
    if scenario.get("replace_body"):  # 시나리오별 문구 치환(중복 흉내)
        overrides: dict[str, dict[str, Any]] = scenario["replace_body"]
        patched: list[Event] = []
        for event in events:
            patch = overrides.get(event.event_id)
            patched.append(event.model_copy(update=patch) if patch else event)
        events = patched
    return events


def iter_flag(event: Event) -> Iterable[str]:
    return iter(event.scope.flags)
