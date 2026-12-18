# Запись и транзакции в Codex

Установите сервер и настройте подключение для чтения по
[руководству быстрого старта](getting-started.md). Ниже — отдельное подключение
для записи, чтобы продолжать пользоваться профилем `read-only`.

`query` и `explain` сохраняют политику чтения даже в режиме `full`.
Для изменений используйте `execute`. Доступные операции зависят от коннектора,
а фактические права проверяет Trino. Выдавайте подключению только нужные права.

## Подключение `full` в Codex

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
[параметры отдельного тестового Trino](configuration.md), включая данные
для входа. Существующее подключение для чтения можно оставить как есть.
Перезапустите Codex и вызовите `get_capabilities` у `trino-full`: поле
`access_mode` должно быть `full`. Для записи, DDL и `CALL` используйте `execute`.

## Первая запись на локальном Trino

На [одноразовом локальном стенде](local-trino.md) замените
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

## Запись в транзакции через Codex

Если хотите сначала проверить работу сессии, начните с
[транзакции чтения на TPCH](migration.md#когда-нужен-session_id).

Для записи используйте `trino-full` и [одноразовый Trino с Hive](live-corpus.md)
(профиль `ambiguous_write`). В этом профиле запись в многооператорной
транзакции включена настройкой
`hive.single-statement-writes=false`. Замените `docs_tx_example` на имя своей
новой тестовой схемы и выполните два отдельных вызова `execute` без `session_id`:

```sql
CREATE SCHEMA hive.docs_tx_example
CREATE TABLE hive.docs_tx_example.events (id bigint)
```

Вызовите `open_session` с `{"catalog": "hive", "schema": "docs_tx_example"}`.
Передавайте полученный `session_id` в каждый отдельный вызов `execute`:

```sql
START TRANSACTION
INSERT INTO hive.docs_tx_example.events VALUES (1)
COMMIT
```

Закройте сессию через `close_session`. Для проверки отката откройте новую
сессию с теми же аргументами и выполните три вызова `execute` с её ID:

```sql
START TRANSACTION
INSERT INTO hive.docs_tx_example.events VALUES (2)
ROLLBACK
```

В каждом сценарии проверьте видимость строки до и после завершающей команды.
Для этого вызовите `query` без `session_id`:

```json
{"sql": "SELECT id FROM hive.docs_tx_example.events ORDER BY id"}
```

До `COMMIT` чтение возвращает `[]`, а после — `[[1]]`. До и после `ROLLBACK`
результат остаётся `[[1]]`: строка `2` не сохранилась. Закройте вторую сессию.

### Откат при закрытии сессии

Откройте третью сессию с теми же аргументами. С её `session_id` выполните
два отдельных вызова `execute`:

```sql
START TRANSACTION
INSERT INTO hive.docs_tx_example.events VALUES (3)
```

Оставьте транзакцию открытой и вызовите `close_session` с ID третьей сессии:

```json
{"session_id": "<ID из open_session>"}
```

При подтверждённом откате ответ — `{"closed": true}`. Повторите `query`
без `session_id`: он по-прежнему вернёт `[[1]]`, без строки `3`. ID закрытой
сессии больше не принимается. Подробнее — в разделе
[«Закрытие и очистка»](mcp-sessions.md#закрытие-и-очистка).

### Откат при разрыве MCP-соединения

На том же тестовом Hive-стенде, где уже сохранена строка `1`, используйте
отдельное MCP-подключение к Codex. Откройте сессию с теми же аргументами
и выполните две команды отдельными вызовами `execute` с её `session_id`:

```sql
START TRANSACTION
INSERT INTO hive.docs_tx_example.events VALUES (4)
```

Дождитесь ответа `INSERT` с `update_count: 1`. Оставьте транзакцию открытой
и закройте входной канал MCP-процесса (EOF) без `close_session`, `COMMIT`
или `ROLLBACK`. В [проверке через Codex](evidence/codex-pypi-020-hive-eof-trino-484.json)
это сделала тестовая stdio-обёртка: она закрыла `stdin` MCP-процесса
и дождалась его штатного выхода.

Повторите `SELECT` из примера через независимое подключение к Trino.
Он вернёт `[[1]]`: строка `4` не сохранилась. В проверке Trino зарегистрировал
один `ROLLBACK` со статусом `FINISHED`. Сценарий проверяет EOF, полученный
работающим MCP-процессом; закрытие приложения Codex и завершение процесса
сигналом не проверялись.

Удалите созданные объекты через действующее подключение к тестовому Trino.
В MCP отправьте каждую команду отдельно через `execute` без `session_id`:

```sql
DROP TABLE hive.docs_tx_example.events
DROP SCHEMA hive.docs_tx_example
```
