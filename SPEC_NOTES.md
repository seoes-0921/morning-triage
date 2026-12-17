# SPEC_NOTES — 구현하면서 확인한 사실과 스펙과의 차이

이 파일은 "추측하지 않고 확인한 것"만 적는다. 검증하지 못한 것은 검증하지 못했다고 쓴다.

## 0. 피벗 메모 (2026-12-17, 2차 반영)

이 저장소는 2026-12-15 커밋(`bda3a55`, 태그 `v1.0-submit`)의 **결정함(Decision Inbox)** 구현을
**업무 바운더리 체크리스트(Boundary Checklist)** 주제로 덮어쓴 피벗이다. 로컬 브랜치
`pivot/boundary-checklist`(`80a0d68`, `ce60cd9`)를 2026-12-17에 `main`으로 fast-forward 병합해
`origin main`에 올렸고, 제출 태그는 `v2.0-submit`이다. 2026-12-15의 산출물(`out/2026-12-15*`, 태그
`v1.0-submit`)은 이력에만 남아 있고 현재 트리에는 없다.

- 패키지 `decision_inbox` → `boundary_check`, 명령 `python -m boundary_check`.
- 되돌릴 수 없음 4항 게이트 → **룰셋(`data/boundary_rules.json`, 41개) `when` 매칭 게이트**.
- 이벤트 1건 = 판정 1줄 → **판정 단위(체크 항목) 1줄**. 이벤트 1건이 여러 체크 항목을 부른다(20건 → 56줄).
- 원장 키 `content_hash` → **이벤트 원장(events/hashes) + 체크 원장(checks, `사업|규칙`)** 분리.
- **2차 반영: 사용자가 전달한 실전 5개 시나리오와 3대 사고 지점을 데이터·룰셋에 반영했다.**
  - ① 전산실 공사·증설(UPS·항온항습·소화설비) — `PRJ-2026-IT-101` (0001~0003)
  - ② 정보보호시스템(보안장비·SW) 도입 — `PRJ-2026-SEC-052` (0004~0005)
  - ③ 정보화 개발 용역(SI) — `PRJ-2026-SW-070` (0006~0008)
  - ④ 유지보수·보안관제 연간 용역 갱신 — `PRJ-2026-OP-081` (0009)
  - ⑤ SaaS·생성형 AI 구독 도입 — `PRJ-2026-AI-090` (0010)
  - 제외/중복: 0011~0020(공지·광고·메모·기한 지남) + 0002 재수신 `R_DUP`
  - **3대 사고 지점**을 룰셋의 `axis`로 넣었다: **계약유형**(`AXIS-TYPE`·`BID-SEPARATE`·`BID-SW-SPLIT`),
    **변경계약**(`AXIS-CHANGE`·`SI-CHANGE`), **선행확인**(`AXIS-PAY`·`PAY-FIRE`·`PAY-ELEC`·`PAY-CERT`·
    `PAY-ADVANCE`·`PAY-SI`). 대금지급·준공·변경 게이트에서 `interrupt` 확인 카드로 멈춰 세우고,
    `AXIS-PAY`의 근거는 "대금지급·준공·변경계약 전에는 검수 결과와 함께 정보보안 담당부서의 확인을 거친다"이다.
  - 표기 규칙: 회사·기관을 특정할 수 있는 표현은 쓰지 않고 **'회사'·'사내규정'**으로만 쓴다. 기관명·실명·
    사내 시스템명은 어디에도 없다(사내규정·업무분장·법령 발췌는 데모용 가상 문서 `fixtures/pages/`).
