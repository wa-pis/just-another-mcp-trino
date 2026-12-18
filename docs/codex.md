# Запись и транзакции в Codex

Установите сервер и настройте подключение для чтения по
[руководству быстрого старта](getting-started.md). Ниже — отдельное подключение
для записи, чтобы продолжать пользоваться профилем `read-only`.

`query` и `explain` сохраняют политику чтения даже в режиме `full`.
Для изменений используйте `execute`. Доступные операции зависят от коннектора,
а фактические права проверяет Trino. Выдавайте подключению только нужные права.

## Поднимите одноразовый стенд Hive

Для примеров нужен локальный Docker с образом `trinodb/trino:484`. Выполните
команды в корне checkout. Для Colima укажите сокет своего локального профиля,
как в [руководстве по стенду](local-trino.md).

```sh
uv sync --locked
mkdir -p .local
run_dir="$(mktemp -d "$PWD/.local/trino-hive-codex.XXXXXXXX")"
runtime="$run_dir/hive"
docker_host=unix:///var/run/docker.sock
.venv/bin/python scripts/trino_mcp_ambiguous_write_smoke.py \
  --runtime-dir "$runtime" --docker-host "$docker_host" up
.venv/bin/python scripts/codex_hive_fixture.py --runtime-dir "$runtime" env
```

Последняя команда напечатает абсолютный путь к `$runtime/trino-full.env`.
Она переносит `host`, `port`, `user`, `password` и `ca_bundle` из приватного
`state.json` в `TRINO_HOST`, `TRINO_PORT`, `TRINO_USER`, `TRINO_PASSWORD`
и `TRINO_CA_BUNDLE` соответственно, задаёт HTTPS, Basic и `full`. Файл
создаётся с правами `0600`; значения не выводятся. Передайте этот путь
в `--env-file`. Параметры `TRINO_*` в окружении процесса имеют приоритет
над файлом: для тестового подключения уберите посторонние переопределения.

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
`uv tool dir --bin`. Используйте созданный выше `trino-full.env` или
укажите [параметры другого тестового Trino](configuration.md).
Существующее подключение для чтения можно оставить как есть.
Перезапустите Codex и вызовите `get_capabilities` у `trino-full`: поле
`access_mode` должно быть `full`. Для записи, DDL и `CALL` используйте `execute`.

## Первая запись на локальном Trino

В каталоге `memory` замените `docs_example` на имя новой тестовой схемы.
Выполните каждую строку отдельным вызовом `execute` без `session_id`:

```sql
CREATE SCHEMA memory.docs_example
CREATE TABLE memory.docs_example.mcp_demo (value bigint)
INSERT INTO memory.docs_example.mcp_demo VALUES (42)
SELECT value FROM memory.docs_example.mcp_demo
DROP TABLE memory.docs_example.mcp_demo
DROP SCHEMA memory.docs_example
```

В этом примере `INSERT` сообщает `update_count: 1`, а `SELECT` возвращает
`[[42]]`.

## Запись в транзакции через Codex

Если хотите сначала проверить работу сессии, начните с
[транзакции чтения на TPCH](migration.md#когда-нужен-session_id).

Для записи используйте `trino-full` на поднятом стенде Hive. В этом профиле
запись в многооператорной транзакции включена настройкой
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

Добавьте **второй** тестовый MCP-сервер в `~/.codex/config.toml`.
В `command` укажите абсолютный путь к `.venv/bin/python` из checkout;
в аргументах — абсолютные пути к скрипту, `$runtime` и установленному
из PyPI `just-another-mcp-trino`, который использует `trino-full`.

```toml
[mcp_servers.trino-hive-eof]
command = "/absolute/path/to/checkout/.venv/bin/python"
args = [
  "/absolute/path/to/checkout/scripts/codex_hive_fixture.py",
  "--runtime-dir", "/absolute/path/to/hive-runtime",
  "relay", "--server", "/absolute/path/to/just-another-mcp-trino",
]
```

Перезапустите Codex и вызовите `get_capabilities` у `trino-hive-eof`: ожидаются
`access_mode: full` и `server_version: 0.2.0`. Обёртка передаёт MCP-сообщения
установленному пакету и берёт настройки соединения только из состояния Hive.
Оставьте `trino-full` доступным для независимого чтения.

На `trino-hive-eof` откройте сессию с теми же аргументами и выполните команды
отдельными вызовами `execute` с её `session_id`:

```sql
START TRANSACTION
INSERT INTO hive.docs_tx_example.events VALUES (4)
```

Дождитесь `update_count: 1`. Не отправляйте `close_session`, `COMMIT` или
`ROLLBACK`. Пока транзакция открыта, в терминале с тем же `$runtime` выполните:

```sh
.venv/bin/python scripts/codex_hive_fixture.py --runtime-dir "$runtime" eof
```

Команда закроет `stdin` запущенного MCP-процесса и дождётся его выхода.
В JSON ожидаются `stdin_eof: true`, `mcp_exit_code: 0` и `close_session_calls: 0`.
Прогон одноразовый: для повторения создайте новый стенд.

На `trino-full` повторите `query` без `session_id`: результат `[[1]]`
подтверждает, что строка `4` не сохранилась. Для проверки координатора
подставьте `trino_source` из JSON и выполните на `trino-full`:

```sql
SELECT query, state
FROM system.runtime.queries
WHERE source = '<trino_source>' AND query IN ('COMMIT', 'ROLLBACK')
```

Ожидается одна строка `['ROLLBACK', 'FINISHED']`. В
[прогоне на Hive](evidence/codex-pypi-020-hive-eof-trino-484.json) именно EOF
запустил откат. Штатное закрытие приложения Codex и завершение сигналом
не входят в этот сценарий.

## Удалите тестовые ресурсы

На `trino-full` удалите объекты отдельными вызовами `execute` без `session_id`:

```sql
DROP TABLE hive.docs_tx_example.events
DROP SCHEMA hive.docs_tx_example
```

Затем остановите стенд; `down` удалит его приватный runtime. В Codex удалите
временные записи `trino-full` и `trino-hive-eof`.

```sh
.venv/bin/python scripts/trino_mcp_ambiguous_write_smoke.py --runtime-dir "$runtime" down
rmdir "$run_dir"
```
