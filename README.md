# just-another-mcp-trino

MCP-сервер на Python для работы с Trino из Codex, Claude Desktop и других
клиентов через stdio. По умолчанию действует режим `read-only`: просмотр схем
и чтение таблиц. Запись, DDL, процедуры и транзакции требуют режима `full`
и соответствующих прав в Trino.

Результаты возвращаются в структурированном JSON с лимитами и без потери
точности `timestamp(12)` и `DECIMAL`. Если итог записи или `COMMIT` неизвестен,
сервер сообщает `outcome_unknown` и не повторяет SQL автоматически.

## Быстрый старт

Установите [версию 0.2.0 из PyPI](https://pypi.org/project/just-another-mcp-trino/0.2.0/):

```sh
uv tool install --python 3.13 'just-another-mcp-trino==0.2.0'
```

[Подключите Codex или Claude Desktop и выполните первый запрос](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/getting-started.md).
Wheel и sdist также доступны в [релизе на GitHub](https://github.com/wa-pis/just-another-mcp-trino/releases/tag/v0.2.0).

## Документация

- [Подключение и аутентификация](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/configuration.md) — параметры Trino, TLS и способы входа.
- [Запись и транзакции в Codex](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/codex.md) — отдельное подключение в режиме `full`, `COMMIT` и варианты отката.
- [Результаты SQL](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/result-codecs.md) — типы Trino в JSON; [выполнение и ошибки](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/mcp-execution.md) — контракт MCP.
- [Матрица совместимости](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/compatibility-matrix.md) — проверенные версии, коннекторы и известные ограничения.
- [Миграция с 0.1.1](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/migration.md) и [разработка](https://github.com/wa-pis/just-another-mcp-trino/blob/main/CONTRIBUTING.md).
