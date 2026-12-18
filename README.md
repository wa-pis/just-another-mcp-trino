# just-another-mcp-trino

MCP-сервер на Python для работы с Trino из Codex, Claude Desktop и других
клиентов через stdio. Начните с просмотра схем и чтения: это режим по
умолчанию. Когда агенту нужны изменения, явно включите `full` и выполняйте
нативные DML, DDL и `CALL` через `execute`, в том числе в управляемых сессиях
с транзакциями.

Сервер сохраняет точность `timestamp(12)` и `DECIMAL` в JSON. При потере
ответа на запись или COMMIT он сообщает `outcome_unknown` и не повторяет
SQL автоматически, чтобы клиент мог сначала проверить итог в Trino.

## Быстрый старт

Установите [версию 0.2.0 из PyPI](https://pypi.org/project/just-another-mcp-trino/0.2.0/):

```sh
uv tool install --python 3.13 'just-another-mcp-trino==0.2.0'
```

[Установка и первый запрос](docs/getting-started.md) покажет, как подключить
Codex или Claude Desktop. Wheel и sdist также доступны в
[релизе на GitHub](https://github.com/wa-pis/just-another-mcp-trino/releases/tag/v0.2.0).
Все параметры Trino описаны в [справочнике подключения](docs/configuration.md).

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

### Подключение `full` в Codex

Добавьте отдельный MCP-сервер в [конфигурацию Codex](https://learn.chatgpt.com/docs/extend/mcp?surface=cli#configure-with-configtoml) (`~/.codex/config.toml`):

```toml
[mcp_servers.trino-full]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-full.env"]

[mcp_servers.trino-full.env]
TRINO_ACCESS_MODE = "full"
```

Если пакет установлен через `uv tool install`, каталог для `command` покажет
`uv tool dir --bin`. В `trino-full.env` укажите
[параметры отдельного тестового Trino](docs/configuration.md), включая данные
для входа. Существующее подключение для чтения можно оставить как есть.
Перезапустите Codex и вызовите `get_capabilities` у `trino-full`: поле
`access_mode` должно быть `full`. Для записи, DDL и `CALL` используйте `execute`.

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