- 2차 모의심사(`work/contest/drafts/R02_2차_모의심사_리포트.md`) Blocker 중 코드 관련 항목을 반영했다.
  - **B1(원장 덮어쓰기)**: `record_event`는 같은 `content_hash`의 기존 줄을 덮어쓰지 않고,
    `R_DUP` 행은 `checks`를 건드리지 않는다. 회귀 테스트 `test_pending_check_survives_duplicate_and_partial_decision`.
  - **B2(문구 규칙이 효과 규칙보다 먼저)**: 룰셋에 매칭된 이벤트는 문구 규칙으로 버리지 않는다.
    기한 지남(`R_STAGE_DONE`)만 안전 스킵. 적대적 홀드아웃 5건(`data/adversarial_events.json`) 테스트로 고정.
  - **P3(본문 금액 미파싱)**: `collect.parse_amount_krw`로 본문 표기에서 금액을 보정한다
    ("1억 5천만 원" → 150,000,000). 홀드아웃 `evt_adv_0004`가 회귀 입력.
  - **B3(근거 없는 수치)**: 카드 문안 픽스처를 새로 썼고, 모든 수치는 원문이나 이벤트 본문에 있는 것만 썼다.
  - **B4(auto_log 머리말 ≠ 본문 줄 수)**: `render_auto_log`는 카드로 올리지 않은 줄만 렌더한다(48줄 = 머리말 48).
  - **B5(승인·보류 사례 0건)**: `s12_approve`·`s13_na` 시나리오와 `DECISIONS=...` CLI로 `executed`·`held`·`na_recorded`를 남긴다.
  - **M6(없는 `REPLAY=1` 스위치)**: 안내 문구를 `make replay SC=...`로 고쳤다.
  - **M9(재현 모드 안내 없음)**: `run`이 재현 모드일 때 한 줄 출력한다.
  - **M11(R_SOURCE_UNAVAILABLE 미방출)**: `collect_live`의 `unavailable`을 감사 로그·silent 로그에 쓰지는 않는다.
    실 소스 어댑터 자리만 있는 이번 빌드에서는 방출 경로가 여전히 없다(문서에 명시).
  - 추가 수정: 같은 상태 디렉터리에서 같은 날 재실행할 때 이전 `interrupt` 응답이 새 카드에 이어지던 문제.
    실행마다 `run-{date}`, `run-{date}-r2`… 새 체크포인트 스레드를 쓴다.

## 0.5 조직도·내부규정 RAG 추가 (3차, 2026-12-17)

요청: "일반 AX 에이전트는 아는 범위(일반 상식) 정도로만 답하지만, 기업에 특화하려면 조직도(업무분장) +
내부규정(예산·계약·정보화사업 등)을 담아두고, 팀 범위를 넘어서는 일을 할 때 그때그때 RAG처럼 검색해
관련 조항과 부서를 근거로 가이드" — 이를 코드·문서·산출물에 반영했다.

- 문서: `fixtures/pages/p_reg_contract_full.txt`(20조), `p_reg_budget_full.txt`(10조),
  `p_reg_infosys_full.txt`(19조), `p_org_duties_full.txt`(13조, 부서별 소관). 모두 데모용 가상 문서이며
  `소관: …` 줄로 부서를 붙였다. 기존 발췌 페이지(`p_contract_rule.txt` 등)는 `read_source` 원문으로 그대로 두었다.
- 색인: `fixtures/rag/manifest.json` → `rag.py`. 조항 단위(제○조) 청크 68개(내부규정 45 + 조직도 13 + 법령 발췌 10).
  순수 파이썬 BM25(k1=1.2, b=0.75) + 한글 음절 2-gram. 외부 패키지·임베딩 API를 추가하지 않았다.
- 판정과 인용의 분리: `gate.py`가 `when` 매칭으로 항목을 정하고, 같은 함수 안에서 `rag.retrieve`로 조항·부서 인용을
  붙인다(판정은 바뀌지 않음 — `test_rag_does_not_change_verdicts`). `judge.py`는 인용을 카드 근거에 합치고
  `verify_quote(..., chunk_id=...)`로 조항 본문과 대조한 뒤에만 남긴다.
- 근거 스키마: `Evidence`에 `chunk_id`·`doc`·`article`·`dept`·`source` 추가. 감사 로그 필드는 16개 그대로이고
  `evidence` 안에 들어간다.
- 도구: 판단 노드 도구가 4종 → 6종(`search_regulations`, `search_org_chart` 추가). 쓰기 도구는 여전히 없다.
- 개인화: `profile.yaml`의 `rag_top_k`(2)·`rag_min_score`(32)로 인용 수·정밀도를 바꿀 수 있다.
- CLI: `python -m boundary_check rag "질의" [--index org]`, `make rag QUERY=...`.
- 검증: `pytest` 44개 통과(시나리오 28 + `test_rag.py` 16), `ruff check .` 통과, 시나리오 13종 산출물을 두 번 다시
  돌려 66개 파일 sha256 동일(바이트 재현). 41개 룰 모두 최소 1건의 조항·부서 인용을 얻는 것을 테스트로 고정했다.
