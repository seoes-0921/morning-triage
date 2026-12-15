"""8개 소스 수집과 정규화.

수집 단계의 일은 두 가지뿐이다.
1) 여덟 소스를 같은 Event 형태로 만든다.
2) `effects`(금액·수신자·참석자·삭제 수)를 구조화한다. 본문을 모델이 읽어 "중요한가"를
   판단하게 두지 않는다. 되돌릴 수 있는지의 재료만 여기서 뽑는다.

실 연동이 없거나 실패한 소스는 추측으로 채우지 않고 `R_SOURCE_UNAVAILABLE`로 보류한다.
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

from .models import Effects, Event, Profile

SOURCES: tuple[str, ...] = (
    "claude_log",
    "gemini_note",
    "mail_work",
    "mail_personal",
    "calendar",
    "contest_feed",
    "finance_alert",
    "life_alert",
)

# 실 본문이 모델로 들어가기 전에 지나가는 마스킹 패턴(SPEC.md 7.3).
MASK_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b01[0-9]-?\d{3,4}-?\d{4}\b"), "[전화번호]"),
    (re.compile(r"\b\d{2,3}-\d{3,4}-\d{4}\b"), "[전화번호]"),
    (re.compile(r"[\w.+-]+@(?!example\.com)[\w-]+\.[\w.-]+"), "[이메일]"),
    (re.compile(r"\b\d{6}-?[1-4]\d{6}\b"), "[주민번호]"),
    (re.compile(r"\b(?:\d{4}[- ]?){3}\d{4}\b"), "[카드번호]"),
    (re.compile(r"\b\d{2,6}-\d{2,6}-\d{4,8}\b"), "[계좌번호]"),
    (re.compile(r"\b(?:10|172|192|198)\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"), "[내부IP]"),
)


class SourceUnavailable(RuntimeError):
    """소스가 응답하지 않았다. 없는 내용을 추측해 채우지 않는다."""


@dataclass
class Collection:
    events: list[Event] = field(default_factory=list)
    unavailable: dict[str, str] = field(default_factory=dict)  # source -> 사유
    notes: list[str] = field(default_factory=list)


def repo_root() -> Path:
    env = os.environ.get("DECISION_INBOX_HOME")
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


# --------------------------------------------------------------------------- #
# 실 소스 어댑터 — 자리만 있다. 자격증명이 없으면 SourceUnavailable로 보류한다.
# --------------------------------------------------------------------------- #
def _http_json(url: str, *, headers: dict[str, str] | None = None) -> Any:
    last: Exception | None = None
    for delay in (0, 1, 4):  # 1초·4초 간격 2회 재시도(SPEC.md 8.1)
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
        endpoint = os.environ.get(f"DECISION_INBOX_SOURCE_{source.upper()}")
        if not endpoint:
            raise SourceUnavailable("연동 자격증명·엔드포인트 없음")
        payload = _http_json(endpoint)
        if not isinstance(payload, list):
            raise SourceUnavailable("응답 형식이 Event 목록이 아님")
        return payload

    _fetch.__name__ = f"fetch_{source}"
    return _fetch


def collect_live(now: datetime) -> Collection:
    """여덟 소스를 순회한다. 실패한 소스는 보류로 남기고 나머지로 계속한다."""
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
def normalize_event(raw: dict[str, Any], now: datetime | None = None) -> Event:
    effects_raw = raw.get("effects") or {}
    effects = Effects(
        amount_krw=effects_raw.get("amount_krw") or 0,
        recipients=[str(r) for r in (effects_raw.get("recipients") or [])],
        attendees=int(effects_raw.get("attendees") or 0),
        deletes=int(effects_raw.get("deletes") or 0),
    )
    event = Event(
        event_id=str(raw["event_id"]),
        source=str(raw.get("source", "unknown")),
        type=str(raw.get("type", "unknown")),
        received_at=raw.get("received_at") or now or datetime.now().astimezone(),
        title=mask_text(str(raw.get("title", ""))),
        body=mask_text(str(raw.get("body", ""))),
        deadline=raw.get("deadline"),
        effects=effects,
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
    if scenario.get("replace_body"):  # 시나리오별 문구 치환(중복·기한 흉내)
        overrides: dict[str, dict[str, Any]] = scenario["replace_body"]
        patched: list[Event] = []
        for event in events:
            patch = overrides.get(event.event_id)
            patched.append(event.model_copy(update=patch) if patch else event)
        events = patched
    return events


def filter_known_self(events: Iterable[Event], profile: Profile) -> list[Event]:
    """`effects.recipients`에서 본인 주소를 뺀다. 본인에게 보내는 것은 외부 발송이 아니다."""
    self_set = {a.lower() for a in profile.self_addresses}
    out: list[Event] = []
    for event in events:
        recipients = [r for r in event.effects.recipients if r.lower() not in self_set]
        if recipients != event.effects.recipients:
            event = event.model_copy(
                update={"effects": event.effects.model_copy(update={"recipients": recipients})}
            )
        out.append(event)
    return out
