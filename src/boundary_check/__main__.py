"""CLI — run / replay / cards / decide.

    python -m boundary_check run --at 07:00
    python -m boundary_check replay SC=s1_normal BUDGET=3
    python -m boundary_check cards --date 2026-12-17
    python -m boundary_check decide CARD=card_02 CHOICE=discard

인자 표기는 `SC=s1_normal`, `BUDGET=2`처럼 key=value를 그대로 받는다(Makefile이 이 형태로 부른다).
`decide`의 CHOICE는 approve(확인) | hold(보류) | discard(해당 없음).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from . import collect as collect_mod
from . import graph as graph_mod
from . import rag as rag_mod


def _split_kv(items: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        if "=" in item:
            key, value = item.split("=", 1)
            out[key.strip().upper()] = value.strip()
        else:
            out.setdefault("SC", item.strip())
    return out


def _decisions_from(kv: dict[str, str]) -> dict[str, str]:
    if not kv.get("DECISIONS"):
        return {}
    decisions: dict[str, str] = {}
    for pair in kv["DECISIONS"].split(","):
        if ":" in pair:
            card, choice = pair.split(":", 1)
            decisions[card.strip()] = choice.strip()
    return decisions


def cmd_replay(kv: dict[str, str]) -> int:
    scenario = kv.get("SC", "s1_normal")
    budget = int(kv["BUDGET"]) if kv.get("BUDGET") else None
    root = collect_mod.repo_root()
    definition = collect_mod.load_scenario(scenario, root)
    result = graph_mod.run_scenario(
        scenario,
        root=root,
        decisions=_decisions_from(kv) or None,
        budget_override=budget,
    )
    _print_summary(scenario, definition, result)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    root = collect_mod.repo_root()
    at = args.at or "07:00"
    today = datetime.now().astimezone().date().isoformat()
    run_at = f"{today}T{at}:00+09:00"
    replay = args.replay or not os.environ.get("ANTHROPIC_API_KEY")
    if args.data:
        replay = True
    scenario = args.scenario or os.environ.get("BOUNDARY_CHECK_SCENARIO", "s1_normal")
    if args.data:
        scenario = "live_with_data"
        _write_adhoc_scenario(root, scenario, today, run_at, args.data)

    result = graph_mod.run_scenario(
        scenario,
        root=root,
        decisions=None,
        budget_override=None,
        replay=replay,
        out_dir=root / "out" / today,
    )
    definition = collect_mod.load_scenario(scenario, root) if replay else {}
    _print_summary(scenario, definition, result)
    if replay:
        print("  · 재현 모드(픽스처): 실 모델 호출 없음")
    else:
        print("  · 실 실행: 모델 호출(ANTHROPIC_API_KEY) 사용, 판정은 규칙 그대로")
    return 0


def _write_adhoc_scenario(root: Path, name: str, date: str, run_at: str, data: str) -> None:
    import yaml

    path = root / "fixtures" / "scenarios" / f"{name}.yaml"
    body = {
        "id": name,
        "title": "실행 시 지정한 데이터 파일",
        "date": date,
        "run_at": run_at,
        "events_from": data,
        "available_min": 45,
        "out_dir": f"out/{date}",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(body, allow_unicode=True), encoding="utf-8")


def cmd_cards(args: argparse.Namespace) -> int:
    root = collect_mod.repo_root()
    target = Path(args.dir) if args.dir else root / "out" / args.date
    data_path = target / "cards.json"
    if not data_path.exists():
        silent = target / "silent.log"
        if silent.exists():
            print(silent.read_text(encoding="utf-8").strip())
        else:
            print(f"카드가 없다: {data_path} (오늘은 조용한 날이다)")
        return 0
    data = json.loads(data_path.read_text(encoding="utf-8"))
    cards = data["cards"]
    print(f"바운더리 체크리스트 {data['date']} {data['run_time']} · 카드 {len(cards)}장 · 자동 처리 {data['auto_count']}줄")
    for card in cards:
        choices = " ".join(
            f"[{ {'approve': '확인', 'hold': '보류', 'discard': '해당 없음', 'alt': '대안'}.get(c['id'], c['id']) }]"
            f" {c.get('effect') or c['label']}"
            for c in card["choices"]
        )
        deadline = (card.get("deadline") or "")[5:16].replace("T", " ")
        print(f"{card['rank']}. ({card.get('domain', '')} · {deadline}) {card['question']}")
        print(f"   {choices}")
        print(f"   기본값: {card['default_outcome']} / 되돌리기: {card['undo_cost']}")
    if data.get("deferred"):
        print(f"이월 {len(data['deferred'])}장: " + ", ".join(d["question"] for d in data["deferred"]))
    else:
        print("이월 없음")
    if data.get("reserved"):
        print(f"예약 {len(data['reserved'])}개: " + ", ".join(r["rule_id"] for r in data["reserved"]))
    return 0


def cmd_decide(kv: dict[str, str]) -> int:
    card_id = kv.get("CARD", "")
    choice = kv.get("CHOICE", "")
    if not card_id or choice not in {"approve", "hold", "discard"}:
        print("사용법: decide CARD=card_02 CHOICE=discard (choice: approve|hold|discard)")
        return 2
    result = graph_mod.decide(card_id, choice)
    executed = [record for record in result.executed if record.get("status") == "executed"]
    print(f"{card_id} = {choice} · 실행 {len(executed)}건 · 확인 없이 나간 부작용 0건 유지")
    for record in result.executed:
        print(f"  - {record['card_id']} {record['status']}: {record.get('effect') or record.get('reason_code', '')}")
    return 0


def _print_summary(scenario: str, definition: dict[str, Any], result: graph_mod.RunResult) -> None:
    counts: dict[str, int] = {}
    for row in result.rows:
        counts[row["label"]] = counts.get(row["label"], 0) + 1
    title = definition.get("title", scenario)
    print(f"[{scenario}] {title} · 사건 {len(result.state.get('events') or [])}건 · 판정 {len(result.rows)}줄")
    print(
        f"  CHECK_CARD {counts.get('CHECK_CARD', 0)} / AUTO_PASS {counts.get('AUTO_PASS', 0)}"
        f" / SKIP {counts.get('SKIP', 0)}"
    )
    print(f"  카드 {result.card_count}장 · 이월 {len(result.deferred)}건 · 확인 대기 {result.interrupted}")
    for card in result.cards:
        print(f"  card: {card.card_id} · [{card.domain}] {card.question}")
    for item in result.deferred:
        print(f"  이월: {item['question']} → {item['next_ask_at']}")
    if result.paths:
        for name, path in result.paths.items():
            if name in {"cards_html", "auto_log", "audit"}:
                print(f"  out: {path}")


def cmd_rag(argv: list[str]) -> int:
    """조직도·내부규정 색인을 직접 검색해 본다 — 카드에 붙을 인용을 눈으로 확인할 때 쓴다."""
    parser = argparse.ArgumentParser(prog="boundary_check rag")
    parser.add_argument("query", nargs="*")
    parser.add_argument("--index", default=rag_mod.INDEX_REGULATIONS, choices=["regulations", "org"])
    parser.add_argument("--k", type=int, default=3)
    parser.add_argument("--min-score", type=float, default=1.0)
    args = parser.parse_args(argv)
    query = " ".join(args.query).strip()
    if not query:
        print('사용법: rag "대금지급 전 검수 확인" [--index org] [--k 3]')
        return 2
    hits = rag_mod.search(query, index=args.index, k=args.k, min_score=args.min_score)
    chunks = rag_mod.get_index(args.index, collect_mod.repo_root()).chunks
    print(f"[{args.index}] 색인 {len(chunks)}개 조항 · '{query}' → {len(hits)}건")
    for citation in hits:
        print(f"  - {citation.line()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__)
        return 0
    command, rest = argv[0], argv[1:]

    if command == "replay":
        return cmd_replay(_split_kv(rest))
    if command == "rag":
        return cmd_rag(rest)
    if command == "decide":
        return cmd_decide(_split_kv(rest))
    if command == "cards":
        parser = argparse.ArgumentParser(prog="boundary_check cards")
        parser.add_argument("--date", default=datetime.now().astimezone().date().isoformat())
        parser.add_argument("--dir", default=None)
        return cmd_cards(parser.parse_args(rest))
    if command == "run":
        parser = argparse.ArgumentParser(prog="boundary_check run")
        parser.add_argument("--at", default="07:00")
        parser.add_argument("--data", default=None, help="재현 데이터 파일 경로")
        parser.add_argument("--scenario", default=None)
        parser.add_argument("--replay", action="store_true")
        return cmd_run(parser.parse_args(rest))
    print(f"알 수 없는 명령: {command}")
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
