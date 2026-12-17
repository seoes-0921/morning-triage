# SPEC — 업무 바운더리 체크리스트 (Boundary Checklist) 구현 스펙

2026 LangChain Personal Agent Hackathon 제출용 구현 스펙. 이 문서는 코드가 따르는 규칙을 적는다.
구현하면서 확인한 사실과 이 스펙의 차이는 `SPEC_NOTES.md`에 있다.

## 1. 한 줄 정의와 절대 규칙

사업 진행 이벤트(착수·구매 품의·계약 단계·과업 변경·준공 검수·대금지급 등)가 들어오면
**사내규정·업무분장·계약 지침·보안 지침·법령 발췌(룰셋 + 읽기 도구)를 대조해, 지금 단계에서 반드시 짚어야 할
유관부서·법규·입찰·계약·대금지급 체크 항목만 확인 카드 최대 3장**으로 올리고,
나머지는 왜 묻지 않았는지 사유 코드 1줄을 남기고 조용히 처리한다.
카드에는 **조직도(업무분장)·내부규정을 조항 단위로 담은 BM25 RAG 색인**에서 찾은 규정 제○조와 소관 부서가
근거로 붙는다. 확인·해당 없음으로 처리한 항목은 원장(`사업|규칙`)에 기억해 다시 묻지 않는다.

판정의 중심 축은 실무 사고가 나는 **3대 지점**이다.
① **계약유형**(물품·공사·용역 중 무엇으로 계약할지 잘못 정함), ② **변경계약**(변경계약 체결 전에 일을 먼저 진행),
③ **선행확인**(검수·보안점검·CC인증·완공검사·사용전검사 확인 전에 대금지급). 세 축의 규칙은 `axis` 필드로 표시되고,
대금 지급·준공·변경 게이트에서 **정보보안 담당부서 확인**이 빠지지 않도록 `interrupt` 확인 카드로 멈춰 세운다.

1. **개인정보 금지.** 실명·소속명·회사명·사내 시스템명·계좌번호·내부 IP를 코드·픽스처·README에 쓰지 않는다.
   기관 표현은 '회사'·'사내규정'으로만 쓰고, 사업·금액·본문·규정 발췌는 모두 가상이다.
2. **판정은 룰셋, 문장은 모델.** 어떤 체크 항목이 걸리는지는 `data/boundary_rules.json`의 `when`
   조건과 원장으로만 판정한다. 모델은 이 판정을 바꿀 수 없고 카드 문안만 쓴다.
3. **판정 순서 고정.** ① 중복(이벤트 해시·이번 실행 내 같은 체크 키) → `SKIP`.
   ② 기한 지남 → `SKIP(R_STAGE_DONE)`. ③ 룰셋 `when`에 맞는 항목을 만든다 — 맞는 항목이 있으면 문구 규칙으로
   버리지 않는다. ④ 항목마다 원장 확인: 확인 완료 → `AUTO_PASS(R_ALREADY_CONFIRMED)`, 해당 없음 →
   `AUTO_PASS(R_ALREADY_NA)`, 기한 창 밖 → `AUTO_PASS(R_NOT_YET, 예약)`, 나머지 → `CHECK_CARD`.
   ⑤ 맞는 항목이 없을 때만 문구 규칙으로 `SKIP(R_AD / R_NOTICE / R_NO_ACTION / R_OUT_OF_SCOPE)`.
4. **모델에 쓰기 도구를 주지 않는다.** 판단 노드의 도구는 읽기 6종(`read_source`, `read_rule`, `read_ledger`,
   `read_profile`, `search_regulations`, `search_org_chart`)뿐이다. 실행은 확인 게이트 뒤 `commit` 노드가 한다.
   인용은 모델이 아니라 `rag.py` 색인이 먼저 찾고, 모델은 그 인용을 바꾸지 못한다.
