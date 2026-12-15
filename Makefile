PYTHON ?= .venv/bin/python

.PHONY: build build-nocache build-dev test test-all test-unit test-integration test-slow \
	test-match coverage lint typecheck format fmtcheck version-check clean dev precommit help

# ── Build ───────────────────────────────────────────────────────────────

## Build production ARM64 image
build:
	docker buildx build --platform linux/arm64 --load \
		-t supersunho/palworld-server:latest .

## Build with no cache (full rebuild)
build-nocache:
	docker buildx build --platform linux/arm64 --load --no-cache \
		-t supersunho/palworld-server:latest .

## Quick build with target=builder (for dev testing)
build-dev:
	docker buildx build --platform linux/arm64 --load \
		--target builder -t palworld-dev:latest .

# ── Test ────────────────────────────────────────────────────────────────

## Run full test suite (matches CI)
test:
	$(PYTHON) -m pytest --tb=short -v

## Run full test suite (alias for test)
test-all:
	$(PYTHON) -m pytest --tb=short -v

## Run unit tests only (fast)
test-unit:
	$(PYTHON) -m pytest --tb=short -v -m "unit and not slow"

## Run integration tests only
test-integration:
	$(PYTHON) -m pytest --tb=short -v -m "integration"

## Run slow tests only
test-slow:
	$(PYTHON) -m pytest --tb=short -v -m "slow"

## Run tests with coverage (matches CI threshold)
coverage:
	$(PYTHON) -m pytest --tb=short -v --cov=src --cov=scripts --cov-report=term-missing --cov-fail-under=75

## Run tests matching keyword (e.g. make test-match k=backup)
test-match:
	$(PYTHON) -m pytest --tb=short -v -k $(k)

# ── Lint ────────────────────────────────────────────────────────────────

## Lint with flake8 (matches CI)
lint:
	$(PYTHON) -m flake8 src scripts tests --max-line-length=100 --extend-ignore=E203,W503,E501,F401 --per-file-ignores="src/config/base.py:F401,F811,tests/*:F841,E731,F541"

## Type check with mypy (matches CI)
typecheck:
	$(PYTHON) -m mypy src

## Format with black
format:
	$(PYTHON) -m black src scripts tests

## Check formatting with black
fmtcheck:
	$(PYTHON) -m black --check src scripts tests

## Check version consistency across project files
version-check:
	$(PYTHON) scripts/check_versions.py

# ── Setup ───────────────────────────────────────────────────────────────

## Install dev dependencies
dev:
	$(PYTHON) -m pip install -e '.[dev]'
	$(PYTHON) -m pre_commit install

## Install pre-commit hooks
precommit:
	$(PYTHON) -m pre_commit install

# ── Clean ───────────────────────────────────────────────────────────────

## Clean temporary files
clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name '*.pyc' -delete
	rm -rf .pytest_cache .coverage coverage_html/
	rm -rf *.egg-info/ dist/ build/

# ── Help ────────────────────────────────────────────────────────────────

## Show all targets
help:
	@echo "Usage: make [target]"
	@echo ""
	@echo "Build:"
	@echo "  build        Build production ARM64 image"
	@echo "  build-nocache Full rebuild (no cache)"
	@echo ""
	@echo "Test:"
	@echo "  test            Run full test suite (matches CI)"
	@echo "  test-all        Run full test suite (alias for test)"
	@echo "  test-unit       Run unit tests only (fast)"
	@echo "  test-integration Run integration tests only"
	@echo "  test-slow       Run slow tests only"
	@echo "  coverage        Run tests with coverage report (CI threshold)"
	@echo "  test-match      Run tests matching keyword (k=keyword)"
	@echo ""
	@echo "Lint:"
	@echo "  lint         Run flake8 (matches CI)"
	@echo "  typecheck    Run mypy src (matches CI)"
	@echo "  format       Format with black"
	@echo "  fmtcheck     Check formatting with black"
	@echo "  version-check Check version consistency across project files"
	@echo ""
	@echo "Setup:"
	@echo "  dev          Install dev dependencies"
	@echo "  precommit    Install pre-commit hooks"
	@echo ""
	@echo "Clean:"
	@echo "  clean        Remove temp files and caches"
