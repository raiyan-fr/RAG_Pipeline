# HareHare RAG engine — task runner.
# Replaces the old `npm run dev` shortcut. Run `make help` to list targets.

VENV := venv
PY   := $(VENV)/bin

.PHONY: help venv install dev test lint format frontend-dev frontend-build

help:            ## Show available commands
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

venv:            ## Create the virtualenv if it does not exist
	test -d $(VENV) || python3 -m venv $(VENV)

install: venv    ## Install Python dependencies into the venv
	$(PY)/pip install -r requirements.txt

dev:             ## Run FastAPI with autoreload at http://localhost:8090
	$(PY)/uvicorn app.main:app --host 0.0.0.0 --port 8090 --reload

test:            ## Run the test suite
	$(PY)/pytest

lint:            ## Lint with ruff (installed globally, not in venv)
	ruff check .

format:          ## Auto-format with ruff (installed globally, not in venv)
	ruff format .

# ── React admin panel (the real Node project under frontend/) ──────────────
frontend-dev:    ## Run the admin panel dev server (Vite)
	cd frontend && npm run dev

frontend-build:  ## Build the admin panel into static/
	cd frontend && npm run build
