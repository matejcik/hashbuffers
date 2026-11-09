.PHONY: style

style:
	uv run ruff check --fix src/ tests/
	uv run ruff format src/ tests/
	uv run pyright src/ tests/

test:
	uv run pytest

coverage:
	uv run pytest --cov-report=html
	@echo "HTML report: htmlcov/index.html"
