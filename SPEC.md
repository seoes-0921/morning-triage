# SPEC — 결정함 (Decision Inbox) 구현 스펙

2026 LangChain Personal Agent Hackathon 제출용 구현 스펙. 이 문서는 코드가 따르는 규칙을 적는다.
구현하면서 확인한 사실과 이 스펙의 차이는 `SPEC_NOTES.md`에 있다.

## 1. 한 줄 정의와 절대 규칙

클로드 작업 로그·제미나이 메모·업무 메일·개인 메일·캘린더·마감 알림·금융 알림·생활 알림 8곳에서
하루치를 모아, **되돌릴 수 없는 결정(돈·외부 발송·일정 확정·삭제)만 `[승인/보류/버림]` 카드 최대 3장**으로
올리고, 나머지는 왜 결정이 아닌지 사유 코드 1줄을 남기고 조용히 처리한다.

1. **개인정보 금지.** 실명·소속기관명·사내 시스템명·계좌번호·내부 IP를 코드·픽스처·README에 쓰지 않는다.
   예제 메일 주소는 `@example.com`만 쓴다.
2. **판정은 규칙, 문장은 모델.** 되돌릴 수 있는지는 아래 규칙 4항으로만 판정한다. 모델은 이 판정을 바꿀 수 없고
   카드 문안만 쓴다.
3. **판정 순서 고정.** ① 중복·처리 완료·기한 지남·자격 미달 → `AUTO_DROP`.
   ② 규칙 4항에 안 걸리면 `SILENT_PREP`. ③ 걸리지만 결정 기한이 아직이면 `SILENT_PREP + R_NOT_YET`.
   ④ 나머지만 `DECISION_CARD`.
4. **모델에 쓰기 도구를 주지 않는다.** 판단 노드의 도구는 읽기 4종뿐이다.
5. **승인 없이 부작용 0건.** `commit` 앞에 LangGraph `interrupt()`.
6. **기본값은 이미 일어나는 일.** 카드마다 "아무것도 안 하면"을 적는다. 삭제 제안의 기본값은 '유지'.
   되돌리기 비용을 원문에서 확인할 수 없으면 "확인 필요"로 적고 추측하지 않는다.
7. **카드 수는 계산한다.** 인지 예산 함수(§5). 상한을 넘은 카드는 드롭하지 않고 `R_BUDGET`으로 이월.
8. **재현이 1번 완료 조건.** `REPLAY=1`에서 네트워크·API 키 없이 시나리오 7종이 전부 돈다.
9. `deepagents`는 0.x다. 설치 직후 시그니처를 확인하고 `SPEC_NOTES.md`에 적는다. 추측으로 인자를 쓰지 않는다.
10. 판정·기본값·카드 수는 결정론으로 고정한다. 같은 입력이면 같은 분류가 나와야 한다.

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
├─ src/decision_inbox/
│  ├─ __main__.py        # CLI: run | replay | cards | decide
│  ├─ graph.py           # StateGraph 조립, interrupt 배치, 실행기
│  ├─ models.py          # Event, Effects, Evidence, Card, Choice, AuditLine (pydantic)
│  ├─ collect.py         # 8소스 → Event[], effects 정규화, 마스킹
│  ├─ dedupe.py          # content_hash + 원장 대조
│  ├─ gate.py            # 되돌릴 수 없음 규칙 4항 + 판정 순서
│  ├─ judge.py           # Deep Agents 판단 노드(읽기 도구만) + 인용 검증
│  ├─ cards.py           # 카드 조립·검증·정렬·이월
│  ├─ budget.py          # 인지 예산
│  ├─ compose.py         # cards.html, auto_log.md
│  ├─ commit.py          # 승인 뒤 실행, 멱등 원장
│  └─ audit.py           # JSONL 16필드 + 결과물 쓰기
├─ profile.yaml
├─ data/sample_events.json            # 검증 데이터 20건
├─ fixtures/scenarios/s1_normal.yaml ~ s7_delete.yaml
├─ fixtures/pages/                    # read_source 원문(재현용)
├─ fixtures/llm/cards.json            # 판단 노드 카드 문안(재현용)
├─ tests/test_scenarios.py
├─ Makefile  README.md  .env.example  SPEC_NOTES.md
└─ out/{date}/                        # cards.html, auto_log.md, audit.jsonl, deferred.json
```

## 4. 스키마

```python
class Effects(BaseModel):
    amount_krw: int | None = 0
    recipients: list[str] = []   # 본인 주소는 수집 단계에서 뺀다
    attendees: int = 0           # 내 응답으로 확정되는 참석자 수(이미 확정된 변경은 0)
    deletes: int = 0

class Event(BaseModel):
    event_id: str; source: str; type: str; received_at: datetime
    title: str; body: str = ""; deadline: datetime | None = None
    effects: Effects; source_url: str; content_hash: str

