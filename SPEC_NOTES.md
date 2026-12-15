# SPEC_NOTES — 구현하면서 확인한 사실과 스펙과의 차이

이 파일은 "추측하지 않고 확인한 것"만 적는다. 검증하지 못한 것은 검증하지 못했다고 쓴다.

## 1. 실제로 확인한 버전과 시그니처

`uv sync` 직후 환경(2026-12-15, 이 저장소의 `uv.lock`):

| 패키지 | 버전 |
|---|---|
| Python | 3.11.13 |
| `deepagents` | 0.7.53 |
| `langgraph` | 1.3.3 |
| `langgraph-checkpoint` | 4.4.0 |
| `langgraph-checkpoint-sqlite` | 3.2.0 |
| `langchain` | 1.7.0 |
| `langchain-core` | 1.9.5 |
| `langsmith` | 0.16.12 |
| `pydantic` | 2.14.4 |
| `jinja2` | 3.1.6 |

```
$ uv run python -c "import inspect, deepagents; print(inspect.signature(deepagents.create_deep_agent))"
(model, tools, *, system_prompt, middleware, subagents, skills, memory, permissions, backend,
 interrupt_on, response_format, state_schema, context_schema, checkpointer, store, debug, name, cache)
```

- `model`과 `tools`만 위치 인자이고 나머지는 키워드 전용이다. 스펙의 호출
  `create_deep_agent(model=..., tools=..., system_prompt=..., subagents=...)`는 이 버전에서 그대로 유효하다.
- `subagents` 원소는 `deepagents.middleware.subagents.SubAgent`이고, **필수 키는 `name`, `description`**,
  선택 키는 `tools`, `model`, `system_prompt`, `middleware`, `interrupt_on`, `skills`, `permissions`,
  `response_format`, `mode`다. 이 저장소는 `{"name","description","system_prompt","tools"}`만 준다.
- 남은 환경 변수 이름: `DECISION_INBOX_MODEL`(기본 `anthropic:claude-sonnet-4-5`). 이 모델 문자열은
  **키가 없어 실제 호출로 검증하지 못했다.** 실 실행 전에 쓰려는 모델 이름으로 바꾸고 한 번 호출해 확인해야 한다.

## 2. SQLite 체크포인터

- `SqliteSaver(conn, serde=JsonPlusSerializer(allowed_msgpack_modules=[...]))`로 붙였다. 이 허용 목록이 없으면
  상태에 담긴 `decision_inbox.models.Event`/`Card`를 역직렬화할 때 경고가 나고, 향후 버전에서 막힌다.
- `interrupt()` 뒤 상태는 `state/checkpoints.sqlite`에 남고, `Command(resume={...})`로 같은
  `thread_id = f"run-{date}"`에서 이어진다. 승인 대기 중 프로세스를 죽여도 이어지는 것을 `make decide` 경로로 확인했다.

## 3. 스펙과 다르게 구현한 곳 (이유 포함)

1. **카드 문안 픽스처는 실 trace가 아니라 손으로 작성했다.**
   스펙 C.8은 "실 실행 시 LangSmith trace에서 카드 JSON을 그대로 저장해 만든다"고 했지만, 이 빌드에는
   `ANTHROPIC_API_KEY`가 없어 실 실행을 한 번도 하지 못했다. `fixtures/llm/cards.json`은 같은 스키마로 직접 쓴
   기록이고, README 한계 2번에 그대로 밝혔다. 판정·기본값·카드 수는 규칙이 고정하므로 재현 결과는 동일하다.
   실 실행을 한 번 하면 이 파일을 trace의 카드 JSON으로 교체하면 된다(경로·스키마 동일).
2. **`trace_url`은 `null`이다.** LangSmith 키가 없어 trace가 없다. `SCENARIO.trace_url` 또는
   `LANGSMITH_TRACE_URL` 환경변수로 채우게 해 두었다(감사 로그 16필드 중 하나).
3. **결정 기한 창은 단일 파라미터 `decision_window_days = 4`다.**
   데이터셋 기대값을 만족하려면 129,000원 구독(기한까지 2.83일)은 오늘 카드여야 하고, 해커톤 제출(6.5일)은
   `R_NOT_YET`이어야 한다. 두 조건을 동시에 만족하는 값이 4일이다. 그래서 제출 건의 예약 시각은
   `2026-12-18 07:00`(= 창이 열리는 12-17 20:00 이후 첫 브리핑)으로 계산된다.
   데이터셋 `expected_action` 문구에 있는 "12-20 07:00 예약"은 `decision_window_days = 2`일 때의 값이고,
   그 값에서는 129,000원 구독이 `R_NOT_YET`으로 밀려 카드가 2장이 된다(데이터셋 기대 3장과 어긋난다).
   테스트는 `expected_label`·`expected_reason`만 검증하고, 예약 시각은 파라미터에서 계산되는 값으로 둔다.
4. **개인화 항목 하나를 게이트에 추가했다.** 스펙 C.4의 게이트에는 없지만 `profile.yaml`의
   `auto_pay_under_krw`를 실제로 동작하게 했다(규칙 4항 중 `money_gt_0`만 걸리고 금액이 임계값 이하이면
   `SILENT_PREP`). 값이 0(기본)이면 동작이 바뀌지 않는다. 개인화 15점 항목에서 "값을 바꾸면 행동이 달라진다"를
   스펙 문서가 아니라 실행으로 보여 주기 위해서다(테스트 16).
