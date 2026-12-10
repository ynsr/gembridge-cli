CMD ?= .venv/bin/gembridge
UV_NO_PROXY := env -u http_proxy -u https_proxy -u all_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY uv

.PHONY: check
check:
	$(UV_NO_PROXY) sync -q
	uv run ruff check .
	uv run -- mypy src/
	uv run -- pytest --cov=gembridge --cov-report=term-missing --cov-fail-under=75 tests
	@tmp=$$(mktemp -d) && \
		GEMBRIDGE_CONFIG_DIR=$$tmp ./scripts/verify-cli $(CMD) "profile list" "profile remove demo"; rc=$$?; rm -rf $$tmp; exit $$rc
