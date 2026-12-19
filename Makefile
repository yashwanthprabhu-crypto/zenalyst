# SchoolSync. On a machine with only Python 3.11+ and PostgreSQL 16:
#   make setup migrate seed run     starts the service on http://localhost:8000
#   make test                       (with the service running) runs every test
# Settings come from the environment; a local .env (see .env.example) is read if present.

.PHONY: setup migrate seed seed-term2 run test test-unit test-db test-public

ifneq (,$(wildcard .env))
include .env
export
endif

ifeq ($(OS),Windows_NT)
VENV_PYTHON = .venv/Scripts/python.exe
PYTHON ?= python
else
VENV_PYTHON = .venv/bin/python
PYTHON ?= python3
endif

setup:      ## create a virtual environment and install dependencies
	$(PYTHON) -m venv .venv
	$(VENV_PYTHON) -m pip install --upgrade pip
	$(VENV_PYTHON) -m pip install -r requirements.txt

migrate:    ## apply every migration in app/migrations (safe to run again)
	$(VENV_PYTHON) -m app.migrate

seed:       ## load the term 1 raw rows
	$(VENV_PYTHON) seed/load_seed.py

seed-term2: ## load the term 2 raw rows (after term 1)
	$(VENV_PYTHON) seed/load_seed.py --term 2

run:        ## start the API on http://localhost:8000 (JSON logs on stdout)
	$(VENV_PYTHON) -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log

test: test-unit test-db test-public  ## everything; the public tests need `make run` in another terminal

test-unit:  ## rules as plain functions, no database
	$(VENV_PYTHON) -m pytest tests/unit

test-db:    ## the service against a real PostgreSQL at TEST_DATABASE_URL (wiped first)
	$(VENV_PYTHON) -m pytest tests/integration

test-public: ## the provided tests, against the running service at BASE_URL
	$(VENV_PYTHON) -m pytest tests/public
