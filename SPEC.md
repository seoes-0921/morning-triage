# SPEC — 업무 바운더리 체크리스트 (Boundary Checklist) 구현 스펙

2026 LangChain Personal Agent Hackathon 제출용 구현 스펙. 이 문서는 코드가 따르는 규칙을 적는다.
구현하면서 확인한 사실과 이 스펙의 차이는 `SPEC_NOTES.md`에 있다.

## 1. 한 줄 정의와 절대 규칙

사업 진행 이벤트(착수·데모 요청·구매 품의·계약 단계·준공 검수·대금지급 등)가 들어오면
**사내 업무분장·계약 지침·보안 지침·법령 발췌(룰셋 + 읽기 도구)를 대조해, 지금 단계에서 반드시 짚어야 할
유관부서·법규·입찰·계약·대금지급 체크 항목만 확인 카드 최대 3장**으로 올리고,
나머지는 왜 묻지 않았는지 사유 코드 1줄을 남기고 조용히 처리한다.
확인·해당 없음으로 처리한 항목은 원장(`사업|규칙`)에 기억해 다시 묻지 않는다.

1. **개인정보 금지.** 실명·소속기관명·사내 시스템명·계좌번호·내부 IP를 코드·픽스처·README에 쓰지 않는다.
   사업·금액·본문·규정 발췌는 모두 가상이다.
2. **판정은 룰셋, 문장은 모델.** 어떤 체크 항목이 걸리는지는 `data/boundary_rules.json`의 `when`
   조건과 원장으로만 판정한다. 모델은 이 판정을 바꿀 수 없고 카드 문안만 쓴다.
3. **판정 순서 고정.** ① 중복(이벤트 해시·이번 실행 내 같은 체크 키) → `SKIP`.
   ② 기한 지남 → `SKIP(R_STAGE_DONE)`. ③ 룰셋 `when`에 맞는 항목을 만든다 — 맞는 항목이 있으면 문구 규칙으로
   버리지 않는다. ④ 항목마다 원장 확인: 확인 완료 → `AUTO_PASS(R_ALREADY_CONFIRMED)`, 해당 없음 →
   `AUTO_PASS(R_ALREADY_NA)`, 기한 창 밖 → `AUTO_PASS(R_NOT_YET, 예약)`, 나머지 → `CHECK_CARD`.
   ⑤ 맞는 항목이 없을 때만 문구 규칙으로 `SKIP(R_AD / R_NOTICE / R_NO_ACTION / R_OUT_OF_SCOPE)`.
4. **모델에 쓰기 도구를 주지 않는다.** 판단 노드의 도구는 읽기 4종(`read_source`, `read_rule`, `read_ledger`,
   `read_profile`)뿐이다. 실행은 확인 게이트 뒤 `commit` 노드가 한다.
5. **확인 없이 부작용 0건.** `commit` 앞에 LangGraph `interrupt()`.
6. **기본값을 카드마다 적는다.** "아무것도 안 하면" 무엇이 되는지 쓴다. 되돌리기 비용을 원문에서 확인할 수
   없으면 "확인 필요"로 적고 추측하지 않는다.
7. **카드 수는 계산한다.** 확인 예산 함수(§6). 상한을 넘은 카드는 드롭하지 않고 `R_BUDGET`으로 이월.
8. **재현이 1번 완료 조건.** 네트워크·API 키 없이 시나리오 8종이 전부 돈다(재현 모드).
9. `deepagents`는 0.x다. 설치 직후 시그니처를 확인하고 `SPEC_NOTES.md`에 적는다. 추측으로 인자를 쓰지 않는다.
10. 판정·기본값·카드 수는 결정론으로 고정한다. 같은 입력이면 같은 판정·같은 카드가 나와야 한다.
11. **원장 덮어쓰기 금지.** 중복 재수신(`R_DUP`)과 문구 스킵은 `checks`를 건드리지 않고, 같은 content_hash의
    이벤트 원장 줄을 덮어쓰지 않는다.

## 2. 환경

```bash
uv sync                       # 파이썬 3.11, 의존성 고정(uv.lock)
cp .env.example .env          # 실 실행(live)에만 필요
```

실행(live) 의존성: `langgraph`, `langgraph-checkpoint-sqlite`, `deepagents`, `langchain`,
`langchain-anthropic`, `langsmith`, `pydantic`, `pyyaml`, `httpx`, `jinja2`. 개발: `pytest`, `ruff`.