class Choice(BaseModel):
    id: Literal["approve", "hold", "discard", "alt"]
    label: str; effect: str; cost: str = ""

class Card(BaseModel):
    card_id: str; event_id: str
    question: str                 # 40자 이내 한 문장(넘으면 잘라 쓰지 않고 보류)
    why_now: str                  # 기한·충돌
    choices: list[Choice]         # 기본 3개 + 필요한 카드만 alt 1개
    default_outcome: str          # 아무것도 안 하면
    undo_cost: str                # 모르면 "확인 필요"
    evidence: list[Evidence]      # 최소 1건
    recommendation: str | None    # 근거 없으면 None
    rank: int = 0
    warning: bool = False         # 기본값이 지출·외부 공개면 True
    action: str = "noop"          # 승인 시 실행할 동작(멱등키 재료)
    confidence: float = 1.0
    default_proceeds: bool = False
```

사유 코드: `R_REFERENCE, R_PROMO, R_EXPIRED, R_ELIG_FAIL, R_DONE, R_DUP, R_NO_ACTION, R_REVERSIBLE,
R_NOT_YET, R_USER_REJECTED, R_BUDGET, R_LOW_CONFIDENCE, R_SOURCE_UNAVAILABLE`.

검증기 규칙: `evidence`가 비면 `recommendation = None`. `confidence < 0.6`이면 카드 대신
`보류(R_LOW_CONFIDENCE)`. 인용은 원문(`fixtures/pages` 또는 사건 본문)에서 실제로 찾아야 하고, 못 찾으면 근거에서 뺀다.

## 5. 결정 게이트 (규칙, 모델 아님)

```python
IRREVERSIBLE_RULES = [
    ("money_gt_0",   lambda e: (e.effects.amount_krw or 0) > 0),
    ("external_send",lambda e: any(r not in SELF_ADDRESSES for r in e.effects.recipients)),
    ("commitment",   lambda e: e.effects.attendees > 1),
    ("delete",       lambda e: e.effects.deletes > 0),
]

def classify(e, dup_state, ledger, profile, now):
    if dup_state == "rejected":                 return "AUTO_DROP", "R_USER_REJECTED"
    if dup_state == "dup":                      return "AUTO_DROP", "R_DUP"
    if expired or ineligible or done or promo or reference or no_action:
                                                return "AUTO_DROP", reason
    if only_money and amount <= profile.auto_pay_under_krw:
                                                return "SILENT_PREP", "R_REVERSIBLE"   # 개인화
    if not irreversible(e):                     return "SILENT_PREP", "R_REVERSIBLE"
    if not decision_window_open(e, profile, now): return "SILENT_PREP", "R_NOT_YET"
    return "DECISION_CARD", None
