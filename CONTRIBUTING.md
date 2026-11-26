# Contributing to SQLDiagnose

Thanks for contributing! SQLDiagnose diagnoses, explains and repairs SQL queries
and translates questions into verified SQL.

## Getting started

1. Fork the repo and create a branch from `main`.
2. Install the test dependencies: `pip install -r requirements-test.txt`.
3. Run the test suite: `python -m pytest -q`.
4. Lint: `ruff check .` and `ruff format .`; type check: `mypy`.

## Pull requests

- Keep changes small and focused; one PR per concern.
- Add or update tests for every change, and make sure `python -m pytest -q` passes.
- Run `ruff check .`, `ruff format .` and `mypy` before pushing (pre-commit hooks do this).
- Update docs (`README.md`, `docs/`, `reports/`) when behavior changes.
- All user-facing strings and new CLI/HTTP flags need a docs entry.

## Reporting issues

Include the Python version, the query and schema that misbehave, the analyzer verdict
you got, and the verdict you expected. For execution bugs, include the database
schema (a `CREATE TABLE` dump is enough).

By contributing you agree to license your changes under the MIT license (see LICENSE).
