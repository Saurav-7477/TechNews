# Docker Compose and CI shortcuts. On Windows without make, see README "Local development".
.PHONY: up down logs ps migrate test test-all lint fmt

up:          ## build and start the whole stack
	docker compose up -d --build

down:        ## stop the stack (data is kept in the pgdata volume)
	docker compose down

logs:
	docker compose logs -f --tail=100

ps:
	docker compose ps

migrate:     ## apply migrations inside the stack
	docker compose run --rm migrate

test:        ## unit tests (no database needed)
	cd backend && uv run pytest -m "not integration"

test-all:    ## unit + integration (needs HUB_TEST_DATABASE_URL)
	cd backend && uv run pytest

lint:
	cd backend && uv run ruff check . && uv run ruff format --check .

fmt:
	cd backend && uv run ruff check --fix . && uv run ruff format .