```

- `auto_pay_under_krw`(기본 0)를 150,000으로 바꾸면 129,000원 구독이 카드에서 빠지고 조용한 처리로 간다.
- `decision_window_days`(기본 4)는 "기한이 이보다 멀면 오늘은 묻지 않는다"의 값이다. 기한이 없으면 지금 묻는다.
- 미결 카드(보류·미응답)는 다음 실행에서 `R_DUP`이 아니라 **이월**이다. 사라지지 않는다.

## 6. 인지 예산

```
available_min = 캘린더 빈 시간 − 이동 − 식사
raw           = available_min // per_card_min        # per_card_min 기본 3분
fatigue       = 1.0 (12시 이전) | 0.7 (12시 이후) | 0.5 (21시 이후 또는 전날 전부 보류)
budget        = clamp(round(raw × fatigue), 0, max_cards)   # max_cards 기본 3
```

| available_min | fatigue | raw | budget | 화면 |
|---|---|---|---|---|
| 45 | 1.0 | 15 | 3 | 카드 3장 |
| 6 | 1.0 | 2 | 2 | 카드 2장 + 1장 이월 |
| 6 | 0.5 | 2 | 1 | 카드 1장 + 2장 이월 |
| 0 | — | 0 | 0 | 카드 없음, `silent.log` 1줄 |

이월은 `R_BUDGET`으로 원장에 남고 `deferred.json`에 다음 질문 시각이 예약된다. 드롭이 아니다.
카드 순서: ① 기한 임박 ② 되돌리기 비용 큼 ③ 금액 큰 순.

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

`approve` 노드가 `interrupt({"cards": [...], "budget": {...}})`로 카드를 내보내고, 결정은
`Command(resume={"card_02": "discard"})`로 받는다. `thread_id = f"run-{date}"`.

판단 노드:

```python
create_deep_agent(
    model=DEFAULT_MODEL,
    tools=[read_source, read_ledger, read_profile, read_calendar],   # 쓰기 도구 없음
    system_prompt=JUDGE_PROMPT,
    subagents=[{"name": "source_verifier", "description": "...", "system_prompt": "...",
                "tools": [read_source]}],
)
```

시스템 프롬프트의 네 줄: ① 판정을 바꾸지 말고 문안만 쓴다 ② 근거 인용을 못 찾으면 `recommendation`을 null로
둔다 ③ 질문은 40자 이내 한 문장 ④ 기본값과 되돌리기 비용은 원문에 있는 것만 쓴다.

## 8. CLI와 Makefile

```bash
python -m decision_inbox run --at 07:00
python -m decision_inbox replay SC=s1_normal BUDGET=3
python -m decision_inbox cards --date 2026-12-15
python -m decision_inbox decide CARD=card_02 CHOICE=discard
```

```make
setup:  uv sync
replay: uv run python -m decision_inbox replay SC=$(SC) $(if $(BUDGET),BUDGET=$(BUDGET),)
cards:  uv run python -m decision_inbox cards --date $(DATE)
live:   uv run python -m decision_inbox run --at $(AT)
decide: uv run python -m decision_inbox decide CARD=$(CARD) CHOICE=$(CHOICE)
test:   uv run pytest -q && uv run ruff check .
```

## 9. 재현 모드

- `REPLAY=1`(또는 API 키 없음)이면 `read_source`가 `fixtures/pages/`를 읽고, 판단 노드는
  `fixtures/llm/cards.json`의 카드 초안을 쓴다. 인용 검증은 재현 모드에서도 실제로 한다.
- 모델을 부르지 않으므로 같은 입력이면 같은 카드가 나온다.
- 시나리오 7개: `s1_normal`, `s2_duplicate`, `s3_reversible`, `s4_budget`, `s5_reject`, `s6_silent`, `s7_delete`.

## 10. 테스트

`tests/test_scenarios.py` — 요구된 12건 + 추가 6건.

1. S1 카드가 정확히 3장 2. S1 `AUTO_DROP` 9건 사유 코드 존재 3. S1 카드가 전부 되돌릴 수 없음 규칙에 걸림
4. S2 카드 1장 5. S3 카드 0장 6. S4 카드 2 + 이월 1 7. S4 이월이 DROP 아님 8. S5 승인 없이 실행 0
9. S5 재제안 0회 10. S6 카드 파일 미생성 11. S7 기본값 '유지'·자동 삭제 0 12. 멱등키 중복 시 건너뜀
13. 데이터셋 20건의 기대 라벨·사유 코드 일치 14. 감사 로그 16필드·`AUTO_DROP` 포함 15. 카드 질문 40자·근거 존재
16. 개인화 값(`auto_pay_under_krw`, `max_cards`)과 인지 예산 함수.

## 11. 감사 로그 16필드

`run_id, event_id, label, card_id, reason_code, effects, rules_fired, evidence, tools_called, budget,
approval, action_status, idempotency_key, undo_window, trace_url, ts`

`AUTO_DROP`도 1줄 남긴다. **무엇을 하지 않았는지**가 통제·추적의 핵심이기 때문이다.
`approval` 값: `approved / held / rejected / pending / deferred / not_required`.

## 12. 실패 7종과 복구

| 실패 | 감지 | 복구 |
|---|---|---|
| 소스 응답 실패(타임아웃·5xx) | HTTP 상태, 5초 타임아웃 | 1초·4초 재시도 → 그 소스만 `R_SOURCE_UNAVAILABLE` 보류, 나머지로 계속 |
| 금액 파싱 실패 | `effects.amount_krw` 없음 | 되돌릴 수 없음으로 보수적 판정, 금액은 "확인 필요" |
| 모델 출력 스키마 위반 | pydantic 검증 실패 | `보류(R_LOW_CONFIDENCE)`, 다음 실행에서 원문 재확인 |
| 승인 대기 중 종료 | 체크포인트 존재 | 같은 `thread_id`로 resume |
| 승인 후 중복 실행 | `action_id` 중복 | 두 번째부터 `skipped_duplicate` |
| 컨텍스트 초과 | 토큰 한도 | 원문은 파일로 두고 서브에이전트가 구조화 요약만 반환 |
| 내보내기 형식 변경 | 파서 예외 | 그 소스만 건너뛰고 "0건 — 형식 확인 필요" 1줄 |

## 13. 완료 정의

- [x] `make replay SC=s1_normal`이 API 키 없이 통과하고 카드 3장·자동 처리 17줄
- [x] `out/2026-12-15/cards.html`이 6요소를 모두 보여 줌
- [x] `audit.jsonl` 20줄 × 16필드(`AUTO_DROP` 포함)
- [x] `make replay SC=s4_budget BUDGET=2`에서 카드 2장 + 이월 1건
- [x] `make replay SC=s6_silent`에서 카드 파일 미생성
- [x] 18개 테스트·ruff 통과
- [ ] LangSmith trace URL 기록 — 실 실행(API 키)이 없어 이번 빌드에서는 null