## 3. 저장소 구조

```
.
├─ src/boundary_check/
│  ├─ __main__.py        # CLI: run | replay | cards | decide
│  ├─ graph.py           # StateGraph 조립, interrupt 배치, 실행기
│  ├─ models.py          # Event, ProjectScope, Rule, Card, Choice, AuditLine (pydantic)
│  ├─ collect.py         # 소스 → Event[], scope 정규화, 본문 금액 보정, 마스킹, 룰셋 로드
│  ├─ dedupe.py          # content_hash, 이벤트 원장(events/hashes), 체크 원장(checks)
│  ├─ gate.py            # 룰셋 when 매칭 + 판정 순서 + 문구 규칙
│  ├─ judge.py           # Deep Agents 판단 노드(읽기 도구 4종) + 인용 검증
│  ├─ cards.py           # 카드 조립·검증·정렬·이월
│  ├─ budget.py          # 확인 예산, 다음 브리핑, 보류 시각
│  ├─ compose.py         # cards.html, auto_log.md, deferred.json
│  ├─ commit.py          # 확인 뒤 실행, 멱등 원장
│  └─ audit.py           # JSONL 16필드 + 결과물 쓰기 + 원장 갱신
├─ profile.yaml                        # 개인 프로필(목표·선호·이력)
├─ data/sample_events.json             # 검증 데이터 이벤트 20건(판정 28줄)
├─ data/adversarial_events.json        # 적대적 홀드아웃 5건(판정 10줄)
├─ data/boundary_rules.json            # 업무 바운더리 룰셋 12개
├─ fixtures/scenarios/s1_normal.yaml ~ s8_approve.yaml
├─ fixtures/pages/                     # read_source 원문(분장표·지침·법령 발췌, 재현용)
├─ fixtures/llm/cards.json             # 판단 노드 카드 문안(재현용, key = event_id::rule_id)
├─ tests/test_scenarios.py
├─ Makefile  README.md  .env.example  SPEC_NOTES.md
└─ out/{date}/                         # cards.html, cards.json, auto_log.md, audit.jsonl, deferred.json
```

## 4. 스키마

```python
class ProjectScope(BaseModel):
    project_id: str = ""     # 예: PRJ-2026-IT-041
    project_name: str = ""
    kind: str = ""           # construction | goods | service | outsourcing | software
    stage: str = ""          # planning | procurement | contract | execution | acceptance | payment
    amount_krw: int = 0
    flags: list[str] = []    # ceiling, personal_data, internal_network, external_demo,
                             # security_review, other_dept_platform ...

class Event(BaseModel):
    event_id: str; source: str; type: str; received_at: datetime
    title: str; body: str = ""; deadline: datetime | None = None
    scope: ProjectScope; source_url: str; content_hash: str

class RuleWhen(BaseModel):
    kinds: list[str] = []; stages: list[str] = []; event_types: list[str] = []
    flags_any: list[str] = []; flags_all: list[str] = []
    min_amount_krw: int | None = None
    amount_gte_pref: str | None = None   # profile.preferences 값 이름(예: bid_review_threshold_krw)

class Rule(BaseModel):
    rule_id: str; domain: str; title: str; when: RuleWhen; source_url: str; priority: int = 50

class Choice(BaseModel):
    id: Literal["approve", "hold", "discard", "alt"]
    label: str; effect: str; cost: str = ""

class Card(BaseModel):
    card_id: str; event_id: str; rule_id: str; check_key: str; domain: str; priority: int
    question: str                 # 40자 이내 한 문장(넘으면 잘라 쓰지 않고 보류)
    why_now: str                  # 기한·단계·금액
    choices: list[Choice]         # 확인(approve) / 보류(hold) / 해당 없음(discard) [+ alt]
    default_outcome: str          # 아무것도 안 하면
    undo_cost: str                # 모르면 "확인 필요"
    evidence: list[Evidence]      # 최소 1건(원문에서 찾은 인용)
    recommendation: str | None    # 근거 없으면 None
    rank: int = 0; warning: bool = False; action: str = "noop"
    confidence: float = 1.0; default_proceeds: bool = False
```

사유 코드:

