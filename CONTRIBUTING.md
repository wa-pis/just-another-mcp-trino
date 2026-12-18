# Contributing

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run
`uv sync --locked` from the repository root.

## Run the checks

```sh
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
```

The unit and integration tests use local protocol fixtures. For live tests
that write data, use a [disposable Trino instance](docs/local-trino.md).

## Build the package

Build the package and test a clean installation on one Python version:

```sh
uv build --no-sources
sh scripts/check_package_artifacts.sh 3.13.14
```

The first command puts the wheel and source distribution in `dist/`. The
second installs each artifact in its own temporary environment and runs the
installed `just-another-mcp-trino` command over stdio. CI runs the same check
on Python 3.11–3.14.

See the [Trino 484 live test corpus](docs/live-corpus.md),
[Akko comparison](docs/comparison.md), and
[OpenSpec tasks](openspec/changes/enable-full-trino-compatibility/tasks.md).
