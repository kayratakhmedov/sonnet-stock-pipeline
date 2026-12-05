SHELL := /bin/bash
PYTHON ?= python
SMOKE_DIR ?= $(CURDIR)/runs/environment-check
PROVIDER ?= edge
BRIEF ?= briefs/demo-01.yaml

.PHONY: setup test smoke-render smoke-voices video demo

setup:
	$(PYTHON) -m pip install -e '.[dev,web]'
	npm ci --prefix renderer
	npm run --prefix renderer browser

test:
	$(PYTHON) -m ruff check src scripts tests web
	$(PYTHON) -m pytest -q
	npm run --prefix renderer typecheck

smoke-render:
	mkdir -p "$(SMOKE_DIR)"
	npm run --prefix renderer smoke -- "$(SMOKE_DIR)/smoke.mp4" --is-production=false
	$(PYTHON) scripts/check_smoke_render.py "$(SMOKE_DIR)/smoke.mp4"

smoke-voices:
	$(PYTHON) scripts/probe_voices.py --provider "$(PROVIDER)" "$(SMOKE_DIR)/voices"

video:
	ulimit -n 8192 && $(PYTHON) -m pipeline.cli run --brief "$(BRIEF)"

demo:
	ulimit -n 8192 && $(PYTHON) -m pipeline.cli batch briefs --mock
