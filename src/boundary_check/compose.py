"""결과물 렌더 — `out/{date}/cards.html`, `auto_log.md`, `deferred.json`.

cards.html은 외부 리소스 없는 단일 파일이다(로그인·설치 없이 브라우저로 열면 끝난다).
카드 6요소: 한 줄 질문 / 기한(why_now) / 선택지 3개 / 기본값 / 되돌리기 비용 / 근거 1개.
카드 첫머리에 어느 도메인(유관부서·법규·입찰·계약·대금지급·보안·개인정보)의 체크 항목인지 표시한다.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Template

from .models import Card

CARD_TEMPLATE = Template(
    """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>업무 바운더리 체크리스트 — {{ date }} · 카드 {{ cards|length }}장</title>
<style>
  :root { color-scheme: light; }
  * { box-sizing: border-box; }
  body { margin: 0; background: #f4f5f7; color: #16181d;
         font-family: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif;
         line-height: 1.55; }
  main { max-width: 780px; margin: 0 auto; padding: 28px 20px 64px; }
  header { margin-bottom: 20px; }
  h1 { font-size: 20px; margin: 0 0 6px; letter-spacing: -0.2px; }
  .summary { font-size: 14px; color: #5b626e; }
  .summary b { color: #16181d; }
  .card { background: #fff; border: 1px solid #e3e6ea; border-radius: 14px;
          padding: 20px 22px; margin: 16px 0; box-shadow: 0 1px 2px rgba(16,24,40,.04); }
  .card.alert { border-color: #f0b4ae; box-shadow: 0 1px 2px rgba(180,35,24,.08); }
  .tag { display: inline-block; font-size: 12px; font-weight: 600; color: #5b626e;
         background: #eef1f4; border-radius: 999px; padding: 2px 10px; margin-bottom: 12px; }
  .tag.warn { color: #b42318; background: #fdecea; }
  .tag.domain { color: #1d4ed8; background: #e8efff; }
  .tag.axis { color: #92400e; background: #fef3c7; }
  .q { font-size: 19px; font-weight: 700; margin: 0 0 4px; letter-spacing: -0.3px; }
  .why { font-size: 13px; color: #5b626e; margin: 0 0 14px; }
  ul.choices { list-style: none; margin: 0 0 14px; padding: 0; }
  ul.choices li { border: 1px solid #e3e6ea; border-radius: 10px; padding: 10px 12px; margin: 6px 0;
                  font-size: 14px; display: flex; gap: 10px; align-items: flex-start; }
  ul.choices li .btn { flex: 0 0 auto; font-size: 12px; font-weight: 700; border-radius: 6px;
                       padding: 2px 8px; background: #16181d; color: #fff; }
  ul.choices li.alt { border-style: dashed; }
  ul.choices li.alt .btn { background: #5b626e; }
  ul.choices li .cost { color: #5b626e; }
  dl { margin: 0; font-size: 13.5px; }
  dl div { display: flex; gap: 10px; padding: 8px 0; border-top: 1px solid #f0f2f5; }
  dt { flex: 0 0 92px; color: #5b626e; font-weight: 600; }
  dd { margin: 0; }
  dd.default.risk { color: #b42318; font-weight: 700; }
  blockquote { margin: 4px 0 0; padding: 8px 12px; background: #f7f8fa; border-left: 3px solid #c9ced6;
               border-radius: 0 8px 8px 0; font-size: 13px; color: #3d434d; }
  blockquote cite { display: block; margin-top: 4px; font-size: 11.5px; color: #8b929d; font-style: normal;
                    word-break: break-all; }
  blockquote .ref { display: inline-block; font-size: 11px; font-weight: 700; color: #1d4ed8;
                    background: #e8efff; border-radius: 4px; padding: 0 5px; margin-right: 6px; }
  blockquote .dept { color: #92400e; font-weight: 600; }
  .deferred { font-size: 13px; color: #5b626e; background: #eef1f4; border-radius: 10px; padding: 10px 14px; margin: 10px 0; }
  footer { margin-top: 24px; font-size: 12px; color: #8b929d; }
  footer code { background: #eceff2; border-radius: 4px; padding: 1px 5px; }
</style>
</head>
<body>
<main>
  <header>
    <h1>업무 바운더리 체크리스트 — {{ date }} {{ run_time }}</h1>
    <p class="summary">오늘 확인 카드 <b>{{ cards|length }}장</b> · 자동 처리 <b>{{ auto_count }}줄</b>
      · 규정 조항 인용 <b>{{ rag_count }}건</b>
      · 심사위원용 재현 <code>make replay SC={{ scenario }}</code></p>
  </header>

  {% for card in cards %}
  <section class="card{% if card.warning %} alert{% endif %}">
    <span class="tag domain">{{ card.domain }}</span>
    {% if card.axis %}<span class="tag axis">사고지점 · {{ card.axis }}</span>{% endif %}
    <span class="tag{% if card.warning %} warn{% endif %}">카드 {{ card.rank }}/{{ cards|length }} ·
      기한 {{ card.deadline_label }}</span>
    <p class="q">{{ card.question }}</p>
    <p class="why">{{ card.why_now }}</p>
    <ul class="choices">
      {% for choice in card.choices %}
      <li{% if choice.id == 'alt' %} class="alt"{% endif %}>
        <span class="btn">{{ choice.btn }}</span>
        <span>{{ choice.text }}{% if choice.cost %} <span class="cost">{{ choice.cost }}</span>{% endif %}</span>
      </li>
      {% endfor %}
    </ul>
    <dl>
      <div><dt>기본값</dt><dd class="default{% if card.default_risk %} risk{% endif %}">{{ card.default_outcome }}</dd></div>
      <div><dt>되돌리기</dt><dd>{{ card.undo_cost }}</dd></div>
      <div><dt>근거</dt><dd>
        {% for ev in card.evidence %}
        <blockquote><span class="ref">{{ ev.label }}</span>“{{ ev.quote }}”<cite>{{ ev.url }}{% if ev.article %} · {{ ev.article }}{% endif %}{% if ev.chunk_id %} · {{ ev.chunk_id }}{% endif %}{% if ev.dept %} · <span class="dept">소관 {{ ev.dept }}</span>{% endif %}</cite></blockquote>
        {% else %}
        <span>근거 인용 없음 — 추천 없이 질문만 올렸습니다.</span>
        {% endfor %}
      </dd></div>
      <div><dt>추천</dt><dd>{% if card.recommendation %}{{ card.recommendation }}{% elif card.evidence %}추천 없음 — 근거는 확인했지만 어느 쪽이 나은지는 원문만으로 정할 수 없습니다{% else %}추천 없음 — 원문 확인 실패{% endif %}</dd></div>
    </dl>
  </section>
  {% endfor %}

  {% if deferred %}
  <p class="deferred">오늘 상한을 넘어 {{ deferred|length }}장을 이월했습니다(드롭 아님):
    {% for d in deferred %}{{ d.question }} → {{ d.next_ask_at_label }}{% if not loop.last %} · {% endif %}{% endfor %}</p>
  {% endif %}
  {% if reserved %}
  <p class="deferred">기한이 멀어 오늘은 묻지 않고 예약한 체크 항목 {{ reserved|length }}개:
    {% for r in reserved %}{{ r.rule_id }} → {{ r.next_ask_at_label }}{% if not loop.last %} · {% endif %}{% endfor %}</p>
  {% endif %}

  <footer>판정은 룰셋, 문장은 모델. 확인 없이는 발주·계약·대금지급 0건.
    같은 입력은 <code>make replay SC={{ scenario }}</code>에서 같은 카드로 재현됩니다.</footer>
</main>
</body>
</html>
"""
)

AUTO_LOG_HEADER = """# 자동 처리 로그 — {date}

오늘 확인 카드로 올리지 않은 {count}줄입니다. 체크 항목마다 `사건 · 사업 · 규칙 · 판정 · 사유 코드 · 실제로 한 일` 1줄.
확인 카드로 올라간 항목은 `cards.json`에 있습니다.

"""
AUTO_LOG_FOOTER = """
## 집계

| 판정 | 줄 수 |
|---|---|
| SKIP | {skip} |
| AUTO_PASS | {auto} |
| 합계 | {total} |
"""


def _korean_deadline(deadline: datetime | None) -> str:
    if deadline is None:
        return "없음"
    return deadline.strftime("%m-%d %H:%M")


def _kan(card: Card, event_deadline: datetime | None) -> dict[str, Any]:
    choices = []
    for choice in card.choices:
        btn = {"approve": "확인", "hold": "보류", "discard": "해당 없음", "alt": "대안"}.get(
            choice.id, choice.id
        )
        choices.append(
            {"id": choice.id, "btn": btn, "text": choice.effect or choice.label, "cost": choice.cost}
        )
    default_risk = card.default_proceeds or "지급 요청을 하지 않" in card.default_outcome
    return {
        "rank": card.rank,
        "domain": card.domain or "체크",
        "axis": card.axis,
        "question": card.question,
        "why_now": card.why_now,
        "deadline_label": _korean_deadline(event_deadline),
        "choices": choices,
        "default_outcome": card.default_outcome,
        "default_risk": default_risk,
        "undo_cost": card.undo_cost,
        "evidence": [
            {
                "quote": e.quote,
                "url": e.url,
                "chunk_id": e.chunk_id,
                "article": e.article,
                "dept": e.dept,
                "label": "조항 인용" if e.chunk_id else "원문 발췌",
            }
            for e in card.evidence
        ],
        "recommendation": card.recommendation,
        "warning": card.warning,
    }


def render_cards_html(
    date: str,
    run_time: str,
    scenario: str,
    cards: list[Card],
    deadlines: dict[str, datetime | None],
    deferred: list[dict[str, Any]],
    reserved: list[dict[str, Any]],
    auto_count: int,
) -> str:
    deferred_view = [
        {**d, "next_ask_at_label": _korean_deadline(datetime.fromisoformat(d["next_ask_at"]))}
        for d in deferred
    ]
    reserved_view = [
        {
            **r,
            "next_ask_at_label": _korean_deadline(datetime.fromisoformat(r["next_ask_at"]))
            if r.get("next_ask_at")
            else "?",
        }
        for r in reserved
    ]
    return CARD_TEMPLATE.render(
        date=date,
        run_time=run_time,
        scenario=scenario,
        cards=[_kan(card, deadlines.get(card.event_id)) for card in cards],
        deferred=deferred_view,
        reserved=reserved_view,
        auto_count=auto_count,
        rag_count=sum(1 for card in cards for e in card.evidence if e.chunk_id),
    )


def render_auto_log(date: str, rows: list[dict[str, Any]]) -> str:
    """확인 카드로 올리지 않은 줄만 렌더한다(머리말 개수 = 본문 줄 수)."""
    counts = {"SKIP": 0, "AUTO_PASS": 0}
    auto_rows = [row for row in rows if row["label"] != "CHECK_CARD"]
    lines = []
    for row in auto_rows:
        counts[row["label"]] = counts.get(row["label"], 0) + 1
        reason = row.get("reason_code") or "-"
        lines.append(
            f"- {row['title']} · {row.get('project_id') or '-'} · {row.get('rule_id') or '-'}"
            f" · {row['label']} · {reason} · {row['action']}"
        )
    body = AUTO_LOG_HEADER.format(date=date, count=len(auto_rows)) + "\n".join(lines) + "\n"
    body += AUTO_LOG_FOOTER.format(
        skip=counts.get("SKIP", 0),
        auto=counts.get("AUTO_PASS", 0),
        total=len(auto_rows),
    )
    return body


def write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
