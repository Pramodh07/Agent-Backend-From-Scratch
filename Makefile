SHELL := /bin/sh
PY := uv run
API_KEY_NAME ?= demo
DEMO_ARGS ?=
COMPOSE ?= docker compose

.DEFAULT_GOAL := help

.PHONY: help install format lint typecheck test test-cov check pre-commit migrate api-key up down logs demo wait

help:
	@echo "Agent backend targets:"
	@echo "  install     uv sync (runtime + dev dependencies)"
	@echo "  format      ruff format"
	@echo "  lint        ruff check + ruff format --check"
	@echo "  typecheck   mypy --strict app"
	@echo "  test        pytest -m 'not live'"
	@echo "  test-cov    pytest with coverage and the 80% gate"
	@echo "  check       lint + typecheck + test"
	@echo "  pre-commit  run every pre-commit hook"
	@echo "  migrate     alembic upgrade head (local DATABASE_URL)"
	@echo "  api-key     create an API key: make api-key API_KEY_NAME=demo"
	@echo "  up          docker compose up --build -d"
	@echo "  down        docker compose down"
	@echo "  logs        docker compose logs -f api worker"
	@echo "  demo        create a key if needed and run the HTTP demo"
	@echo "  wait        wait for /health/ready on the API"

install:
	$(PY) uv sync

format:
	$(PY) ruff format .

lint:
	$(PY) ruff check .
	$(PY) ruff format --check .

typecheck:
	$(PY) mypy --strict app

test:
	$(PY) pytest -m "not live"

test-cov:
	$(PY) pytest -m "not live" --cov=app --cov-report=term-missing --cov-fail-under=80

check: lint typecheck test

pre-commit:
	$(PY) pre-commit run --all-files

migrate:
	$(PY) alembic upgrade head

api-key:
	$(PY) python -m app.cli create-api-key --name "$(API_KEY_NAME)"

up:
	$(COMPOSE) up --build -d

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f api worker

demo:
	./scripts/demo.sh $(DEMO_ARGS)

wait:
	./scripts/wait-for.sh