- 정직하게 남기는 것: ① 색인 문서는 가상 사내규정이다 ② 검색은 어휘 기반 BM25라 표현이 크게 다른 질문은 놓칠 수
  있다(임베딩·리랭커 없음) ③ 법령 발췌 인용에는 조항 번호가 없고 `law://` url이 근거 ID를 대신한다 ④ 목적·정의 조항은
  색인에서 제외했다 ⑤ 조직도 조항 중 소관 부서가 없는 구조 조항은 `search_org_chart` 결과에 나오지 않는다.

## 1. 실제로 확인한 버전과 시그니처

`uv sync` 뒤 이 저장소의 `.venv`(2026-12-17 확인):

| 패키지 | 버전 |
|---|---|
| Python | 3.11.13 |
| `deepagents` | 0.7.53 |
| `langgraph` | 1.3.3 |
| `langgraph-checkpoint-sqlite` | 3.2.0 |
| `langchain` | 1.7.0 |
| `langchain-core` | 1.9.5 |
| `langsmith` | 0.16.12 |
| `pydantic` | 2.14.4 |
| `jinja2` | 3.1.6 |
| `pytest` | 9.2.0 |
| `ruff` | 0.17.7 |

```
$ .venv/bin/python -c "import inspect, deepagents; print(inspect.signature(deepagents.create_deep_agent))"
(model=None, tools=None, *, system_prompt=None, middleware=(), subagents=None, skills=None,
 memory=None, permissions=None, backend=None, interrupt_on=None, response_format=None,
 state_schema=None, context_schema=None, checkpointer=None, store=None, debug=False, name=None, cache=None)
```

- `create_deep_agent(model=..., tools=..., system_prompt=..., subagents=[...])` 호출은 이 버전에서 그대로 유효하다.
- `subagents` 원소는 `{"name","description","system_prompt","tools"}`만 준다.
- 환경 변수: `BOUNDARY_CHECK_MODEL`(기본 `anthropic:claude-sonnet-4-5`). 이 모델 문자열은 키가 없어
  실제 호출로 검증하지 못했다.
- 프로젝트 이름을 `boundary-check`로 바꾸면서 `uv.lock`의 루트 패키지 이름 1줄을 함께 고쳤고,
  `uv run --offline python -m boundary_check ...`가 그대로 도는 것을 확인했다.

## 2. SQLite 체크포인터

- `SqliteSaver(conn, serde=JsonPlusSerializer(allowed_msgpack_modules=[...]))`로 붙였다. 허용 목록에
  `boundary_check.models`의 `Event`, `Card`, `Rule`, `RuleWhen`, `ProjectScope`를 넣었다.
- `interrupt()` 뒤 상태는 `state/<scenario>/checkpoints.sqlite`에 남고, `Command(resume={...})`로 같은
  `thread_id`에서 이어진다. `make decide` 경로로 확인했다.
- **같은 날 재실행**: 같은 `thread_id`로 새 입력을 넣으면 이전 실행의 `interrupt` 응답이 새 카드에
  이어지는 것을 실측했다. 그래서 실행기(`graph._next_thread_id`)가 실행마다
  `run-{date}`, `run-{date}-r2`, … 새 스레드를 쓰도록 바꿨다.

## 3. 스펙과 다르게 구현한 곳 (이유 포함)

1. **카드 문안 픽스처는 실 trace가 아니라 손으로 작성했다.** `ANTHROPIC_API_KEY`가 없어 실 실행을 하지 못했다.
   `fixtures/llm/cards.json`은 같은 스키마로 직접 쓴 기록이고 key는 `event_id::rule_id`(45개)다.
   판정·카드 수는 규칙이 고정하므로 재현 결과는 동일하다.
2. **`trace_url`은 `null`이다.** LangSmith 키가 없어 trace가 없다. `SCENARIO.trace_url` 또는
   `LANGSMITH_TRACE_URL` 환경변수로 채우게 해 두었다(감사 로그 16필드 중 하나). 두 경로 모두 실행 상태에 실리며,
   2026-12-17에 `LANGSMITH_TRACE_URL`을 넣고 `replay SC=s1_normal`을 한 번 돌려 감사 로그 `trace_url`에 그 값이
   들어가는 것을 확인했다. 값을 넣지 않으면 종전 산출물과 바이트 동일하다(13종 재생으로 확인).
3. **판정 줄의 단위는 체크 항목이다.** 이벤트 1건이 여러 체크 항목을 부르므로 감사 로그 56줄의
   `event_id`에는 같은 값이 반복된다. `effects` 필드 자리에는 `scope`(사업·유형·단계·금액·플래그)를 넣는다.