| 코드 | 뜻 |
|---|---|
| `R_DUP` | 같은 업무 이벤트 중복 수신(content_hash) |
| `R_DUP_CHECK` | 같은 사업·같은 체크 항목이 이번 실행에서 이미 카드로 올라감 |
| `R_STAGE_DONE` | 기한·단계가 지남 |
| `R_AD` / `R_NOTICE` / `R_NO_ACTION` | 광고·홍보 / 단순 공지·안내 / 알림성 통지 |
| `R_OUT_OF_SCOPE` | 업무 진행 이벤트가 아니거나 걸리는 체크 항목 없음 |
| `R_ALREADY_CONFIRMED` | 원장: 이미 확인 완료한 항목 |
| `R_ALREADY_NA` | 원장: 이미 해당 없음으로 처리한 항목(또는 프로필 `always_na_rules`) |
| `R_NOT_YET` | 기한이 `stage_notice_days`보다 멀어 다음 브리핑에 예약 |
| `R_BUDGET` | 오늘 카드 상한 초과로 다음 브리핑에 이월 |
| `R_LOW_CONFIDENCE` | 판단 노드 실패·근거 부족으로 보류 |
| `R_SOURCE_UNAVAILABLE` | 소스를 읽지 못해 보류 |

라벨: `SKIP`(체크리스트에 올리지 않음) / `AUTO_PASS`(규칙·원장만으로 처리) / `CHECK_CARD`(확인 카드).

검증기 규칙: `evidence`가 비면 `recommendation = None`. `confidence < 0.6`이면 카드 대신 보류(`R_LOW_CONFIDENCE`).
인용은 원문(`fixtures/pages` 또는 사건 본문)에서 실제로 찾아야 하고, 못 찾으면 근거에서 뺀다.

## 5. 바운더리 게이트 (규칙, 모델 아님)

### 5.1 룰셋 (`data/boundary_rules.json`, 12개)

| rule_id | 도메인 | 체크 항목 | when(요약) |
|---|---|---|---|
| `DEPT-FAC` | 유관부서 | 시설·전기 담당부서 사전 협의 | kind=construction, stage∈{planning, procurement} |
| `LAW-FIRE` | 법규 | 천장 공사 소방시설 검토 | flag ceiling, stage∈{planning, procurement} |
| `BID-AMT` | 입찰·계약 | 금액 기준 입찰 방식 검토 | kind∈{construction,goods,service,outsourcing,software}, stage∈{planning,procurement}, amount ≥ `bid_review_threshold_krw` |
| `DEMO-EXT` | 보안·개인정보 | 외부 솔루션 데모 접속·반출 범위 확인 | flag external_demo, stage=planning |
| `SEC-REVIEW` | 보안·개인정보 | 보안성 검토 의뢰 | flag security_review, stage∈{planning,procurement} |
| `DEPT-PLATFORM` | 유관부서 | 타 부서 플랫폼 연계 협의 | flag other_dept_platform, stage∈{planning,procurement} |
| `PUR-01` | 입찰·계약 | 구매 품의·예산 확인 | kind=goods, stage∈{planning,procurement} |
| `NET-EXT` | 보안·개인정보 | 외부망 사전 설치 허용 확인 | flag internal_network, stage∈{planning,procurement} |
| `USB-01` | 보안·개인정보 | 이동식 매체 반입 목록·승인 절차 | flag internal_network, stage∈{procurement,contract,execution} |
| `TASK-SPEC` | 입찰·계약 | 과업지시서 산출물·검수 기준 | kind=outsourcing, stage∈{planning,procurement,contract} |
| `PRIV-01` | 법규 | 개인정보 처리 위탁 계약 명시 | flag personal_data, kind∈{outsourcing,service,software}, stage∈{procurement,contract} |
| `PAY-01` | 대금지급 | 검수 확인 후 대금지급 요청 | kind∈{…}, stage∈{acceptance,payment} |

- 우선순위(`priority`) 낮을수록 먼저: 유관부서(10) → 법규(20) → 입찰·계약(30) → 외부 데모(40) → 보안성 검토(50)
  → 플랫폼 협의(60) → 구매 품의(70) → 외부망(80) → USB(90) → 과업지시서(100) → 위탁(110) → 대금지급(120).
- 각 규칙의 `source_url`은 `fixtures/pages/`의 원문(가상 분장표·지침·법령 발췌)을 가리킨다.

### 5.2 판정 순서