5. **확인 없이 부작용 0건.** `commit` 앞에 LangGraph `interrupt()`.
6. **기본값을 카드마다 적는다.** "아무것도 안 하면" 무엇이 되는지 쓴다. 되돌리기 비용을 원문에서 확인할 수
   없으면 "확인 필요"로 적고 추측하지 않는다.
7. **카드 수는 계산한다.** 확인 예산 함수(§6). 상한을 넘은 카드는 드롭하지 않고 `R_BUDGET`으로 이월.
8. **재현이 1번 완료 조건.** 네트워크·API 키 없이 시나리오 13종이 전부 돈다(재현 모드).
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
│  ├─ models.py          # Event, ProjectScope, Rule(axis), Card(axis), Choice, AuditLine (pydantic)
│  ├─ collect.py         # 소스 → Event[], scope 정규화, 본문 금액 보정, 마스킹, 룰셋 로드
│  ├─ dedupe.py          # content_hash, 이벤트 원장(events/hashes), 체크 원장(checks)
│  ├─ gate.py            # 룰셋 when 매칭 + 판정 순서 + 문구 규칙 + 조항·부서 인용 연결
│  ├─ rag.py             # 조직도·내부규정 조항 색인(BM25) + search_regulations/search_org_chart
│  ├─ judge.py           # Deep Agents 판단 노드(읽기 4종 + RAG 검색 2종) + 인용 검증
│  ├─ cards.py           # 카드 조립·검증·정렬·이월
│  ├─ budget.py          # 확인 예산, 다음 브리핑, 보류 시각
│  ├─ compose.py         # cards.html, auto_log.md, deferred.json
│  ├─ commit.py          # 확인 뒤 실행, 멱등 원장
│  └─ audit.py           # JSONL 16필드 + 결과물 쓰기 + 원장 갱신
├─ profile.yaml                        # 개인 프로필(목표·선호·이력)
├─ data/sample_events.json             # 검증 데이터 이벤트 20건(판정 56줄)
├─ data/adversarial_events.json        # 적대적 홀드아웃 5건(판정 12줄)
├─ data/boundary_rules.json            # 업무 바운더리 룰셋 41개(3대 사고지점 axis 포함)
├─ fixtures/scenarios/s1_normal.yaml ~ s13_na.yaml
├─ fixtures/pages/                     # read_source 원문(업무분장·지침·법령 발췌, 재현용)
├─ fixtures/pages/p_reg_*_full.txt     # 조항 단위 내부규정 3종(계약사무·예산집행·정보화사업)
├─ fixtures/pages/p_org_duties_full.txt# 조항 단위 업무분장표(조직도)
├─ fixtures/rag/manifest.json          # RAG 색인 문서 목록(문서 → 색인 방식)
├─ fixtures/llm/cards.json             # 판단 노드 카드 문안(재현용, key = event_id::rule_id, 45개)
├─ tests/test_scenarios.py
├─ Makefile  README.md  .env.example  SPEC_NOTES.md
└─ out/{date}/                         # cards.html, cards.json, auto_log.md, audit.jsonl, deferred.json
```

## 4. 스키마

```python
class ProjectScope(BaseModel):
    project_id: str = ""     # 예: PRJ-2026-IT-101
    project_name: str = ""
    kind: str = ""           # construction | goods | service | outsourcing | software
    stage: str = ""          # planning | procurement | contract | execution | acceptance | payment
    amount_krw: int = 0
    flags: list[str] = []    # equipment_included, separate_bid_required, fire_work, ups, floor_load,
                             # downtime_plan, security_zone, computer_room, security_system, commercial_sw,
                             # maintenance_fee, license_expansion, year_end_budget, cc_certification,
                             # advance_payment, task_review, supervision, privacy_impact, ip_clause,
                             # scope_change, exit_plan, security_check, annual_renewal, resident_staff,
                             # sla, price_adjust, personal_data, credit_info, long_term_contract,
                             # saas, gen_ai, overseas_transfer, auto_renewal_card, per_user,
                             # training_optout, data_return, annual_prepay ...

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
    rule_id: str; domain: str; title: str; when: RuleWhen; source_url: str
    priority: int = 50
    axis: str = ""   # "" | "계약유형" | "변경계약" | "선행확인"