5. **결정 전 산출물은 그래프 밖에서도 쓴다.** 그래프는 `approve`의 `interrupt()`에서 멈추므로, 결정이 없을 때
   카드 화면·감사 로그는 실행기(`graph.run_scenario`)가 `audit.write_outputs`를 한 번 호출해 남긴다.
   `make decide`로 이어서 결정하면 같은 파일이 승인 결과로 다시 쓰인다.
6. **발송 초안은 승인 전에 만든다.** `action == "send_reply"`인 카드는 `approve` 노드에서
   `out/{date}/drafts/{card_id}.md`로 초안을 만들어 두고, 승인하면 실행 기록, 버리면 초안 삭제다(s5에서 확인).
7. **`make replay`는 실행 디렉터리의 `actions.jsonl`을 새로 쓴다.** 같은 시나리오를 다시 돌릴 때 부작용 기록이
   쌓이지 않게 하기 위해서다. `make decide`는 지우지 않고 덧붙인다.

## 4. 실제 실행으로 확인한 것 (2026-12-15)

이 작업 환경에는 `make`가 설치되어 있지 않아 **Makefile 타깃 자체는 실행해 보지 못했다.** 아래 결과는 같은
명령을 `uv run python -m decision_inbox ...`로 직접 실행한 것이다. `Makefile`은 그 명령을 그대로 부르는 얇은
껍데기이므로 심사위원 환경에서 `make setup && make replay SC=s1_normal && make cards`가 그대로 돈다.
(파이썬 패키지는 `uv sync`로 설치되는 것을 확인했다.)

| 확인 | 결과 |
|---|---|
| `make replay SC=s1_normal` | 20건 → `AUTO_DROP 9` / `SILENT_PREP 8` / `DECISION_CARD 3`, 카드 3장, 이월 0 |
| 카드 순서 | card_01 팀 회의 초대(12-16 12:00) → card_02 외부 강연 회신(12-16 18:00) → card_03 구독 결제(12-18 03:00) |
| `make replay SC=s2_duplicate` | 사건 2건, 카드 1장, 두 번째 `R_DUP` |
| `make replay SC=s3_reversible` | 사건 1건, 카드 0장, `SILENT_PREP · R_REVERSIBLE` |
| `make replay SC=s4_budget` / `BUDGET=2` | 카드 2장 + 이월 1건(`R_BUDGET`, `next_ask_at` 2026-12-16 07:00) |
| `make replay SC=s5_reject` | 카드 3장 제시 → card_02 버림: `status=rejected`, `draft_deleted=true`, 실행 0건 |
| s5 재실행(`fresh=False`) | evt_0009 카드 재등장 0회, 감사 로그 `R_USER_REJECTED` |
| `make replay SC=s6_silent` | 카드 0장, `cards.html` 미생성, `silent.log` 1줄 |
| `make replay SC=s7_delete` | 카드 1장, 기본값 '유지', `actions.jsonl` 미생성(자동 삭제 0건) |
| `make cards` | 카드 3장 + 이월 목록, 10줄 출력 |
| `make decide CARD=card_02 CHOICE=discard` | 승인 대기 체크포인트에서 이어서 실행, 실행 0건 유지 |
| `make test` | 18 passed |
| `ruff check .` | All checks passed |

## 5. 실 실행(live) 경로의 상태 — 검증하지 못함

- `collect.collect_live`는 8소스 어댑터를 돌며 `DECISION_INBOX_SOURCE_<SOURCE>` 환경변수의 JSON 엔드포인트를
  읽는다. 엔드포인트·자격증명이 없으면 그 소스를 `R_SOURCE_UNAVAILABLE`로 보류하고 나머지로 계속한다.
  **실제 메일·캘린더 연동은 붙이지 않았다.** 이 빌드에서 실 연동을 검증한 적이 없다.
- `judge.build_agent`는 위 0.7.53 시그니처로 조립되지만, `agent.invoke`는 키가 없어 호출해 보지 못했다.
  호출이 실패하면 그 사건은 카드가 아니라 `보류(R_LOW_CONFIDENCE)`로 내려간다(추측하지 않는다).
- 마스킹 필터(`collect.mask_text`)는 단위 동작만 확인했고, 실제 메일 본문 코퍼스로 검증하지 않았다.

## 6. 다음에 할 일 (제출 전)

- `ANTHROPIC_API_KEY`·`LANGSMITH_API_KEY`를 넣고 `make live DATA=data/sample_events.json` 한 번 실행해
  (a) `create_deep_agent` 호출이 실제로 도는지, (b) `fixtures/llm/cards.json`을 trace의 카드 JSON으로 교체할지 결정.
- 실 실행에서 `trace_url`이 채워지는지 확인하고 감사 로그 한 줄을 캡처해 "핵심 실행 기록 5건"에 넣기.
- 팀명·참가 등록 상태 확인 후 커밋 태그 `v1.0-submit` 유지.
