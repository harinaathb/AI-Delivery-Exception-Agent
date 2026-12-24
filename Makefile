PY ?= python

.PHONY: help install backend-dev frontend-dev test lint typecheck migrate compose-up compose-down

help:
	@echo "install       install backend and frontend dependencies"
	@echo "backend-dev   run the API on http://127.0.0.1:8000 (SQLite by default)"
	@echo "frontend-dev  run the Vite dev server on http://127.0.0.1:5173"
	@echo "test          run backend tests"
	@echo "lint          run ruff"
	@echo "typecheck     run mypy and tsc"
	@echo "migrate       run alembic upgrade head with DATABASE_URL"
	@echo "compose-up    docker compose up --build"
	@echo "compose-down  docker compose down"

install:
	cd backend && $(PY) -m pip install -r requirements-dev.txt
	cd frontend && npm install

backend-dev:
	cd backend && $(PY) -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

frontend-dev:
	cd frontend && npm run dev

test:
	cd backend && $(PY) -m pytest -q

lint:
	cd backend && $(PY) -m ruff check app tests

typecheck:
	cd backend && $(PY) -m mypy app
	cd frontend && npx tsc --noEmit

migrate:
	cd backend && $(PY) -m alembic upgrade head

compose-up:
	docker compose up --build

compose-down:
	docker compose down