class Choice(BaseModel):
    id: Literal["approve", "hold", "discard", "alt"]
    label: str; effect: str; cost: str = ""

class Card(BaseModel):
    card_id: str; event_id: str; rule_id: str; check_key: str; domain: str; axis: str; priority: int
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

### 5.1 룰셋 (`data/boundary_rules.json`, 41개)

도메인: 유관부서 / 법규 / 입찰·계약 / 대금지급 / 보안·개인정보 / 사업·운영.
`axis`: 계약유형 · 변경계약 · 선행확인(3대 사고 지점) 또는 없음.

| rule_id | 도메인 | axis | 체크 항목 | priority |
|---|---|---|---|---|
| `AXIS-TYPE` | 입찰·계약 | 계약유형 | 계약 유형(물품·공사·용역) 판단 — `equipment_included`, stage planning/procurement/contract | 10 |
| `AXIS-CHANGE` | 입찰·계약 | 변경계약 | 변경계약 선체결 확인 — `scope_change`, stage contract/execution/acceptance/payment | 11 |
| `AXIS-PAY` | 대금지급 | 선행확인 | 검수·보안점검 확인 전 대금지급 차단 — stage acceptance/payment | 12 |
| `DEPT-OWNER` | 유관부서 | — | 총무(시설·계약)·ICT·안전보건 협의 — construction, planning/procurement | 20 |
| `LAW-FIRE` | 법규 | — | 소방시설법 착공신고 대상 확인 — `fire_work`, planning/procurement | 21 |
| `SEC-ZONE` | 보안·개인정보 | — | 보호구역·출입통제(정보보안) 협의 — `security_zone`, planning/procurement | 22 |
| `LAW-BUILD` | 법규 | — | 바닥하중 구조검토(건축법) — `floor_load`, planning/procurement | 23 |
| `OPS-DOWNTIME` | 사업·운영 | — | 서비스 중단·백업 계획 — `downtime_plan`, planning/procurement | 24 |
| `BID-SEPARATE` | 입찰·계약 | 계약유형 | 전기·정보통신·소방 분리발주 — `separate_bid_required`, planning/procurement | 25 |
| `BID-AMT` | 입찰·계약 | — | 금액 기준 입찰·수의계약 한도 — amount ≥ `bid_review_threshold_krw`, planning/procurement | 30 |
| `SEC-REVIEW` | 보안·개인정보 | — | 보안적합성 검증·CC인증·KCMVP 확인 — `security_system`, planning/procurement | 31 |
| `BID-SW-SPLIT` | 입찰·계약 | 계약유형 | 상용SW 분리발주·MAS·혁신제품 확인 — `commercial_sw`, planning/procurement | 32 |
| `MNT-FEE` | 입찰·계약 | — | 2년차 유상 유지보수 요율 명시 — `maintenance_fee`, planning/procurement/contract | 33 |
| `LIC-UNIT` | 입찰·계약 | — | 라이선스 증설 단가 확인 — `license_expansion`, planning/procurement/contract | 34 |
| `OPS-YEAREND` | 사업·운영 | — | 연말 불용 방지 집행 일정 — `year_end_budget`, planning/procurement | 35 |
| `PAY-FIRE` | 대금지급 | 선행확인 | 소방 완공필증 확인 후 준공 — `fire_work`, acceptance/payment | 40 |
| `PAY-ELEC` | 대금지급 | 선행확인 | 전기 사용전검사 완료 확인 — `ups`, acceptance/payment | 41 |
| `PAY-CERT` | 대금지급 | 선행확인 | 검수 시 CC인증서 유효기간·버전 일치 — `cc_certification`, acceptance/payment | 42 |
| `PAY-ADVANCE` | 대금지급 | 선행확인 | 선금보증서 확인 — `advance_payment`, procurement/contract/payment | 43 |
| `SI-TASK` | 입찰·계약 | — | 과업심의·대기업 참여제한·하도급 확인 — `task_review`, outsourcing, planning/procurement/contract | 50 |
| `SI-SUPERVISION` | 법규 | — | 전자정부법 감리 계획 — `supervision`, planning/procurement/contract | 51 |
| `SI-PRIVACY` | 법규 | — | 개인정보 영향평가·위탁 확인 — `privacy_impact`, planning/procurement/contract | 52 |
| `SI-IP` | 입찰·계약 | — | 지재권 귀속·보안확약서 조항 — `ip_clause`, contract | 53 |
| `SI-CHANGE` | 입찰·계약 | 변경계약 | 과업심의·변경계약 선체결 — `scope_change`, outsourcing/software, contract/execution | 54 |
| `SI-EXIT` | 사업·운영 | — | 철수 시 계정 회수·보안확약서 — `exit_plan`, execution/acceptance/payment | 55 |
| `PAY-SI` | 대금지급 | 선행확인 | 반출 보안점검·감리 후 잔금 지급 — `security_check`, acceptance/payment | 56 |
| `MNT-CONTINUITY` | 사업·운영 | — | 1월 1일 계약 공백 방지 사전 공고 — `annual_renewal`, planning/procurement/contract | 60 |
| `MNT-LABOR` | 법규 | — | 상주인력 직접 지시 금지(파견법) — `resident_staff`, planning/procurement/contract | 61 |
| `MNT-SLA` | 입찰·계약 | — | SLA 미달 감액 조항 — `sla`, planning/procurement/contract | 62 |
| `MNT-STAFF` | 입찰·계약 | — | 인력 교체 사전승인 조항 — `resident_staff`, contract | 63 |
| `MNT-PRICE` | 입찰·계약 | — | 물가변동 반영 조항 — `price_adjust`, contract/planning | 64 |
| `PRIV-01` | 법규 | — | 개인정보·신용정보 위탁 조항 명시 — `personal_data`/`credit_info`, procurement/contract | 65 |
| `BID-LONGTERM` | 입찰·계약 | — | 장기계속계약 가능 여부 — `long_term_contract`, planning/procurement/contract | 66 |
| `SAAS-TERMS` | 법규 | — | 클릭 약관 동의 우회 금지·이용 절차 — `saas`, planning/procurement/contract | 70 |
| `SAAS-CARD` | 대금지급 | — | 법인카드 해외결제 자동갱신 차단 — `auto_renewal_card`, planning/procurement/contract | 71 |
| `SAAS-USERS` | 입찰·계약 | — | 사용자 수 과금 단가·증설 조건 — `per_user`, planning/procurement/contract | 72 |
| `SAAS-TRAIN` | 법규 | — | 학습 opt-out 조항 — `training_optout`, planning/procurement/contract | 73 |
| `SAAS-RETURN` | 법규 | — | 해지 시 데이터 반환·파기 조항 — `data_return`, contract/planning | 74 |
| `SAAS-PREPAY` | 대금지급 | — | 연간 선납 구독료 회계처리 — `annual_prepay`, contract/payment | 75 |
| `PRIV-OVERSEAS` | 법규 | — | 국외이전 고지·동의(개보법 28조의8) — `overseas_transfer`, planning/procurement/contract | 76 |
| `AI-GUIDE` | 보안·개인정보 | — | 금융분야 AI 가이드라인·N2SF·CSAP 검토 — `gen_ai`, planning/procurement/contract | 77 |

