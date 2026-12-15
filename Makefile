SC ?= s1_normal
BUDGET ?=
DATE ?= 2026-12-15
CARD ?= card_02
CHOICE ?= discard
AT ?= 07:00
DATA ?=

.PHONY: setup replay cards live decide test lint clean

setup:
	uv sync

# 재현: 네트워크·API 키 없이 상태 머신 전체를 돈다.
replay:
	uv run python -m decision_inbox replay SC=$(SC) $(if $(BUDGET),BUDGET=$(BUDGET),)

# 터미널에서 카드 3장 + 이월 목록 (12줄 이내)
cards:
	uv run python -m decision_inbox cards --date $(DATE)

# 실 실행(소스 연동 + 모델). 자격증명이 없으면 자동으로 재현 모드로 떨어진다.
live:
	uv run python -m decision_inbox run --at $(AT) $(if $(DATA),--data $(DATA),)

# 승인 대기 중인 실행을 이어서 결정한다.
decide:
	uv run python -m decision_inbox decide CARD=$(CARD) CHOICE=$(CHOICE)

test:
	uv run pytest -q
	uv run ruff check .

lint:
	uv run ruff check .

clean:
	rm -rf state .pytest_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
