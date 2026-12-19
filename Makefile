.PHONY: test lint format ci config-check

test:
	python -m pytest tests/unit tests/security tests/integration -v

lint:
	ruff check core agent plugins functions tests
	mypy core agent plugins functions

format:
	ruff format --check core agent plugins functions tests

config-check:
	python -c "from core.config import load_config; cfg = load_config('holiday-mode.example.yml'); print('Valid:', cfg.version)"

ci: lint format config-check test