각 규칙의 `source_url`은 `fixtures/pages/`의 사내규정·분장표·법령 발췌(가상 문서)를 가리킨다.

### 5.2 판정 순서

```python
def evaluate_event(event, *, now, profile, ruleset, dup_state, ledger_checks, seen_checks):
    if dup_state == "dup":                      return SKIP(R_DUP)
    matched = match_rules(event, ruleset, profile)      # priority 순
    if deadline < now:                          return SKIP(R_STAGE_DONE)       # 유일한 안전 스킵
    if not matched:                             return SKIP(text_skip_reason(event))
    for rule in matched:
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

### 5.4 3대 사고 지점 게이트 (의도한 동작)

| 지점 | 트리거(예) | 카드 |
|---|---|---|
| 계약유형 | `equipment_included`(장비+설치), `separate_bid_required`(분리발주), `commercial_sw`(상용SW) | `AXIS-TYPE` · `BID-SEPARATE` · `BID-SW-SPLIT` |
| 변경계약 | `scope_change`(과업 변경), stage execution/contract | `AXIS-CHANGE` · `SI-CHANGE` |
| 선행확인 | stage acceptance/payment, `fire_work`, `ups`, `cc_certification`, `advance_payment`, `security_check` | `AXIS-PAY` · `PAY-FIRE` · `PAY-ELEC` · `PAY-CERT` · `PAY-ADVANCE` · `PAY-SI` |

- `s7_payment_gate`(준공 검수 뒤 대금지급) → `AXIS-PAY`·`PAY-FIRE`·`PAY-ELEC` 3장, 모두 `axis=선행확인`.
- `s8_change_gate`(과업 변경, 변경계약 전 착수) → `AXIS-CHANGE`·`SI-CHANGE` 2장, 모두 `axis=변경계약`.
- `s1_normal`·`s2_datacenter` 첫 카드 → `AXIS-TYPE`(`axis=계약유형`).

## 5.5 조직도·내부규정 RAG (규칙 다음, 문장 전)

판정이 끝난 체크 항목마다 "어느 규정 제○조가, 어느 부서 소관인지"를 원문에서 찾아 근거로 붙인다.
판정과 인용과 문장은 서로를 바꾸지 못한다.

| 순서 | 주체 | 하는 일 | 바꿀 수 있는 것 |
|---|---|---|---|
| ① | `gate.py` (코드) | 룰셋 `when`·원장으로 체크 항목 결정 | 판정 |
| ② | `rag.py` (코드) | 항목마다 조항·소관 부서 검색, `chunk_id`·`article`·`dept` 부여 | 없다(검색만) |
| ③ | `judge.py` (Deep Agents) | 찾아온 인용을 넣어 카드 문안 작성 | 문장만 |

**색인** `fixtures/rag/manifest.json`의 문서를 프로세스 시작 시 한 번 센다.

- `articles: true` 문서(내부규정 3종·업무분장표)는 `## 제○조 (제목)` 단위로 자르고,
  조항 본문의 `소관: …` 줄을 `dept`로 분리한다. 목적·정의 조항은 색인에서 뺀다(근거가 되지 않음).