```python
def evaluate_event(event, *, now, profile, ruleset, dup_state, ledger_checks, seen_checks):
    if dup_state == "dup":                      return SKIP(R_DUP)
    matched = match_rules(event, ruleset, profile)
    if deadline < now:                          return SKIP(R_STAGE_DONE)       # 유일한 안전 스킵
    if not matched:                             return SKIP(text_skip_reason(event))
    for rule in matched:                        # priority 순
        if ledger[check_key].status == "confirmed":  AUTO_PASS(R_ALREADY_CONFIRMED)
        if ledger[check_key].status == "na":         AUTO_PASS(R_ALREADY_NA)
        if rule.rule_id in profile.always_na_rules:  AUTO_PASS(R_ALREADY_NA)
        if not window_open(event, profile, now):     AUTO_PASS(R_NOT_YET, reserved_at)
        if check_key in seen_checks:                 SKIP(R_DUP_CHECK)
        seen_checks.add(check_key);                  CHECK_CARD
```

- `window_open`: 기한이 없으면 지금 묻는다. 기한이 `stage_notice_days`(7일) 안으로 들어왔으면 연다.
  밖이면 `reserved_at = next_briefing(now, briefing_at, deadline − stage_notice_days)`로 예약만 하고 오늘은 묻지 않는다.
- 문구 규칙(`AD_MARKERS`·`NOTICE_MARKERS`·`NO_ACTION_MARKERS`·유형)은 `matched`가 비었을 때만 쓴다.
  **매칭된 항목이 있으면 문구로 제외하지 않는다(B2 가드).**
- 이벤트 중복은 `content_hash`(출처·유형·제목·본문·기한·scope)로 본다. 이전에 본 이벤트라도 그 이벤트로
  올라간 체크 항목이 열려 있으면(pending/held/deferred/reserved) `dup`이 아니라 `carry`로 처리한다.
- 같은 실행에서 같은 `check_key`(사업|규칙)가 두 번째로 걸리면 `SKIP(R_DUP_CHECK)`.

### 5.3 원장 (state/<scenario>/ledger.json)

```json
{
  "version": 2,
  "events":  { "<event_id>": {"event_id", "content_hash", "title", "first_seen", "last_seen"} },
  "hashes":  { "<content_hash>": "<event_id>" },
  "checks":  { "<project_id>|<rule_id>": {"project_id", "rule_id", "event_id", "status", "card_id",
                                           "first_seen", "last_seen"} }
}
```

- `checks.status`: `pending`(미결) · `held`(보류) · `deferred`(이월) · `reserved`(예약) → 열림.
  `confirmed`(확인 완료) · `na`(해당 없음) → 닫힘. 닫힌 상태는 열린 상태로 되돌리지 않는다.
- 원장 갱신은 `audit.write_outputs`가 한다. 중복 재수신(`R_DUP`)·문구 스킵(`SKIP`)은 `checks`를 건드리지 않고,
  같은 content_hash의 이벤트 원장 줄을 덮어쓰지 않는다.

## 6. 확인 예산

```text
raw     = available_min // per_card_min        # per_card_min 기본 3분
fatigue = 1.0 (12시 이전) | 0.7 (12시 이후) | 0.5 (21시 이후 또는 전날 전부 보류)
budget  = clamp(round(raw × fatigue), 0, max_cards)   # max_cards 기본 3
```

| available_min | fatigue | raw | budget | 화면 |
|---|---|---|---|---|
| 45 | 1.0 | 15 | 3 | 카드 3장 |
| 6 | 1.0 | 2 | 2 | 카드 2장 + 1장 이월 |
| 6 | 0.5 | 2 | 1 | 카드 1장 + 2장 이월 |
| 0 | — | 0 | 0 | 카드 없음, `silent.log` 1줄 |

이월은 `R_BUDGET`으로 원장에 남고 `deferred.json`에 다음 질문 시각이 예약된다. 드롭이 아니다.
카드 순서: ① 기한 임박 ② 룰 우선순위(`priority`) ③ `rule_id`.

## 7. 그래프

```python
g.add_node("collect"); g.add_node("dedupe"); g.add_node("gate")
g.add_node("judge");   g.add_node("budget"); g.add_node("approve")
g.add_node("commit");  g.add_node("audit")

g.set_entry_point("collect")
g.add_edge("collect", "dedupe"); g.add_edge("dedupe", "gate")
g.add_conditional_edges("gate", route_gate, {"judge": "judge", "audit": "audit"})
g.add_edge("judge", "budget"); g.add_edge("budget", "approve")
g.add_conditional_edges("approve", route_approval, {"commit": "commit", "audit": "audit"})
g.add_edge("commit", "audit"); g.add_edge("audit", END)

app = g.compile(checkpointer=SqliteSaver(sqlite3.connect("state/checkpoints.sqlite")))
```

