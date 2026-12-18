# Установка и первый запрос к Trino

Руководство для версии 0.2.0: подключим локальный MCP-сервер к Trino по HTTPS
с логином и паролем, проверим чтение и отдельно покажем, как разрешить запись.
Нужны [uv](https://docs.astral.sh/uv/getting-started/installation/) и
CPython 3.11–3.14. Команды рассчитаны на macOS и Linux.

## Установить сервер

### Из PyPI

Установите [пакет с PyPI](https://pypi.org/project/just-another-mcp-trino/0.2.0/)
в изолированное окружение через [uv tool](https://docs.astral.sh/uv/guides/tools/):

```sh
uv tool install --python 3.13 'just-another-mcp-trino==0.2.0'
server="$(uv tool dir --bin)/just-another-mcp-trino"
"$server" --version
```

Значение `server` — абсолютный путь к исполняемому файлу для MCP-клиента.
Если у вас уже есть активное виртуальное окружение, можно установить пакет
в него командой `python -m pip install 'just-another-mcp-trino==0.2.0'`.

### Из релиза на GitHub

Скачайте wheel из [релиза v0.2.0](https://github.com/wa-pis/just-another-mcp-trino/releases/tag/v0.2.0).
В каталоге со скачанным файлом выполните:

```sh
trino_venv="$HOME/.local/share/just-another-mcp-trino/venv"
uv venv --python 3.13 "$trino_venv"
uv pip install --python "$trino_venv/bin/python" ./just_another_mcp_trino-0.2.0-py3-none-any.whl
"$trino_venv/bin/just-another-mcp-trino" --version
```

Из того же релиза можно скачать sdist (`just_another_mcp_trino-0.2.0.tar.gz`)
и передать его вместо wheel. Для MCP-клиента используйте абсолютный путь к
исполняемому файлу из созданного окружения. Клонировать репозиторий не нужно.

### Из исходников на GitHub

[Репозиторий на GitHub](https://github.com/wa-pis/just-another-mcp-trino) можно
клонировать по HTTPS без авторизации:

```sh
git clone --branch v0.2.0 https://github.com/wa-pis/just-another-mcp-trino.git
cd just-another-mcp-trino
uv sync --locked --no-default-groups
.venv/bin/just-another-mcp-trino --version
```

Тег `v0.2.0` фиксирует версию исходников, `uv.lock` — версии зависимостей.
Последняя команда выводит версию сервера без обращения к Trino. Для настройки
MCP-клиента понадобится абсолютный путь к `.venv/bin/just-another-mcp-trino`.

## Сохранить настройки Trino

Создайте файл настроек отдельно от проекта. Команда оставит уже существующий
файл без изменений:

```sh
trino_config="$HOME/.config/just-another-mcp-trino"
(
  umask 077
  mkdir -p "$trino_config"
  if [ ! -e "$trino_config/trino.env" ]; then
    cat > "$trino_config/trino.env" <<'ENV'
TRINO_HOST=trino.example.com
TRINO_USER=your_username
TRINO_PASSWORD=replace_with_password
TRINO_ACCESS_MODE=read-only
ENV
  fi
)
```

Откройте `~/.config/just-another-mcp-trino/trino.env` в редакторе и замените
адрес, имя пользователя и пароль на свои. Храните этот файл вне Git.

`TRINO_HOST` — имя хоста без `https://`, порта и пути. По умолчанию используется
HTTPS на порту 443. Для другого порта задайте `TRINO_PORT`; для сертификата от
частного CA укажите абсолютный путь к PEM в `TRINO_CA_BUNDLE`. Если логин Basic
отличается от имени пользователя SQL, задайте `TRINO_AUTH_USER` отдельно.
Настройки окружения процесса имеют приоритет над файлом. Остальные параметры
и способы входа описаны в [справочнике подключения](configuration.md).

## Подключить MCP-клиент

В обоих примерах замените `command` на абсолютный путь из выбранного способа
установки, а второй аргумент — на абсолютный путь к вашему `trino.env`.
Файл загружается только с `--env-file`. Аргументы передаются отдельно, поэтому
пути с пробелами не нужно экранировать дополнительно.

В [Codex](https://developers.openai.com/codex/mcp/) добавьте в
`~/.codex/config.toml`:

```toml
[mcp_servers.trino]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino.env"]
```

В [Claude Desktop](https://py.sdk.modelcontextprotocol.io/get-started/real-host/#claude-desktop)
добавьте запись `trino` в `mcpServers` файла `claude_desktop_config.json` и
перезапустите клиент:

```json
{
  "mcpServers": {
    "trino": {
      "command": "/absolute/path/to/just-another-mcp-trino",
      "args": ["--env-file", "/absolute/path/to/trino.env"]
    }
  }
}
```

Сервер общается с клиентом по stdio. При ручном запуске без `--version`
он ожидает сообщений на stdin; отдельного HTTP-адреса для MCP-клиента нет.

## Проверить режим и доступ

1. Вызовите `get_capabilities` с `{}`. В `structuredContent.access_mode`
   ожидается `read-only`. `tested_trino_version` показывает версию стенда, на
   котором проверяли сервер. Для этого вызова и `tools/list` доступ к Trino не нужен.
2. Вызовите `execute` с аргументами ниже. Он отправит SQL в Trino, так что
   успешный ответ проверяет сеть и вход. `current_catalog` и `current_schema`
   могут быть `null`, если начальный контекст не задан.

```json
{"sql":"SELECT current_user, current_catalog, current_schema","max_rows":1}
```

Далее используйте `list_catalogs`, `list_schemas` и `list_tables`, чтобы найти
доступные объекты. Trino отдельно проверяет права на чтение каждой таблицы.

## Инструменты и результаты

| Инструмент | Для чего нужен |
| --- | --- |
| `list_catalogs()`, `list_schemas(catalog)` | Найти каталоги и схемы. |
| `list_tables(catalog, schema)`, `describe_table(catalog, schema, table)` | Посмотреть таблицы, представления и типы колонок. |
| `query(sql, max_rows?)`, `explain(sql)` | Выполнить один запрос чтения или получить план без выполнения запроса. |
| `execute(sql, parameters?, session_id?, max_rows?)` | Выполнить один оператор в текущем режиме доступа. |
| `open_session(catalog?, schema?, timezone?, session_properties?)`, `close_session(session_id)` | Открыть и закрыть управляемую сессию. |
| `get_capabilities()` | Проверить режим, ограничения и проверенные версии. |

В `structuredContent.columns` указаны имена и типы колонок Trino,
а в `rows` — значения по позициям. Например, этот вызов `query`
проверяет точность `timestamp(12)`:

```json
{"sql": "SELECT TIMESTAMP '2024-01-02 03:04:05.123456789012' AS precise"}
```

В ответе `rows = [["2024-01-02T03:04:05.123456789012"]]`. Если `truncated`
равен `true`, ответ содержит только часть строк. Подробнее:
[типы и JSON-представления](result-codecs.md),
[поля и ошибки `execute`](mcp-execution.md).

## Разрешить запись

В тестовом профиле задайте `TRINO_ACCESS_MODE=full`, перезапустите MCP-клиент
и проверьте `access_mode` через `get_capabilities`. Запись, DDL, `CALL` и
транзакционные команды выполняются через `execute`. `query` и `explain`
сохраняют политику чтения. Фактические права определяет пользователь Trino,
а доступные операции — коннектор. Для транзакций сохраните один `session_id`
между `START TRANSACTION` и `COMMIT` либо `ROLLBACK`.

Первую запись попробуйте на [одноразовом локальном Trino](local-trino.md).
См. [первую запись и настройку отдельного подключения Codex](codex.md)
и [справочник по сессиям](mcp-sessions.md).

## Если что-то пошло не так

| Симптом | Что проверить |
| --- | --- |
| Сервер не появился в клиенте | Проверьте абсолютные пути в `command` и `args`. Запустите тот же исполняемый файл с `--version`. Ошибки запуска и конфигурации смотрите в журнале клиента. |
| Инструменты доступны, но первый SQL возвращает `TRINO_CONNECTION_ERROR` | Проверьте адрес, порт, доступ к сети Trino и VPN. `get_capabilities` не открывает сетевое соединение. |
| `TRINO_TLS_ERROR` | Проверьте, что сертификат выдан на имя из `TRINO_HOST`, и укажите доверенный CA в `TRINO_CA_BUNDLE`, если он нужен. |
| `TRINO_AUTHENTICATION_ERROR` или HTTP 401 | Проверьте логин Basic, пароль и возможное переопределение настроек окружением. Если используется `TRINO_AUTH_USER`, пароль должен соответствовать ему. |
| Вход прошёл, но Trino отклоняет запрос к таблице | Проверьте права пользователя на каталог, схему, таблицу или процедуру. Смотрите нативное имя ошибки и `query_id` в ответе `execute`. |
| `outcome: "outcome_unknown"` после записи или COMMIT | Проверьте итог в Trino по `query_id`, если он известен, и независимым чтением. Пока итог неизвестен, повтор запроса может продублировать изменение. |

Подробнее: [результаты и ошибки `execute`](mcp-execution.md),
[миграция с 0.1.1](migration.md), [проверенные версии и ограничения](compatibility-matrix.md).