- 나머지(법령 발췌)는 줄 단위로 자른다. 규정 본문과 중복되는 요약 지침 페이지는 색인에 넣지 않는다(원문은 `read_source`가 읽는다).
- 색인 두 개: `regulations`(내부규정+법령, 조직도 제외) / `org`(업무분장표 중 소관 부서가 있는 조항만).

**검색** 순수 파이썬 BM25(k1=1.2, b=0.75) + 한글 음절 2-gram. 외부 패키지·임베딩 API 없음.

- 질의는 `rag.build_query(rule, event, index)`가 만든다: 규칙 제목(3회 반복 가중)·도메인·축 +
  그 규칙의 `when.flags_any/flags_all`에 있는 플래그의 한국어 표기 + 사건 유형/단계.
  (사건의 모든 플래그를 넣으면 그 사업의 다른 항목이 1위로 올라온다.)
- `retrieve(rule, event, top_k, min_score)` → 규정 조항 `top_k`건 + 조직도 소관 부서 최대 `top_k+1`건(부서 중복 제거),
  합계 `top_k+2`건 상한. 기본값은 `profile.yaml`의 `rag_top_k: 2`, `rag_min_score: 32`(조직도는 0.4배).
- 동점은 `chunk_id` 순 — 같은 입력이면 같은 인용이 나온다.

