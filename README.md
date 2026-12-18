# just-another-mcp-trino

MCP-сервер на Python для Trino. Он подключается к Codex, Claude Desktop и
другим MCP-клиентам через stdio. По умолчанию доступны просмотр метаданных
и чтение. Чтобы выполнять запись, DDL и процедуры, явно включите режим
`full` и используйте `execute`.

## Быстрый старт

Нужны CPython 3.11–3.14, [uv](https://docs.astral.sh/uv/) и доступ к
координатору Trino. Выполните в checkout проекта:

```sh
uv sync --locked
if [ ! -e .env ]; then
  (umask 077; cp .env.example .env)
fi
```

В `.env` укажите `TRINO_HOST` без схемы и порта, `TRINO_USER` и, для
Basic, `TRINO_PASSWORD`. HTTPS на порту 443 используется по умолчанию.
Если у Trino другой порт, укажите `TRINO_PORT`; если сертификат подписан
частным CA, укажите путь к его PEM в `TRINO_CA_BUNDLE`. Пароли и ключи
храните вне Git.

```sh
uv run --locked just-another-mcp-trino --env-file .env
```

Команда ожидает MCP-клиента на stdin/stdout. Конфигурация проверяется при
запуске; просмотр списка инструментов и вызов `get_capabilities` не
обращаются к Trino. Dotenv загружается только с `--env-file`, переменные
процесса имеют приоритет. См. [примеры подключения и настройки](docs/configuration.md).

## Подключить MCP-клиент

Замените пути на абсолютные. Если клиент не находит `uv`, укажите путь
к его исполняемому файлу в `command`.

В [Codex](https://developers.openai.com/codex/mcp/) добавьте в
`~/.codex/config.toml`:

```toml
[mcp_servers.trino]
command = "uv"
args = [
  "--directory", "/absolute/path/just-another-mcp-trino",
  "run", "--locked", "just-another-mcp-trino",
  "--env-file", "/absolute/path/just-another-mcp-trino/.env",
]
```

В [Claude Desktop](https://py.sdk.modelcontextprotocol.io/get-started/real-host/#claude-desktop)
добавьте запись в `claude_desktop_config.json` и перезапустите клиент:

```json
{
  "mcpServers": {
    "trino": {
      "command": "uv",
      "args": [
        "--directory", "/absolute/path/just-another-mcp-trino",
        "run", "--locked", "just-another-mcp-trino",
        "--env-file", "/absolute/path/just-another-mcp-trino/.env"
      ]
    }
  }
}
```

## Чтение и результаты

| Инструмент | Для чего нужен |
| --- | --- |
| `list_catalogs()`, `list_schemas(catalog)` | Найти каталоги и схемы. |
| `list_tables(catalog, schema)`, `describe_table(catalog, schema, table)` | Посмотреть таблицы, представления и типы колонок. |
| `query(sql, max_rows?)`, `explain(sql)` | Выполнить один запрос чтения или получить план без выполнения запроса. |
| `execute(sql, parameters?, session_id?, max_rows?)` | Выполнить один оператор в текущем режиме доступа. |
| `open_session(catalog?, schema?, timezone?, session_properties?)`, `close_session(session_id)` | Открыть и закрыть управляемую сессию. |
| `get_capabilities()` | Проверить режим, ограничения и проверенные версии. |

Для первого вызова `query` передайте:

```json
{"sql": "SELECT TIMESTAMP '2024-01-02 03:04:05.123456789012' AS precise"}
```

В `structuredContent` будут отдельные `columns` с именами и типами Trino
и `rows` со значениями по позициям. Ответ сохраняет все цифры:
`rows = [["2024-01-02T03:04:05.123456789012"]]`. DECIMAL кодируется строкой;
VARBINARY — объектом с `base64`; MAP с нестроковыми SQL-ключами — парами
`entries`. Составные или непрозрачные ключи могут иметь тег исходного формата. См.
[справочник JSON-представлений](docs/result-codecs.md) для вложенных и
непрозрачных типов.

Если `truncated` равен `true`, строки результата неполные. У `execute`
есть отдельные `completion`, `update_type`, `update_count` и `warnings`;
`row_count` считает возвращённые строки. Если ответ содержит
`outcome: "outcome_unknown"`, выясните фактический итог операции в Trino
перед повтором. Сервер не предполагает, что запись или COMMIT откатились.
Подробнее — в [контракте выполнения](docs/mcp-execution.md).

## Запись, DDL и процедуры

Чтобы разрешить их, задайте в явно подключаемом файле `.env`
`TRINO_ACCESS_MODE=full`, перезапустите MCP-сервер и проверьте
`access_mode` через `get_capabilities`. Даже в этом режиме `query` и
`explain` допускают только чтение. `execute` передаёт SQL координатору;
права и возможности определяют Trino и конкретный коннектор. Выдавайте
подключению только нужные права Trino: проверка SQL не изолирует поведение
коннекторов и пользовательских функций.

На [одноразовом локальном стенде](docs/local-trino.md) замените
`docs_example` на собственную существующую тестовую схему в каталоге
`memory` и выполните каждую строку отдельным вызовом `execute`:

```sql
CREATE TABLE memory.docs_example.mcp_demo (value bigint)
INSERT INTO memory.docs_example.mcp_demo VALUES (42)
SELECT value FROM memory.docs_example.mcp_demo
DROP TABLE memory.docs_example.mcp_demo
```

В этом примере `INSERT` сообщает `update_count: 1`, а `SELECT` возвращает
`[[42]]`.

Вызов без `session_id` использует новое подключение. Для контекста между
вызовами откройте сессию. В обоих режимах можно передать начальные каталог, схему
и часовой пояс. Для `USE`, `SET`, именованных подготовленных операторов и
транзакций требуется `full` и идентификатор этой сессии.

## Сессия и транзакция

Вызовите `open_session` с аргументами:

```json
{"catalog": "tpch", "schema": "tiny", "timezone": "UTC"}
```

В режиме `full` выполните каждую строку отдельным вызовом `execute`, передавая
во всех вызовах тот же `session_id` из ответа `open_session`:

```sql
START TRANSACTION READ ONLY
SELECT count(*) AS nations FROM nation
COMMIT
```

Для отката вместо `COMMIT` вызовите `ROLLBACK`. Затем вызовите
`close_session` с тем же ID. Закрытие инвалидирует ID и пытается откатить
известную открытую транзакцию; для фиксации нужен явный `COMMIT`. Сессия
привязана к MCP-соединению и не переживает его закрытие. Поддержка записи
внутри транзакции зависит от коннектора: отдельные записи в Memory проверены,
а эффект транзакционных COMMIT и ROLLBACK проверен на Hive. См.
[правила сессий, квоты и примеры](docs/mcp-sessions.md).

## Совместимость и разработка

- [Миграция с 0.1.1](docs/migration.md): прежние read-tools, новые поля
  и явное включение `full`.
- [Матрица совместимости](docs/compatibility-matrix.md): Trino 484, драйвер
  0.341.0, коннекторы, проверенные возможности и границы доказательств.
- [Корпус Trino 484](docs/live-corpus.md) и
  [сравнение с Akko](docs/comparison.md): способы воспроизведения и результаты.
- [OpenSpec](openspec/changes/enable-full-trino-compatibility/tasks.md):
  задачи и критерии завершения.

```sh
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
```

Базовые тесты используют локальные протокольные fixtures. Для live-проверок
записи используйте только [одноразовый Trino](docs/local-trino.md).

Сборка из checkout и проверка чистой установки на одной версии Python:

```sh
uv build --no-sources
sh scripts/check_package_artifacts.sh 3.13.14
```

Первая команда помещает wheel и sdist в `dist/`. Вторая независимо
устанавливает каждый формат во временное окружение и запускает установленную
команду `just-another-mcp-trino` через stdio. В CI та же проверка
выполняется на Python 3.11–3.14.
