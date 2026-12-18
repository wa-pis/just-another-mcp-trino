# Разработка

Для работы с исходниками установите [uv](https://docs.astral.sh/uv/getting-started/installation/)
и выполните `uv sync --locked` в корне репозитория.

## Проверки

```sh
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
```

Базовые тесты используют локальные протокольные fixtures. Для live-проверок
записи используйте только [одноразовый Trino](docs/local-trino.md).

## Сборка пакета

Соберите пакет и проверьте чистую установку на одной версии Python:

```sh
uv build --no-sources
sh scripts/check_package_artifacts.sh 3.13.14
```

Первая команда помещает wheel и sdist в `dist/`. Вторая независимо
устанавливает каждый формат во временное окружение и запускает установленную
команду `just-another-mcp-trino` через stdio. В CI та же проверка
выполняется на Python 3.11–3.14.

См. [живой корпус Trino 484](docs/live-corpus.md),
[сравнение с Akko](docs/comparison.md) и
[задачи OpenSpec](openspec/changes/enable-full-trino-compatibility/tasks.md).