**근거 스키마** `Evidence`에 `chunk_id`(`REG-CONTRACT#제11조`), `doc`, `article`("제11조"), `dept`, `source`(regulations|org)
필드가 추가된다. 카드(`cards.json`·`cards.html`)와 감사 로그(`evidence`)에 같은 값이 들어간다.
인용 검증: `chunk_id`가 있으면 그 조항 본문과 대조하고, 없으면 기존대로 규칙 원문 페이지·사건 본문과 대조한다.

```python
evidence = {"url": "rule://contract/full", "quote": "변경계약은 작업을 진행하기 전에 체결한다. …",
            "chunk_id": "REG-CONTRACT#제11조", "doc": "사내 계약사무 처리규정", "article": "제11조",
            "dept": "총무(시설·계약) 담당부서", "source": "regulations"}
```

## 6. 확인 예산

```text
raw     = available_min // per_card_min        # per_card_min 기본 3분
fatigue = 1.0 (12시 이전) | 0.7 (12시 이후) | 0.5 (21시 이후 또는 전날 전부 보류)
budget  = clamp(round(raw × fatigue), 0, max_cards)   # max_cards 기본 3
```

| available_min | fatigue | raw | budget | 화면 |
|---|---|---|---|---|
| 45 | 1.0 | 15 | 3 | 카드 3장 |
| 6 | 1.0 | 2 | 2 | 카드 2장 + 6개 이월(s11_budget) |
| 6 | 0.5 | 2 | 1 | 카드 1장 + 나머지 이월 |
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
    tools=[read_source, read_rule, read_ledger, read_profile,
           search_regulations, search_org_chart],          # 읽기 6종. 쓰기 도구 없음
    system_prompt=JUDGE_PROMPT,
    subagents=[{"name": "source_verifier", "description": "...", "system_prompt": "...",
                "tools": [read_source, search_regulations, search_org_chart]}],
)
```

시스템 프롬프트의 다섯 줄: ① 판정을 바꾸지 말고 문안만 쓴다 ② 근거 인용을 못 찾으면 `recommendation`을 null로
둔다 ③ 질문은 40자 이내 한 문장 ④ 기본값과 되돌리기 비용은 원문에 있는 것만 쓴다.

## 8. CLI와 Makefile

```bash
python -m boundary_check run --at 07:00
python -m boundary_check replay SC=s1_normal BUDGET=3
python -m boundary_check replay SC=s1_normal DECISIONS=card_01:approve,card_02:hold
python -m boundary_check cards --date 2026-12-17
python -m boundary_check decide CARD=card_02 CHOICE=discard
python -m boundary_check rag "대금지급 전 검수 확인"            # 규정 조항 검색
python -m boundary_check rag "소방시설 공사 착공신고" --index org  # 소관 부서 검색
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
  판단 노드는 `fixtures/llm/cards.json`의 초안을 쓴다. 초안 key는 `event_id::rule_id`(45개).
- 모델을 부르지 않으므로 같은 입력이면 같은 카드가 나온다. 인용 검증은 재현 모드에서도 실제로 한다.
- 시나리오 13종: `s1_normal`, `s2_datacenter`, `s3_security`, `s4_si`, `s5_maintenance`, `s6_saas`,
  `s7_payment_gate`, `s8_change_gate`, `s9_silent`, `s10_memory`, `s11_budget`, `s12_approve`, `s13_na`.
- 각 시나리오는 해당 사업의 기한 창이 열리는 날짜(run_at)로 돈다: 전산실 12-17, 대금지급 12-18, 정보보호시스템
  12-20, SI·변경 12-22, SaaS 12-23, 유지보수 12-24.