4. **기한 창은 `stage_notice_days = 7`이다.** 2026-12-17 07:00 기준으로 기한이 12-18 12:00인 전산실 공사
   항목만 열려 카드가 되고, 나머지 시나리오 항목 37줄은 `R_NOT_YET`으로 예약된다
   (12-18 / 12-20 / 12-22 / 12-23 / 12-24 07:00). 각 시나리오 YAML은 기한 창이 열리는 날짜(run_at)로 돈다.
5. **개인화 항목을 게이트에 넣었다.** `profile.yaml`의 `bid_review_threshold_krw`(BID-AMT 금액 기준),
   `always_na_rules`(늘 해당 없음으로 보는 규칙), `max_cards`(카드 상한)가 실제 동작한다.
   다만 `profile.yaml`의 기본 `bid_review_threshold_krw` 1억 원은 임의의 예시값이고, **실제 수의계약 한도
   (국가계약법 시행령 제26조 등)는 계약 유형·금액·시점에 따라 달라진다.** 수치를 규정의 확정값처럼 쓰지 말 것.
6. **시나리오 `seed_checks`로 원장을 심는다.** s10_memory가 "이미 확인·해당 없음 한 항목은 다시 묻지 않는다"를
   한 번에 보여 주기 위해서다. `events` 원장은 심지 않으므로 이벤트 중복 판정은 그대로 돈다.
7. **`decisions`의 `None`과 `{}`는 다르다.** `run_scenario(decisions=None)`은 시나리오 YAML의 `decisions`를
   쓰고, `decisions={}`는 "이번 실행은 결정 없이"라는 뜻이다(s13 재실행 테스트에서 사용).
8. **`replay`는 실행 디렉터리의 `actions.jsonl`을 새로 쓴다.** 같은 시나리오를 다시 돌릴 때 부작용 기록이
   쌓이지 않게 하기 위해서다. `decide`는 지우지 않고 덧붙인다.
9. **표기.** 기관·회사를 특정할 수 있는 표현은 쓰지 않고 '회사'·'사내규정'으로만 쓴다. `fixtures/pages/`의
   사내규정·업무분장·법령 발췌는 모두 데모용 가상 문서이며, 법령 이름(소방시설 설치 및 관리에 관한 법률,
   전기안전관리법, 건축법, 전자정부법, 소프트웨어 진흥법, 개인정보 보호법, 신용정보법, 국가계약법 시행령 등)은
   조문 취지를 요약한 예시다. 조문 번호·금액 기준을 실제 규정의 확정값으로 인용하지 말 것.

## 4. 실제 실행으로 확인한 것 (2026-12-17)

이 작업 환경에는 `make`가 없어 **Makefile 타깃 자체는 실행해 보지 못했다.** 아래는 같은 명령을
`uv run --offline python -m boundary_check ...`로 직접 실행한 결과다.

