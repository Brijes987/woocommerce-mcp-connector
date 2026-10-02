PY ?= python

.PHONY: install test lint run run-mock smoke-mock spec

install:
	$(PY) -m pip install -e ".[dev]"

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check .

run:
	$(PY) -m server.main

run-mock:
	$(PY) -m uvicorn scripts.mock_woocommerce:app --host 127.0.0.1 --port 8080

smoke-mock:
	$(PY) -m scripts.live_smoke_test --mock

spec:
	$(PY) -m scripts.generate_mcp_spec