- 시나리오의 `seed_checks`는 원장에 체크 상태를 심는다(s10_memory: AXIS-TYPE=확인, LAW-FIRE=해당 없음).

## 10. 테스트

`tests/test_scenarios.py` — 28개(테스트 함수 26개 + `test_card_fields` 파라미터 3개).
`tests/test_rag.py` — 16개(테스트 함수 11개 + `test_scenarios_keep_counts_with_rag` 파라미터 5개). 전체 44개.

1. s1 카드 3장(`AXIS-TYPE`, `DEPT-OWNER`, `LAW-FIRE`)과 첫 카드 `axis=계약유형`
2. s1 판정 분포(56줄: CHECK_CARD 8 / AUTO_PASS 37 / SKIP 11)와 사유 코드·이월 5
3. 데이터셋 20건의 기대 판정·사유 코드 일치(56줄)
4. s2 전산실 공사·증설: 후보 8개, 카드 3 + 이월 5, 재수신 `R_DUP`
5. s3 정보보호시스템: 후보 10개, 카드 3 + 이월 7, CC인증·분리발주·유지보수·선금보증 포함
6. s4 정보화 개발 용역: 후보 9개, 카드 3(`AXIS-CHANGE`·`AXIS-PAY`·`SI-TASK`) + 이월 6
7. s5 유지보수·보안관제 갱신: 후보 7개, 카드 3 + 이월 4
8. s6 SaaS·생성형 AI: 후보 8개, 카드 3 + 이월 5
9. s7 대금지급 게이트: 3장 모두 `axis=선행확인`, 근거에 '정보보안 담당부서 확인'
10. s8 변경계약 게이트: 2장 모두 `axis=변경계약`
11. 룰셋에 3대 축이 있고 게이트 규칙이 축을 가짐
12. s9 제외: 카드 0장, `cards.html` 미생성, `silent.log` 1줄, 10건 SKIP
13. s10 원장 기억: 확인·해당 없음 항목 `AUTO_PASS`, 나머지 6개에서 카드 3 + 이월 3
14. s11 예산: 카드 2 + 이월 6, 이월은 드롭 아님(approval deferred)
15. s12 확인·보류: `executed` 1 + `held` 1, approval approved/held/pending
16. s13 해당 없음: 실행 0건, 재실행에서 `R_ALREADY_NA` 재질문 0회
17. 멱등키 중복 시 건너뜀(`skipped_duplicate`)
18. 감사 로그 16필드·SKIP 포함(56줄)
19. 카드 질문 40자 이내·근거 인용 존재(s1, s6, s7)
20. 개인화: `bid_review_threshold_krw`·`always_na_rules` 변경 → 판정 변화
21. 확인 예산 함수·`max_cards`·`next_briefing`
22. 적대적 홀드아웃 5건 → 전부 CHECK_CARD(12줄), 본문 금액 보정 포함
23. B1 회귀: 부분 결정 후 재실행에서 미결·이월 항목 복귀, 확인 완료 유지, 중복이 원장을 덮지 않음
24. 이번 실행 내 같은 `check_key`는 한 번만 카드로(`R_DUP_CHECK`)
25. 기한 창이 열리면 예약 항목이 카드 후보로(`R_NOT_YET` → `CHECK_CARD`)
26. `decide` 경로: 체크포인트에서 이어서 확인, 원장 confirmed 반영

RAG 회귀(`test_rag.py`):

