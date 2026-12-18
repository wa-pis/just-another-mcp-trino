# Trino в Codex: вход, запись и транзакции

Установите сервер и настройте подключение для чтения по
[руководству быстрого старта](getting-started.md). Профили входа ниже работают
в режиме `read-only`. Для записи настройте отдельное
[подключение `full`](#подключение-full-в-codex).

## Подключите JWT или mTLS

Для JWT используйте HTTPS-координатор Trino с
[настроенной проверкой JWT](https://trino.io/docs/current/security/jwt.html).
Создайте `trino-jwt.env` вне репозитория и укажите действующий токен,
выданный для этого координатора. Вставьте только сам токен, без префикса
`Bearer`. `TRINO_USER` — имя пользователя после сопоставления в Trino.

```dotenv
TRINO_HOST=trino-jwt.example.com
TRINO_PORT=443
TRINO_HTTP_SCHEME=https
TRINO_USER=analyst
TRINO_AUTH_MODE=jwt
TRINO_JWT_TOKEN=replace_with_access_token
TRINO_ACCESS_MODE=read-only
# TRINO_CA_BUNDLE=/absolute/path/to/trino-server-ca.pem
```

Для mTLS используйте HTTPS-координатор с
[настроенным входом по клиентскому сертификату](https://trino.io/docs/current/security/certificate.html).
Создайте `trino-mtls.env`. Укажите отдельные PEM-файлы клиентского сертификата
и соответствующего незашифрованного ключа. Координатор должен доверять CA
клиентского сертификата и сопоставлять его с указанным `TRINO_USER`.

```dotenv
TRINO_HOST=trino-mtls.example.com
TRINO_PORT=443
TRINO_HTTP_SCHEME=https
TRINO_USER=analyst
TRINO_AUTH_MODE=certificate
TRINO_CLIENT_CERT=/absolute/path/to/client-cert.pem
TRINO_CLIENT_KEY=/absolute/path/to/client-key.pem
TRINO_ACCESS_MODE=read-only
# TRINO_CA_BUNDLE=/absolute/path/to/trino-server-ca.pem
```

В обоих профилях `TRINO_CA_BUNDLE` нужен, если стандартный набор CA
не доверяет сертификату **координатора**. Это отдельная настройка
от доверия координатора к клиентскому сертификату. Храните JWT и приватный
ключ в файлах с доступом только для вашего пользователя.

Добавьте нужный профиль или оба в
[конфигурацию Codex](https://learn.chatgpt.com/docs/extend/mcp?surface=cli#configure-with-configtoml)
(`~/.codex/config.toml`). Подставьте абсолютные пути к установленному серверу
и файлам профилей.

```toml
[mcp_servers.trino-jwt]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-jwt.env"]

[mcp_servers.trino-mtls]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-mtls.env"]
```

Перезапустите Codex и вызовите `query` на выбранном профиле:

```json
{"sql":"SELECT current_user, version()"}
```

Проверьте, что `current_user` совпадает с ожидаемым пользователем Trino.
`get_capabilities` проверяет запуск MCP-сервера без подключения к Trino.
Для замены истёкшего JWT получите новый токен, обновите файл и перезапустите
Codex: профиль JWT использует токен из настроек процесса.
См. [результаты проверки на Trino 484](evidence/codex-pypi-020-jwt-mtls-trino-484.json).

## Подключите OAuth2

Используйте HTTPS-координатор Trino с
[настроенным OAuth2](https://trino.io/docs/current/security/oauth2.html) и
потоком authorization code. Создайте `trino-oauth.env` вне репозитория.
Укажите хост, порт и имя пользователя Trino после сопоставления учётной записи
провайдера. Строка `TRINO_CA_BUNDLE` нужна, если CA координатора не входит в
стандартный набор доверенных CA.

```dotenv
TRINO_HOST=trino.example.com
TRINO_PORT=443
TRINO_USER=analyst
TRINO_HTTP_SCHEME=https
TRINO_AUTH_MODE=oauth2
TRINO_OAUTH2_OPEN_BROWSER=true
TRINO_ACCESS_MODE=read-only
# TRINO_CA_BUNDLE=/absolute/path/to/ca-bundle.pem
```

Добавьте профиль в [конфигурацию Codex](https://learn.chatgpt.com/docs/extend/mcp?surface=cli#configure-with-configtoml)
(`~/.codex/config.toml`). Подставьте абсолютные пути к установленному
`just-another-mcp-trino` и файлу профиля.

```toml
[mcp_servers.trino-oauth]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-oauth.env"]
tool_timeout_sec = 150
```

Перезапустите Codex. При первом SQL-запросе, который требует входа, сервер
откроет браузер на той же машине. Это вход в Trino; `codex mcp login`
для этого профиля не нужен. Если входу нужно больше времени, увеличьте
`TRINO_REQUEST_TIMEOUT_SECONDS` и
`TRINO_QUERY_TIMEOUT_SECONDS` в профиле. Установите `tool_timeout_sec`
в Codex больше этих значений.

### Выполните два запроса с одним входом

1. Вызовите `open_session` на `trino-oauth` с
   `{"catalog":"system","schema":"runtime"}`. Сохраните `session_id`.
2. Вызовите `execute` с аргументами ниже. Подставьте ID сессии, войдите в
   браузере и дождитесь результата. `current_user` должен совпасть
   с именем пользователя Trino.

   ```json
   {"sql":"SELECT current_user, version()","session_id":"<session_id>"}
   ```

3. Вызовите `execute` ещё раз с тем же ID. Пока токен действителен, второй
   запрос в этой сессии использует тот же вход.

   ```json
   {"sql":"SELECT current_user, current_schema","session_id":"<session_id>"}
   ```

4. Вызовите `close_session` с `{"session_id":"<session_id>"}`. Ожидается
   `{"closed":true}`.

Передавайте ID именно в `execute`: `query` не принимает `session_id`.
В [локальном прогоне](evidence/codex-pypi-020-auth-trino-484.json) два отдельных
вызова `query` запросили вход дважды, а два чтения в одной управляемой сессии
потребовали одного входа. Если убрать `TRINO_OAUTH2_OPEN_BROWSER=true`, свежий
профиль без токена вернёт сообщение о необходимости входа.

## Подключите Kerberos или GSSAPI

Используйте HTTPS-координатор Trino с
[настроенным Kerberos](https://trino.io/docs/current/security/kerberos.html)
и нативную библиотеку Kerberos/GSSAPI на машине, где работает Codex.
Установите extras версии 0.2.0 в отдельное окружение, чтобы сохранить
обычную установку сервера для других профилей:

```sh
auth_venv="$HOME/.local/share/just-another-mcp-trino/codex-negotiate-0.2.0"
mkdir -p "$(dirname "$auth_venv")"
uv venv --python 3.13 "$auth_venv"
uv pip install --python "$auth_venv/bin/python" \
  'just-another-mcp-trino[kerberos,gssapi]==0.2.0'
printf '%s\n' "$auth_venv/bin/just-another-mcp-trino"
```

Укажите путь к конфигурации realm и получите билет в отдельный FILE-кеш,
доступный процессу Codex. Подставьте свои абсолютные пути и principal:

```sh
umask 077
export KRB5_CONFIG=/absolute/path/to/krb5.conf
export KRB5CCNAME=FILE:/absolute/path/to/krb5-cache
kinit analyst@EXAMPLE.COM
klist
```

Создайте `trino-kerberos.env`. Укажите DNS-имя координатора, которое
соответствует TLS-сертификату и имени сервиса Kerberos (обычно
`HTTP/<hostname>@<REALM>`). `TRINO_USER` — сопоставленное имя пользователя
Trino; `TRINO_KERBEROS_PRINCIPAL` — principal полученного билета.

```dotenv
TRINO_HOST=trino.example.com
TRINO_PORT=443
TRINO_USER=analyst
TRINO_HTTP_SCHEME=https
TRINO_AUTH_MODE=kerberos
TRINO_KERBEROS_PRINCIPAL=analyst@EXAMPLE.COM
TRINO_ACCESS_MODE=read-only
# TRINO_CA_BUNDLE=/absolute/path/to/ca-bundle.pem
```

Для GSSAPI скопируйте файл в `trino-gssapi.env` и замените
`TRINO_AUTH_MODE=kerberos` на `TRINO_AUTH_MODE=gssapi`. В Codex добавьте нужный
профиль или оба. Подставьте путь к исполняемому файлу из отдельного окружения,
а в `env` — те же пути, с которыми запускали `kinit`.

```toml
[mcp_servers.trino-kerberos]
command = "/absolute/path/to/codex-negotiate-0.2.0/bin/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-kerberos.env"]
env = { KRB5_CONFIG = "/absolute/path/to/krb5.conf", KRB5CCNAME = "FILE:/absolute/path/to/krb5-cache" }

[mcp_servers.trino-gssapi]
command = "/absolute/path/to/codex-negotiate-0.2.0/bin/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-gssapi.env"]
env = { KRB5_CONFIG = "/absolute/path/to/krb5.conf", KRB5CCNAME = "FILE:/absolute/path/to/krb5-cache" }
```

Перезапустите Codex и вызовите `query` с
`{"sql":"SELECT current_user, version()"}` на выбранном профиле.
`get_capabilities` проверяет запуск сервера, но для проверки билета нужен
SQL-запрос. Если кеш пуст или билет истёк, повторите `kinit` с тем же
`KRB5CCNAME`. См. [другие настройки сервиса Kerberos](configuration.md#способ-входа-и-доверие-tls).

## Запись через отдельное подключение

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