`approve` 노드가 `interrupt({"cards": [...], "budget": {...}, "deferred": [...]})`로 카드를 내보내고,
결정은 `Command(resume={"card_02": "discard"})`로 받는다(approve=확인, hold=보류, discard=해당 없음).
스레드 id는 첫 실행 `run-{date}`, 같은 상태 디렉터리의 재실행은 `run-{date}-r2`…로 새 스레드를 쓴다(이전 응답이
새 카드에 잘못 이어지지 않게). `decide`는 `last_run.json`의 마지막 스레드에 이어 붙는다.

판단 노드:

```python
create_deep_agent(
    model=DEFAULT_MODEL,
    tools=[read_source, read_rule, read_ledger, read_profile],   # 쓰기 도구 없음
    system_prompt=JUDGE_PROMPT,
    subagents=[{"name": "source_verifier", "description": "...", "system_prompt": "...",
                "tools": [read_source]}],
)
```

시스템 프롬프트의 네 줄: ① 판정을 바꾸지 말고 문안만 쓴다 ② 근거 인용을 못 찾으면 `recommendation`을 null로
둔다 ③ 질문은 40자 이내 한 문장 ④ 기본값과 되돌리기 비용은 원문에 있는 것만 쓴다.

## 8. CLI와 Makefile

```bash
python -m boundary_check run --at 07:00
python -m boundary_check replay SC=s1_normal BUDGET=3
python -m boundary_check replay SC=s1_normal DECISIONS=card_01:approve,card_02:hold
python -m boundary_check cards --date 2026-12-17
python -m boundary_check decide CARD=card_02 CHOICE=discard
```

```make
setup:   uv sync
replay:  uv run python -m boundary_check replay SC=$(SC) $(if $(BUDGET),BUDGET=$(BUDGET),)
approve: uv run python -m boundary_check replay SC=$(SC) DECISIONS=$(DECISIONS)
cards:   uv run python -m boundary_check cards --date $(DATE)
live:    uv run python -m boundary_check run --at $(AT) $(if $(DATA),--data $(DATA),)
decide:  uv run python -m boundary_check decide CARD=$(CARD) CHOICE=$(CHOICE)
test:    uv run pytest -q && uv run ruff check .
```

## 9. 재현 모드

- 재현 모드(기본, `--replay` 또는 API 키 없음, `--data` 지정 시)에서는 `read_source`가 `fixtures/pages/`를 읽고,
  판단 노드는 `fixtures/llm/cards.json`의 초안을 쓴다. 초안 key는 `event_id::rule_id`.
- 모델을 부르지 않으므로 같은 입력이면 같은 카드가 나온다. 인용 검증은 재현 모드에서도 실제로 한다.
- 시나리오 8종: `s1_normal`, `s2_duplicate`, `s3_memory`, `s4_budget`, `s5_na`, `s6_silent`, `s7_payment`, `s8_approve`.
- 시나리오의 `seed_checks`는 원장에 체크 상태를 심는다(예: 이미 확인·해당 없음 처리된 항목).

## 10. 테스트

`tests/test_scenarios.py` — 23건.

