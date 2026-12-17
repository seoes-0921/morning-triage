SC ?= s1_normal
BUDGET ?=
DATE ?= 2026-12-17
CARD ?= card_02
CHOICE ?= discard
AT ?= 07:00
DATA ?=
DECISIONS ?=
QUERY ?= 대금지급 전 검수 확인
INDEX ?= regulations

.PHONY: setup replay approve cards live decide rag test lint clean

setup:
	uv sync

# 재현: 네트워크·API 키 없이 상태 머신 전체를 돈다.
replay:
	uv run python -m boundary_check replay SC=$(SC) $(if $(BUDGET),BUDGET=$(BUDGET),)

# 확인·보류·해당 없음 경로를 한 번에 남긴다 (예: DECISIONS=card_01:approve,card_02:hold).
approve:
	uv run python -m boundary_check replay SC=$(SC) DECISIONS=$(DECISIONS)

# 터미널에서 확인 카드 + 이월·예약 목록
cards:
	uv run python -m boundary_check cards --date $(DATE)

# 실 실행(소스 연동 + 모델). 자격증명이 없으면 자동으로 재현 모드로 떨어진다.
live:
	uv run python -m boundary_check run --at $(AT) $(if $(DATA),--data $(DATA),)

# 확인 대기 중인 실행을 이어서 결정한다.
decide:
	uv run python -m boundary_check decide CARD=$(CARD) CHOICE=$(CHOICE)

# 조직도·내부규정 색인 검색(조항 번호·소관 부서 확인)
rag:
	uv run python -m boundary_check rag "$(QUERY)" --index $(INDEX)

test:
	uv run pytest -q
	uv run ruff check .

lint:
	uv run ruff check .

clean:
	rm -rf state .pytest_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