27. 색인에 내부규정 3종·업무분장표가 조항 단위로 있고 조직도 조항에 소관 부서가 붙음
28. 같은 질의는 같은 순위(동점은 `chunk_id` 순), 점수 내림차순
29. `search_org_chart`가 소관 부서를 돌려주고, 규정 색인에는 조직도 조항이 없음
30. 룰셋 41개 모두 최소 1건의 조항·부서 인용을 얻고, 그 인용문이 조항 본문에 실재함
31. 3대 축 인용이 맞는 조항으로 감(`AXIS-TYPE`→계약사무 제4조, `AXIS-CHANGE`→제11조, `AXIS-PAY`→대금지급·보안, `DEPT-OWNER`→총무·ICT)
32. 없는 문장·없는 `chunk_id`는 인용 검증을 통과하지 못함
33. s1 카드·감사 로그에 `chunk_id`·조항·부서가 남고, `SKIP` 줄은 인용하지 않음
34. `tools_called`에 `search_regulations`가 있고 쓰기 도구는 없음
35. s7 대금지급 게이트 카드 모두 조항 인용을 가짐
36. `rag_top_k` 프로필 값으로 인용 수가 달라짐
37. 인용을 붙여도 룰셋 판정(8개 CHECK_CARD·순서)은 그대로
38. 실전 5개 시나리오 모두 카드 3장 유지 + 조항 인용 존재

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
- `evidence`의 각 원소는 발췌 인용이면 `url`·`quote`만, RAG 인용이면 `chunk_id`·`article`·`dept`·`source`까지 갖는다.
  `SKIP` 줄은 인용하지 않고 비운다. `tools_called`에는 실제로 쓴 읽기·검색 도구 이름이 들어간다.

## 12. 실패와 복구

| 실패 | 감지 | 복구 |
|---|---|---|
| 소스 응답 실패(타임아웃·5xx) | HTTP 상태, 5초 타임아웃 | 1초·4초 재시도 → 그 소스만 `unavailable`에 남기고 나머지로 계속 |
| 금액 파싱 실패 | `scope.amount_krw` 0 | 본문 표기(`3억 8천만 원`, `150,000,000원` 등)에서 보정, 못 읽으면 금액 조건 규칙은 걸리지 않음 |
| 모델 출력 스키마 위반 | pydantic 검증 실패 | `AUTO_PASS(R_LOW_CONFIDENCE)` 보류, 다음 실행에서 원문 재확인 |
| 승인 대기 중 종료 | 체크포인트 존재 | 같은 thread_id로 resume(`make decide`) |
| 승인 후 중복 실행 | `idempotency_key` 중복 | 두 번째부터 `skipped_duplicate` |
| 컨텍스트 초과 | 토큰 한도 | 원문은 파일로 두고 서브에이전트가 필요한 문장만 인용해 반환 |
| 원장 손상 | JSON 파싱 실패 | 빈 원장으로 시작(중복은 다시 판정 가능) |

## 13. 완료 정의

- [x] `make replay SC=s1_normal`이 API 키 없이 통과하고 판정 56줄·카드 3장 + 이월 5
- [x] `out/2026-12-17/cards.html`이 도메인·사고지점 배지 + 6요소를 모두 보여 줌(외부 리소스 0)
- [x] `audit.jsonl` 56줄 × 16필드(`SKIP`·`AUTO_PASS` 포함)
- [x] 실전 5개 시나리오(`s2_datacenter`~`s6_saas`)와 대금지급·변경계약 게이트(`s7`, `s8`) 재생
- [x] `make replay SC=s11_budget`에서 카드 2장 + 이월 6
- [x] `make replay SC=s9_silent`에서 카드 파일 미생성
- [x] `s13_na` → 재실행에서 해당 없음 항목 재질문 0회
- [x] 28개 테스트·ruff 통과, 시나리오 13종 산출물 재실행 시 바이트 동일
- [x] 조직도·내부규정 조항 단위 RAG 색인(68청크) + `search_regulations`·`search_org_chart` 도구
- [x] 룰셋 41개 모두 최소 1건의 조항·부서 인용, 카드·감사 로그에 `chunk_id`·조항 번호·소관 부서
- [x] 테스트 44개(시나리오 28 + RAG 16)·ruff 통과, 13종 산출물 재실행 시 바이트 동일
- [ ] LangSmith trace URL 기록 — 실 실행(API 키)이 없어 이번 빌드에서는 null
