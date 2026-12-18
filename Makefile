.PHONY: install dev test lint up down logs pull-model

install:
	pip install -e '.[dev,mcp,pdf]'

dev:
	uvicorn agentoodle.main:app --reload --host 0.0.0.0 --port 8000

test:
	pytest -q

lint:
	ruff check src tests

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f api worker scheduler

pull-model:
	docker compose exec ollama ollama pull qwen2.5:3b
