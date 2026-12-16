# Disposable Trino для integration tests

`scripts/local_trino.py` запускает отдельный Trino 484 с TPCH и writable Memory.
Он генерирует собственные Basic credentials, self-signed CA, имя контейнера и
namespace `mcp_compat_<random>`. SQL доступен только на случайном loopback HTTPS
порту. Проверка TLS включена; без пароля и с неверным паролем SQL получает 401.
Скрипт не читает `.env` или настройки внешней БД.

Нужны Docker с локальным Unix socket, Python окружение проекта (`uv sync`),
`openssl` и `htpasswd` с bcrypt (`apache2-utils` в Debian/Ubuntu). Compose не нужен.
Docker context не переключается. Перед первым запуском загрузите закреплённый
образ в нужный daemon:

```sh
docker --host unix:///var/run/docker.sock pull trinodb/trino:484
uv run python scripts/local_trino.py --docker-host unix:///var/run/docker.sock up
uv run python scripts/local_trino.py check
uv run python scripts/local_trino.py smoke
uv run python scripts/local_trino.py down
```

В Colima используйте Unix socket своего отдельного профиля, например
`unix://$HOME/.colima/mcp-trino-compare/docker.sock`, вместо `/var/run/docker.sock`.
Указывать следует уже запущенный профиль. Скрипт использует свой пустой Docker
client config, поэтому не меняет global config и не требует credential helper
при запуске уже загруженного public image. Образ запускается с `--pull=never`;
координатор обязан вернуть версию `484`.

Runtime по умолчанию: `.local/compatibility-trino/` относительно checkout, уже
исключённый `.gitignore`. Для второго экземпляра задайте `--runtime-dir` перед
командой. `up --port 18444` задаёт фиксированный локальный порт, `0` выбирает
свободный. Runtime имеет права 0700, файл состояния с паролем — 0600. Не публикуйте
runtime, certificate private key или state.json. Отчёт `smoke-*.json` и stdout
содержат только результаты с синтетическими данными, query IDs и коды ошибок.
При ошибке запуска state сохраняется: исправьте причину или выполните `down`.

`smoke` проверяет CREATE/INSERT/SELECT/DROP, отдельно UPDATE/DELETE/MERGE,
`CALL system.runtime.kill_query` над собственным активным TPCH запросом,
чтение в транзакции с commit/rollback и реальное поведение записи Memory в
транзакции. Неподдерживаемая connector операция фиксируется как `not-available`
с исходным кодом, а неожиданная ошибка завершает команду ненулевым кодом.
Это probe драйвера и fixture, не доказательство поддержки новых MCP tools.

Каждый smoke создаёт свежую схему; удаляет свои таблицы и схему и проверяет её
отсутствие. Для незавершённых транзакций выполняет rollback, без implicit commit.
`down` сверяет label и loopback publication, удаляет только свой контейнер и
runtime. После `down` повторный `up` получает новые credentials и namespace.
Память контейнера ограничена 1536 MiB, heap 768 MiB; данные Memory не переживают
удаление контейнера. Другие контейнеры, volumes и Docker contexts не затрагиваются.
