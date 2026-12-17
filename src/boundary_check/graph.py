"""LangGraph 상태 머신.

    collect → dedupe → gate ─┬─(확인 카드 후보 없음)→ audit
                             └─(후보 있음)→ judge → budget → approve(interrupt) → commit → audit

`approve` 노드 앞의 `interrupt()`가 확인 게이트다. 사용자의 결정은
`Command(resume={"card_02": "discard"})` 형태로 들어온다(approve=확인, hold=보류, discard=해당 없음).
상태는 `state/checkpoints.sqlite`에 남으므로 확인 대기 중 프로세스가 죽어도 같은 지점에서 다시 시작한다.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, StateGraph
from langgraph.types import Command, interrupt

from . import audit as audit_mod
from . import collect as collect_mod
from . import commit as commit_mod
from .budget import card_budget
from .cards import select
from .dedupe import check_key, dedupe, load_ledger, save_ledger
from .gate import evaluate_event
from .judge import judge as judge_cards
from .judge import trace_url as env_trace_url
from .models import Card, Event, Profile


class BoundaryState(TypedDict, total=False):
    # 실행 정황
    date: str
    run_id: str
    now: str
    scenario: str
    replay: bool
    root: str
    out_dir: str
    state_dir: str
    available_min: int
    budget_override: int | None
    trace_url: str | None
    # 데이터
    events: list[Event]
    dup: dict[str, str]
    labeled: list[dict[str, Any]]
    candidates: list[dict[str, Any]]
    cards: list[Card]
    deferred: list[dict[str, Any]]
    held: list[dict[str, Any]]
    budget: dict[str, Any]
    tools_called: dict[str, list[str]]
    # 확인·실행
    decisions: dict[str, str]
    executed: list[dict[str, Any]]
    approval: dict[str, str]
    action_status: dict[str, str]
    idempotency_keys: dict[str, str]
    # 결과
    paths: dict[str, str]
    unavailable: dict[str, str]


def _ctx(state: BoundaryState) -> tuple[Path, datetime, Profile]:
    root = Path(state["root"])
    now = datetime.fromisoformat(state["now"])
    return root, now, collect_mod.load_profile(root)


# --------------------------------------------------------------------------- #
# 1. collect — 결정론, LLM 없음
# --------------------------------------------------------------------------- #
def node_collect(state: BoundaryState) -> dict[str, Any]:
    root, now, _profile = _ctx(state)
    unavailable: dict[str, str] = {}
    if state.get("replay"):
        events = collect_mod.scenario_events(collect_mod.load_scenario(state["scenario"], root), root)
    else:
        collection = collect_mod.collect_live(now)
        events = collection.events
        unavailable = collection.unavailable
    return {"events": events, "unavailable": unavailable}


# --------------------------------------------------------------------------- #
# 2. dedupe — content_hash + 원장
# --------------------------------------------------------------------------- #
def node_dedupe(state: BoundaryState) -> dict[str, Any]:
    state_dir = Path(state["state_dir"])
    ledger = load_ledger(state_dir / "ledger.json")
    results = dedupe(state["events"], ledger)
    return {"dup": {r.event.event_id: r.state for r in results}}


# --------------------------------------------------------------------------- #
# 3. gate — 룰셋 매칭, 판정 순서 고정
# --------------------------------------------------------------------------- #
def node_gate(state: BoundaryState) -> dict[str, Any]:
    root, now, profile = _ctx(state)
    state_dir = Path(state["state_dir"])
    ledger = load_ledger(state_dir / "ledger.json")
    ledger_checks = ledger.get("checks") or {}
    ruleset = collect_mod.load_ruleset(root)
    seen_checks: set[str] = set()
    rows: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []

    for event in state["events"]:
        dup_state = (state.get("dup") or {}).get(event.event_id, "new")
        results = evaluate_event(
            event,
            now=now,
            profile=profile,
            ruleset=ruleset,
            dup_state=dup_state,
            ledger_checks=ledger_checks,
            seen_checks=seen_checks,
        )
        for result in results:
            rule = result.rule
            rows.append(
                {
                    "event": event,
                    "event_id": event.event_id,
                    "title": event.title,
                    "project_id": event.scope.project_id,
                    "rule_id": rule.rule_id if rule else None,
                    "rule_title": rule.title if rule else None,
                    "check_key": result.check_key,
                    "domain": rule.domain if rule else "",
                    "axis": rule.axis if rule else "",
                    "label": result.label,
                    "reason_code": result.reason_code,
                    "rules_fired": result.rules_fired,
                    "action": result.action,
                    "detail": result.detail,
                    "evidence": list(result.citations),
                    "reserved_at": result.reserved_at.isoformat() if result.reserved_at else None,
                    "carry": result.carry,
                    "card_id": None,
                }
            )
            if result.label == "CHECK_CARD" and rule is not None:
                candidates.append({"event": event, "rule": rule, "citations": list(result.citations)})
    return {"labeled": rows, "candidates": candidates}


def route_gate(state: BoundaryState) -> str:
    return "judge" if state.get("candidates") else "audit"


# --------------------------------------------------------------------------- #
# 4. judge — Deep Agents, 읽기 도구 4종만
# --------------------------------------------------------------------------- #
def node_judge(state: BoundaryState) -> dict[str, Any]:
    root, _, profile = _ctx(state)
    state_dir = Path(state["state_dir"])
    ledger = load_ledger(state_dir / "ledger.json")
    ruleset = collect_mod.load_ruleset(root)
    output = judge_cards(
        state["candidates"],
        profile,
        ledger,
        root=root,
        replay=bool(state.get("replay")),
        rules=ruleset,
    )
    rows = state["labeled"]
    kept = {card.check_key: card for card, _ in output.pairs}
    for row in rows:
        if row["label"] != "CHECK_CARD":
            continue
        card = kept.get(row.get("check_key") or "")
        if card is not None:
            row["evidence"] = [e.model_dump(mode="json") for e in card.evidence]
        else:
            # 근거 부족·스키마 위반은 카드 대신 보류로 내린다(추측해서 채우지 않는다).
            row["label"] = "AUTO_PASS"
            row["reason_code"] = "R_LOW_CONFIDENCE"
            row["rules_fired"] = [*row["rules_fired"], "judge_hold"]
            row["action"] = "근거 부족으로 추천 없이 보류, 다음 실행에서 원문을 다시 읽는다"
    return {
        "cards": [card for card, _ in output.pairs],
        "tools_called": output.tools_called,
    }


# --------------------------------------------------------------------------- #
# 5. budget — 확인 예산, 초과분은 이월(드롭 아님)
# --------------------------------------------------------------------------- #
def node_budget(state: BoundaryState) -> dict[str, Any]:
    _, now, profile = _ctx(state)
    available = int(state.get("available_min") or 0)
    info = card_budget(now, available, profile, override=state.get("budget_override"))
    events_by_id = {event.event_id: event for event in state["events"]}
    selection = select(
        [(card, events_by_id[card.event_id]) for card in state["cards"]],
        info["cards_max"],
        now,
        profile,
    )
    deferred_keys = {d["check_key"] for d in selection.deferred}
    rows = state["labeled"]
    for row in rows:
        if row.get("check_key") in deferred_keys:
            row["reason_code"] = "R_BUDGET"
            row["rules_fired"] = [*(row["rules_fired"] or []), "budget_capped"]
            row["action"] = "오늘은 묻지 않고 다음 브리핑으로 이월"
            row["card_id"] = next(
                d["card_id"] for d in selection.deferred if d["check_key"] == row["check_key"]
            )
    return {
        "cards": selection.cards,
        "deferred": selection.deferred,
        "budget": info,
        "labeled": rows,
    }


# --------------------------------------------------------------------------- #
# 6. approve — interrupt(). 여기서만 사람이 개입한다.
# --------------------------------------------------------------------------- #
def node_approve(state: BoundaryState) -> dict[str, Any]:
    if not state.get("cards"):
        return {"decisions": {}}
    answer = interrupt(
        {
            "date": state["date"],
            "budget": state.get("budget"),
            "cards": [card.model_dump(mode="json") for card in state["cards"]],
            "deferred": state.get("deferred") or [],
        }
    )
    decisions = answer if isinstance(answer, dict) else {}
    return {"decisions": {str(k): str(v) for k, v in decisions.items()}}


def route_approval(state: BoundaryState) -> str:
    return "commit" if state.get("decisions") else "audit"


# --------------------------------------------------------------------------- #
# 7. commit — 확인된 카드만 실행, 멱등키
# --------------------------------------------------------------------------- #
def node_commit(state: BoundaryState) -> dict[str, Any]:
    _, now, profile = _ctx(state)
    cards = state.get("cards") or []
    result = commit_mod.execute_decisions(
        state.get("decisions") or {},
        cards,
        date=state["date"],
        out_dir=Path(state["out_dir"]),
        state_dir=Path(state["state_dir"]),
        profile=profile,
        now=now,
        events_by_id={event.event_id: event for event in state["events"]},
    )
    return {
        "executed": result.executed + result.held + result.rejected + result.skipped,
        "approval": commit_mod.approval_map(result, cards),
        "action_status": commit_mod.action_status_map(result),
        "held": result.held,
        "idempotency_keys": {
            card.card_id: commit_mod.idempotency_key(state["date"], card) for card in cards
        },
    }


# --------------------------------------------------------------------------- #
# 8. audit — 16필드 1줄 + 결과물
# --------------------------------------------------------------------------- #
def node_audit(state: BoundaryState) -> dict[str, Any]:
    root, now, profile = _ctx(state)
    state_dir = Path(state["state_dir"])
    out_dir = Path(state["out_dir"])
    ledger = load_ledger(state_dir / "ledger.json")
    cards = state.get("cards") or []
    approval = state.get("approval") or {card.card_id: "pending" for card in cards}
    action_status = state.get("action_status") or {card.card_id: "proposed" for card in cards}
    rows = list(state.get("labeled") or [])
    paths = audit_mod.write_outputs(
        root=root,
        out_dir=out_dir,
        state_dir=state_dir,
        date=state["date"],
        scenario=state.get("scenario", "live"),
        run_id=state["run_id"],
        now=now,
        profile=profile,
        labeled=rows,
        cards=cards,
        deferred=state.get("deferred") or [],
        held=state.get("held") or [],
        budget=state.get("budget") or {"available_min": state.get("available_min"), "cards_max": 0},
        tools_called=state.get("tools_called") or {},
        approval=approval,
        action_status=action_status,
        idempotency_keys=state.get("idempotency_keys") or {},
        trace_url=state.get("trace_url"),
        ledger=ledger,
    )
    return {"paths": paths}


def build_graph() -> StateGraph:
    graph = StateGraph(BoundaryState)
    graph.add_node("collect", node_collect)
    graph.add_node("dedupe", node_dedupe)
    graph.add_node("gate", node_gate)
    graph.add_node("judge", node_judge)
    graph.add_node("budget", node_budget)
    graph.add_node("approve", node_approve)
    graph.add_node("commit", node_commit)
    graph.add_node("audit", node_audit)

    graph.set_entry_point("collect")
    graph.add_edge("collect", "dedupe")
    graph.add_edge("dedupe", "gate")
    graph.add_conditional_edges("gate", route_gate, {"judge": "judge", "audit": "audit"})
    graph.add_edge("judge", "budget")
    graph.add_edge("budget", "approve")
    graph.add_conditional_edges("approve", route_approval, {"commit": "commit", "audit": "audit"})
    graph.add_edge("commit", "audit")
    graph.add_edge("audit", END)
    return graph


# --------------------------------------------------------------------------- #
# 실행기 — CLI와 테스트가 같은 경로를 쓴다
# --------------------------------------------------------------------------- #
@dataclass
class RunResult:
    state: dict[str, Any] = field(default_factory=dict)
    paths: dict[str, str] = field(default_factory=dict)
    interrupted: bool = False
    labels: dict[str, str] = field(default_factory=dict)
    cards: list[Card] = field(default_factory=list)
    deferred: list[dict[str, Any]] = field(default_factory=list)
    executed: list[dict[str, Any]] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)

    @property
    def card_count(self) -> int:
        return len(self.cards)


def _serializer() -> JsonPlusSerializer:
    return JsonPlusSerializer(
        allowed_msgpack_modules=[
            ("boundary_check.models", "Event"),
            ("boundary_check.models", "Card"),
            ("boundary_check.models", "Rule"),
            ("boundary_check.models", "RuleWhen"),
            ("boundary_check.models", "ProjectScope"),
        ]
    )


def reset_state(state_dir: Path) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    targets = [
        "idempotency.json",
        "last_run.json",
        "checkpoints.sqlite",
        "checkpoints.sqlite-wal",
        "ledger.json",
        "threads.json",
    ]
    for name in targets:
        path = state_dir / name
        if path.exists():
            path.unlink()


def _next_thread_id(state_dir: Path, date: str) -> str:
    """같은 상태 디렉터리에서 같은 날 여러 번 돌릴 때마다 새 체크포인트 스레드를 쓴다.

    같은 thread_id를 재사용하면 이전 실행의 interrupt 응답(결정)이 새 카드에 잘못 이어진다.
    첫 실행은 `run-{date}`, 이후는 `run-{date}-r2`, `-r3` ...
    """
    counter_path = state_dir / "threads.json"
    n = 1
    if counter_path.exists():
        try:
            n = int(json.loads(counter_path.read_text(encoding="utf-8")).get("next", 1))
        except (json.JSONDecodeError, OSError, ValueError):
            n = 1
    thread_id = f"run-{date}" if n == 1 else f"run-{date}-r{n}"
    counter_path.write_text(json.dumps({"next": n + 1}), encoding="utf-8")
    return thread_id


def build_app(state_dir: Path):
    state_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(state_dir / "checkpoints.sqlite", check_same_thread=False)
    saver = SqliteSaver(conn, serde=_serializer())
    return build_graph().compile(checkpointer=saver)


def _write_pending_outputs(state: dict[str, Any]) -> dict[str, str]:
    """결정 전 화면도 남긴다 — 카드는 이미 사용자 앞에 있으므로 감사 로그도 있어야 한다."""
    root = Path(state["root"])
    now = datetime.fromisoformat(state["now"])
    profile = collect_mod.load_profile(root)
    cards = state.get("cards") or []
    rows = state.get("labeled") or []
    [
        {
            "event_id": row["event_id"],
            "check_key": row.get("check_key"),
            "rule_id": row.get("rule_id"),
            "question": row.get("rule_title") or row.get("title"),
            "next_ask_at": row.get("reserved_at"),
        }
        for row in rows
        if row.get("reason_code") == "R_NOT_YET" and row.get("reserved_at")
    ]
    return audit_mod.write_outputs(
        root=root,
        out_dir=Path(state["out_dir"]),
        state_dir=Path(state["state_dir"]),
        date=state["date"],
        scenario=state.get("scenario", "live"),
        run_id=state["run_id"],
        now=now,
        profile=profile,
        labeled=rows,
        cards=cards,
        deferred=state.get("deferred") or [],
        held=[],
        budget=state.get("budget") or {"available_min": state.get("available_min"), "cards_max": 0},
        tools_called=state.get("tools_called") or {},
        approval={card.card_id: "pending" for card in cards},
        action_status={card.card_id: "proposed" for card in cards},
        idempotency_keys={},
        trace_url=state.get("trace_url"),
        ledger=load_ledger(Path(state["state_dir"]) / "ledger.json"),
    )


def initial_state(
    *,
    root: Path,
    date: str,
    run_at: str,
    scenario: str,
    replay: bool,
    out_dir: Path,
    state_dir: Path,
    available_min: int,
    budget_override: int | None,
    trace_url: str | None,
) -> dict[str, Any]:
    now = datetime.fromisoformat(run_at)
    run_id = f"{now:%Y%m%dT%H%M}"
    return {
        "date": date,
        "run_id": run_id,
        "now": now.isoformat(),
        "scenario": scenario,
        "replay": replay,
        "root": str(root),
        "out_dir": str(out_dir),
        "state_dir": str(state_dir),
        "available_min": available_min,
        "budget_override": budget_override,
        "trace_url": trace_url,
        "events": [],
        "dup": {},
        "labeled": [],
        "candidates": [],
        "cards": [],
        "deferred": [],
        "held": [],
        "budget": {},
        "tools_called": {},
        "decisions": {},
        "executed": [],
        "approval": {},
        "action_status": {},
        "idempotency_keys": {},
        "paths": {},
        "unavailable": {},
    }


def _seed_checks(state_dir: Path, definition: dict[str, Any]) -> None:
    """시나리오가 지정한 체크 원장 상태를 심는다(예: 이미 확인·해당 없음 처리된 항목)."""
    seed = definition.get("seed_checks") or []
    if not seed:
        return
    ledger = load_ledger(state_dir / "ledger.json")
    for item in seed:
        key = check_key(str(item.get("project_id", "")), str(item.get("rule_id", "")))
        ledger["checks"][key] = {
            "project_id": str(item.get("project_id", "")),
            "rule_id": str(item.get("rule_id", "")),
            "event_id": "",
            "status": str(item.get("status", "confirmed")),
            "card_id": None,
            "first_seen": None,
            "last_seen": None,
        }
    save_ledger(state_dir / "ledger.json", ledger)


def run_scenario(
    scenario: str,
    *,
    root: Path | None = None,
    decisions: dict[str, str] | None = None,
    budget_override: int | None = None,
    out_dir: Path | None = None,
    state_dir: Path | None = None,
    fresh: bool = True,
    replay: bool = True,
) -> RunResult:
    root = (root or collect_mod.repo_root()).resolve()
    definition = collect_mod.load_scenario(scenario, root) if replay else {}
    date = definition.get("date") or datetime.now().astimezone().date().isoformat()
    run_at = definition.get("run_at") or f"{date}T07:00:00+09:00"
    available_min = int(definition.get("available_min", 45))
    override = budget_override if budget_override is not None else definition.get("budget")
    effective_decisions = decisions if decisions is not None else definition.get("decisions")
    state_dir = state_dir or (root / "state" / scenario)
    out_dir = out_dir or (root / definition.get("out_dir", f"out/{date}"))
    if fresh:
        reset_state(state_dir)
        stale_actions = out_dir / "actions.jsonl"
        if stale_actions.exists():
            stale_actions.unlink()  # 이 실행의 부작용 기록만 새로 쓴다
        _seed_checks(state_dir, definition)

    app = build_app(state_dir)
    thread_id = _next_thread_id(state_dir, date)
    config = {"configurable": {"thread_id": thread_id}}
    payload = initial_state(
        root=root,
        date=date,
        run_at=run_at,
        scenario=scenario,
        replay=replay,
        out_dir=out_dir,
        state_dir=state_dir,
        available_min=available_min,
        budget_override=override,
        trace_url=definition.get("trace_url") or env_trace_url(),
    )
    result = app.invoke(payload, config)
    interrupted = "__interrupt__" in result
    state = dict(app.get_state(config).values)

    pending_paths: dict[str, str] = {}
    if interrupted:
        pending_paths = _write_pending_outputs(state)
        if effective_decisions:
            result = app.invoke(Command(resume=effective_decisions), config)
            state = dict(app.get_state(config).values)

    _remember_last_run(state_dir, scenario, date, state, out_dir, thread_id)
    return RunResult(
        state=state,
        paths={**pending_paths, **(state.get("paths") or {})},
        interrupted=interrupted and not effective_decisions,
        labels={row.get("check_key") or row["event_id"]: row["label"] for row in state.get("labeled") or []},
        cards=list(state.get("cards") or []),
        deferred=list(state.get("deferred") or []),
        executed=list(state.get("executed") or []),
        rows=list(state.get("labeled") or []),
    )


def _remember_last_run(
    state_dir: Path,
    scenario: str,
    date: str,
    state: dict[str, Any],
    out_dir: Path,
    thread_id: str | None = None,
) -> None:
    data = {
        "scenario": scenario,
        "date": date,
        "thread_id": thread_id or f"run-{date}",
        "root": state.get("root"),
        "state_dir": str(state_dir),
        "out_dir": str(out_dir),
        "run_at": state.get("now"),
        "cards": [
            {
                "card_id": card.card_id,
                "event_id": card.event_id,
                "rule_id": card.rule_id,
                "question": card.question,
                "approval": (state.get("approval") or {}).get(card.card_id, "pending"),
            }
            for card in (state.get("cards") or [])
        ],
    }
    (state_dir / "last_run.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    # `make decide`가 이어갈 실행을 찾는 표지 — 가장 최근 실행만 가리킨다.
    pointer = state_dir.parent / "last_run_pointer.json"
    if state_dir.parent.name == "state":
        pointer.write_text(
            json.dumps({"state_dir": str(state_dir), "scenario": scenario}, ensure_ascii=False),
            encoding="utf-8",
        )


def decide(
    card_id: str, choice: str, *, root: Path | None = None, state_dir: Path | None = None
) -> RunResult:
    """확인 대기 중인 실행을 같은 체크포인트에서 이어간다(`make decide`)."""
    root = (root or collect_mod.repo_root()).resolve()
    if state_dir is None:
        latest = root / "state" / "last_run_pointer.json"
        if latest.exists():
            pointer = json.loads(latest.read_text(encoding="utf-8"))
            state_dir = Path(pointer["state_dir"])
        else:
            candidates = sorted((root / "state").glob("*/last_run.json"))
            if not candidates:
                raise FileNotFoundError("이어갈 실행이 없다. 먼저 make replay를 실행한다.")
            state_dir = candidates[-1].parent
    app = build_app(state_dir)
    last = json.loads((state_dir / "last_run.json").read_text(encoding="utf-8"))
    config = {"configurable": {"thread_id": last["thread_id"]}}
    snapshot = app.get_state(config)
    if not snapshot.interrupts:
        raise RuntimeError(
            f"확인 대기 중인 카드가 없다(마지막 카드: "
            f"{[c['card_id'] + '=' + c['approval'] for c in last['cards']]})."
        )
    app.invoke(Command(resume={card_id: choice}), config)
    state = dict(app.get_state(config).values)
    _remember_last_run(state_dir, last["scenario"], last["date"], state, Path(last["out_dir"]), last["thread_id"])
    return RunResult(
        state=state,
        paths=state.get("paths") or {},
        interrupted=False,
        labels={row.get("check_key") or row["event_id"]: row["label"] for row in state.get("labeled") or []},
        cards=list(state.get("cards") or []),
        deferred=list(state.get("deferred") or []),
        executed=list(state.get("executed") or []),
        rows=list(state.get("labeled") or []),
    )