1. S1 카드가 정확히 3장(DEPT-FAC, LAW-FIRE, BID-AMT)
2. S1 판정 분포(28줄, CHECK_CARD 3 / AUTO_PASS 9 / SKIP 16)와 사유 코드
3. 데이터셋 20건의 기대 판정·사유 코드와 일치(판정 28줄)
4. S2 중복 수신 → 카드 추가 0장, 두 번째 `R_DUP`
5. S3 원장 기억 → 확인 완료·해당 없음 항목 `AUTO_PASS`, LAW-FIRE 1장만
6. S4 카드 2장 + 이월 1건(BID-AMT)
7. S4 이월은 드롭이 아님(label CHECK_CARD, approval deferred)
8. S5 해당 없음 → 실행 0건, `na_recorded`
9. S5 다음 실행에서 재질문 0회(`R_ALREADY_NA`)
10. S6 카드 파일 미생성, `silent.log` 1줄, 12줄 전부 SKIP
11. S7 대금지급 카드 기본값 '지급 요청 안 함', 자동 지급 0건
12. 멱등키 중복 시 건너뜀(`skipped_duplicate`)
13. 감사 로그 16필드·SKIP 포함(28줄)
14. 카드 질문 40자 이내·근거 인용 존재(s1, s7)
15. 개인화: `bid_review_threshold_krw`·`always_na_rules` 변경 → 판정 변화
16. 확인 예산 함수·`max_cards`·`next_briefing`
17. 적대적 홀드아웃 5건 → 전부 CHECK_CARD(10줄), 본문 금액 보정 포함
18. B1 회귀: 부분 결정 후 재실행에서 미결 항목 복귀, 확인 완료 유지, 중복이 원장을 덮지 않음
19. 이번 실행 내 같은 `check_key`는 한 번만 카드로(`R_DUP_CHECK`)
20. 기한 창이 열리면 예약 항목이 카드 후보로(`R_NOT_YET` → `CHECK_CARD`)
21. S8 확인·보류 기록: `executed` 1건 + `held` 1건, approval approved/held/pending
22. `decide` 경로: 체크포인트에서 이어서 확인, 원장 confirmed 반영

## 11. 감사 로그 16필드

`run_id, event_id, label, card_id, reason_code, effects, rules_fired, evidence, tools_called, budget,
approval, action_status, idempotency_key, undo_window, trace_url, ts`

- `SKIP`·`AUTO_PASS`도 1줄 남긴다. **무엇을 하지 않았는지**가 통제·추적의 핵심이기 때문이다.
- `effects` 자리에는 판정 재료 `scope`(`project_id, kind, stage, amount_krw, flags`)가 들어간다.
- `rules_fired`는 매칭된 `rule_id`(예: `["LAW-FIRE"]`, `["BID-AMT", "budget_capped"]`) 또는 스킵 표지(`skip:r_notice`, `dup:content_hash`).
- `approval` 값: `approved / held / na / pending / deferred / not_required / approved_duplicate_skipped`.
- `action_status`: `executed / held_for_reask / na_recorded / proposed / deferred / dropped / reserved /
  already_confirmed / already_na / auto_passed / skipped_duplicate / held_for_review`.
- 판정 단위는 체크 항목이다. 사업 이벤트 1건이 여러 체크 항목을 부르면 `event_id`가 같은 줄이 여러 개 나온다.

## 12. 실패와 복구

| 실패 | 감지 | 복구 |
|---|---|---|
| 소스 응답 실패(타임아웃·5xx) | HTTP 상태, 5초 타임아웃 | 1초·4초 재시도 → 그 소스만 `unavailable`에 남기고 나머지로 계속 |
| 금액 파싱 실패 | `scope.amount_krw` 0 | 본문 표기(`2억 3천만 원`, `150,000,000원` 등)에서 보정, 못 읽으면 금액 조건 규칙은 걸리지 않음 |
| 모델 출력 스키마 위반 | pydantic 검증 실패 | `AUTO_PASS(R_LOW_CONFIDENCE)` 보류, 다음 실행에서 원문 재확인 |
| 승인 대기 중 종료 | 체크포인트 존재 | 같은 thread_id로 resume(`make decide`) |
| 승인 후 중복 실행 | `idempotency_key` 중복 | 두 번째부터 `skipped_duplicate` |
| 컨텍스트 초과 | 토큰 한도 | 원문은 파일로 두고 서브에이전트가 필요한 문장만 인용해 반환 |
| 원장 손상 | JSON 파싱 실패 | 빈 원장으로 시작(중복은 다시 판정 가능) |

## 13. 완료 정의

- [x] `make replay SC=s1_normal`이 API 키 없이 통과하고 판정 28줄·카드 3장
- [x] `out/2026-12-17/cards.html`이 도메인 배지 + 6요소를 모두 보여 줌(외부 리소스 0)
- [x] `audit.jsonl` 28줄 × 16필드(`SKIP`·`AUTO_PASS` 포함)
- [x] `make replay SC=s4_budget`에서 카드 2장 + 이월 1건
- [x] `make replay SC=s6_silent`에서 카드 파일 미생성
- [x] `make replay SC=s5_na` → `s5` 재실행에서 해당 없음 항목 재질문 0회
- [x] 23개 테스트·ruff 통과, 시나리오 8종 산출물 재실행 시 바이트 동일
- [ ] LangSmith trace URL 기록 — 실 실행(API 키)이 없어 이번 빌드에서는 null