| 확인 | 결과 |
|---|---|
| `replay SC=s1_normal` | 이벤트 20건 → 판정 56줄: `CHECK_CARD 8`(카드 3 + 이월 5)·`AUTO_PASS 37`·`SKIP 11` |
| 카드 순서 | card_01 `AXIS-TYPE`(계약유형) → card_02 `DEPT-OWNER`(유관부서) → card_03 `LAW-FIRE`(법규) |
| `replay SC=s2_datacenter` | 판정 9줄, 카드 3 + 이월 5, `evt_…0002` `R_DUP` |
| `replay SC=s3_security` | 판정 10줄, 카드 3 + 이월 7 |
| `replay SC=s4_si` | 판정 9줄, 카드 3(`AXIS-CHANGE`·`AXIS-PAY`·`SI-TASK`) + 이월 6 |
| `replay SC=s5_maintenance` | 판정 7줄, 카드 3 + 이월 4 |
| `replay SC=s6_saas` | 판정 8줄, 카드 3 + 이월 5 |
| `replay SC=s7_payment_gate` | 판정 3줄, 카드 3장 모두 `axis=선행확인`(`AXIS-PAY`·`PAY-FIRE`·`PAY-ELEC`) |
| `replay SC=s8_change_gate` | 판정 2줄, 카드 2장 모두 `axis=변경계약`(`AXIS-CHANGE`·`SI-CHANGE`) |
| `replay SC=s9_silent` | 판정 10줄 전부 `SKIP`, 카드 0장, `cards.html` 미생성, `silent.log` 1줄 |
| `replay SC=s10_memory` | 판정 8줄: `AUTO_PASS 2`(`AXIS-TYPE` 확인·`LAW-FIRE` 해당 없음) + 카드 3 + 이월 3 |
| `replay SC=s11_budget` | 카드 2 + 이월 6(`R_BUDGET`, `next_ask_at` 2026-12-18 07:00) |
| `replay SC=s12_approve` | `actions.jsonl`: `executed` 1 + `held` 1(`re_ask_at` 12-18 07:00), approval approved/held/pending |
| `replay SC=s13_na` | card_02 해당 없음 → `na_recorded` 1줄, 실행 0건. 재실행에서 `R_ALREADY_NA` 재질문 0회 |
| `cards --date 2026-12-17` | 카드 3장 + 이월 5 + 예약 37 출력 |
| 재실행 재현성 | 시나리오 13종을 두 번 돌려 `out/` 전체 파일 sha256 비교 → 동일 |
| `pytest` | 28 passed (테스트 함수 26개 + `test_card_fields` 파라미터 3개) |
| `ruff check .` | All checks passed |
| `decide` 경로 | `test_decide_resumes_interrupted_run`에서 확인: 이어서 `approve` → 원장 confirmed, 나머지 pending 유지 |
| 적대적 홀드아웃 | 5건 → 판정 12줄 전부 `CHECK_CARD`(게이트 단위 테스트). 카드 문안 픽스처는 없다 |

## 5. 실 실행(live) 경로의 상태 — 수집은 확인, 모델 호출은 미검증

- `collect.collect_live`는 6개 소스 어댑터(`work_log, mail_work, calendar, erp, doc_flow, reminder`)를 돌며
  `BOUNDARY_CHECK_SOURCE_<SOURCE>` 환경변수의 JSON 목록 엔드포인트를 읽는다. 실제 메일·ERP 연동은 붙이지 않았다.
  2026-12-17에 `data/sample_events.json`을 소스별로 나눠 주는 로컬 HTTP 서버(제출 저장소 밖 보조 스크립트
  `work/contest/tools/serve_sample_sources.py`)로 이 경로를 돌려, 이벤트 20건·`unavailable` 0건
  (erp 8 · 업무메일 5 · 전자결재 2 · 업무일지 2 · 알림 2 · 캘린더 1)으로 수집되는 것을 확인했다.
  실패한 소스의 `unavailable`은 상태에만 남고 감사 로그·silent 로그에 쓰지 않는다(`R_SOURCE_UNAVAILABLE` 미방출).
- `judge.build_agent`는 위 0.7.53 시그니처로 조립되지만 `agent.invoke`는 키가 없어 호출해 보지 못했다.
  실패하면 그 항목은 카드가 아니라 `AUTO_PASS(R_LOW_CONFIDENCE)` 보류로 내려간다.
- 마스킹 필터(`collect.mask_text`)와 금액 보정(`parse_amount_krw`)은 단위 동작만 확인했고, 실제 메일 코퍼스로
  검증하지 않았다. `parse_amount_krw`는 "2억 3천만 원"·"1억 5천만 원"·"4,200만 원"·"150,000,000원" 표기만 확인했다.

## 6. 다음에 할 일 (제출 전)

- 추가 시나리오 예시가 더 오면 `data/sample_events.json`(또는 새 데이터 파일)과 `data/boundary_rules.json`,
  `fixtures/llm/cards.json`에 반영하고 판정 분포·테스트 기대값을 함께 갱신한다.
- 10쪽 설명서·3분 영상 대본은 2026-12-17에 이 저장소(업무 바운더리 체크리스트) 기준으로 다시 썼다.
  두 문서는 제출 양식이라 저장소 밖(`work/contest/drafts/`)에 있고, 저장소 안 문서는 README·SPEC·SPEC_NOTES뿐이다.
- `ANTHROPIC_API_KEY`·`LANGSMITH_API_KEY`로 `run` 1회 실행해 `create_deep_agent` 호출과 `trace_url`을 확인.
- 팀명·참가 등록 상태 확인(AIFactory 페이지 + Luma 두 곳). 저장소는 `main` 병합·푸시와 태그
  `v2.0-submit`까지 끝났으므로, 남은 것은 등록 화면의 팀명과 문서 표지의 팀명이 같은지 확인하는 일이다.
