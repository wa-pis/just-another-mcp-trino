# Прогресс реализации

## 2026-12-16 — foundation, задачи 1.1–1.4

База: main `b760250` (план), пакет 0.1.1 с temporal fix `dace483`.
Ветка: `codex/full-trino-compatibility`. Отдельный checkout прикреплён к чату:
`/Users/agrudin/.codex/worktrees/full-trino-compatibility/just-another-mcp-trino`.
Новых MCP tools и full mode на этом этапе ещё нет; существующий read-only default
и точные temporal values сохранены.

### 1.1 — матрица

[Матрица](../../../docs/compatibility-matrix.md) содержит 52 requirement rows
семи specs, 15 type-case families, источники Trino 484/driver и отдельные статусы
Python 3.11–3.14. У каждой requirement row есть конкретный acceptance plan и
связанные tasks. Проверены уникальность всех 52 IDs, 15 type IDs, локальные ссылки
и отсутствие trailing whitespace. Непроверенные версии Python, внешние auth
providers, будущие API и декодирование не получили ложных verified статусов.

### 1.2 — wire/MCP contract и выбор adapter

Добавлены reusable `tests/support/wire.py` и `tests/support/mcp.py`:
реальные HTTP requests официального driver, paged results, update counts,
response headers, Trino errors, disconnect и stdio MCP. Старые end-to-end тесты
не переписаны. Helper очищает внешние TRINO_* и фиксирует endpoint локального fixture.

[Protocol inventory](../../../docs/protocol-compatibility.md) сопоставляет
Trino 484 и установленный driver 0.341.0. Обновление не закрывает SQL PATH gap:
в текущем релизе и проверенном master его нет. Выбран небольшой connection-scoped
`SqlPathSession` через публичный `connect(http_session=...)`; нет private/global
monkeypatch. Wire checks проверяют PATH capability, сохранение/очистку path,
изоляцию, ошибки и redirects. Adapter ещё не включён в основную connection factory
(это 4.3); для supplied HTTP session потребуется явно настроить verify.

Обнаружены конкретные дальнейшие gaps: PARAMETRIC_INTERVAL negotiation до точных
interval codecs (2.1), VARIANT capabilities (2.4), Original-Roles (4.3/5.1), stale
prepared header при новом cursor после DEALLOCATE (4.4), raw SQL START TRANSACTION
не меняет driver transaction ID (4.5). Публичные start_transaction/commit/rollback
проверены отдельно. Ошибки не скрыты и не ослаблены ради прохождения suite.

### 1.3 — disposable local Trino

[Utility и инструкции](../../../docs/local-trino.md): Docker без Compose,
TPCH + Memory, HTTPS/Basic, свой runtime/CA/password и случайный namespace,
проверка ownership label и loopback publication, ограниченная память и cleanup.
Скрипт не читает `.env` или настройки пользовательской БД. Runtime исключён Git.

Live: `trinodb/trino:484`, image ID
`sha256:0d22d9d4333a49dbb3194118d9a14e6726ed90f7eb76afdfe883df90a8b6ece1`,
CPython 3.13.14, driver 0.341.0, локальный Colima profile `mcp-trino-compare`.
Для Docker использован явный Unix socket; context остался
`colima-pg17-three-servers` до и после. Существующий read-only контейнер
`just-another-mcp-trino-local` остался healthy.

Выполнены `up → check → smoke → down → up → smoke → down`. Второй запуск получил
новый namespace; оба smoke успешны, оба контейнера и runtime удалены.
Правильный Basic + trusted CA выполняет SQL; SQL без auth и с неверным паролем
возвращает 401. Это не доказательство live auth mode none.
Дополнительные 9 unit cases отклоняют удалённый Docker host, изменённый state,
чужой label и публикацию на 0.0.0.0 до опасного действия.

### 1.4 — прямой driver corpus

[Полный обезличенный JSON](../../../docs/evidence/foundation-trino-484.json)
содержит 13 cases первого успешного прогона и итог повторного запуска:

- CREATE SCHEMA/TABLE, INSERT двух строк, SELECT с точными значениями/типами,
  DROP TABLE и проверка отсутствия объекта — `verified-live`.
- INSERT вернул одну result row `[2]` и отдельный update_count=2;
  DDL вернул пустые rows и nullable count. Это пока поведение driver, не MCP API.
- UPDATE/DELETE/MERGE — native `NOT_SUPPORTED` (13), seed остался прежним.
- CALL `system.runtime.kill_query` с bound parameters завершил только собственный
  активный TPCH запрос: RUNNING → FAILED, сама процедура успешна.
- Memory read transaction: start → SELECT → commit и start → SELECT → rollback,
  получен transaction ID, состояние очищено после подтверждения.
- INSERT в Memory transaction — `AUTOCOMMIT_WRITE_CONFLICT` (25);
  rollback подтверждён, seed не изменился. Успешная transactional запись с
  откатом изменений не заявляется.
- Пять принадлежащих прогону таблиц и схема удалены; отсутствие схемы проверено.

Первый exploratory smoke выявил ошибку самого fixture: имя таблицы `delete`
оказалось reserved word. Исправлено на `dml_delete`, после этого corpus целиком
прошёл дважды; исходная syntax error не выдана за connector limitation.

### Проверки checkpoint

Исходные 152 теста и регрессии 0.1.1 повторены в worktree: **152 passed / 3.28 s**.
Итоговый `.venv/bin/pytest -q`: **184 passed / 3.25 s** (152 исходных + 23 protocol
+ 9 fixture guards). Исправлена pytest import path для запуска через entrypoint,
который указан в README; `python -m pytest` также работает.

- `.venv/bin/ruff check . --no-cache` — pass.
- `.venv/bin/ruff format --check . --no-cache` — 40 files already formatted.
- `.venv/bin/mypy src --cache-dir /tmp/just-another-mcp-trino-mypy-cache` —
  success, 9 source files.
- `openspec validate enable-full-trino-compatibility --strict --no-interactive --json` —
  valid=true, issues=[].
- `git diff --check` — pass. Git scope проверен: .env, CA/private key, state.json,
  .local и runtime не включены; evidence содержит только синтетические данные.

### Следующий запуск

Выполнены 4 из 37 задач. Следующая готовая задача — 2.1 (scalar codecs),
включая interval precision/capability; затем 2.2–2.4 для сложных и opaque значений.
Нужно повторно использовать этот worktree и branch; локальный Docker daemon
активен, образ 484 кеширован. Новый writable fixture поднимать скриптом, не брать
credentials внешней БД. Текущих blockers нет. OAuth/Kerberos live-среды пока
отсутствуют; их contract checks не требуют выдуманного внешнего live-успеха.

## 2026-12-16 — scalar precision и рекурсивные результаты, задачи 2.1–2.2

Входной checkpoint — `9f73c91`; повторно использованы существующие branch и
прикреплённый worktree. Перед работой прочитаны config, apply instructions,
proposal/design, все семь specs, tasks и automation. Чужих изменений и
конкурирующего этапа не было.

### 2.1 — точность скаляров и протокольная negotiation

В production connection factory включён отдельный `ResultSession` на каждый
вызов: добавляет только `PARAMETRIC_INTERVAL` на statement endpoints своего
coordinator. Официальный driver остаётся ответственным за auth, TLS и polling;
legacy/raw mode сохраняется. Verify/CA явно копируется в публичный HTTP session,
поскольку driver не применяет connect(verify=...) к supplied session. HTTP session
освобождается и при ошибке создания/закрытия driver connection; retries не добавлены.
SQL PATH adapter пока отдельный, его интеграция остаётся задачей 4.3. При этой
интеграции нужно сохранить и interval capability.

20 interval wire cases покрывают флаг off/on, scalar и nested precision, знак,
NULL, page requests, ошибки без повторного submission, scope/redirect и IPv6 zone
`%en0` / `%25en0` (отдельный interface остаётся за пределами origin). Stock driver
без флага возвращает millisecond-rounded legacy interval; расширение сохраняет
все 12 цифр и qualifier metadata. Ещё 4 connection setup cases проверяют отдельные
HTTP sessions, default/private CA verify и cleanup при ошибках connect/close.

Live corpus обнаружил отдельную потерю точности **до получения результата**:
SQLGlot превращал `DECIMAL '999999999999999999999999999999.99999999'` в
CAST с default scale=0. Read-only guard теперь выполняет прежние AST-проверки,
затем возвращает исходный span по public tokenizer offsets без SQL regeneration.
Удаляются только наружные comments и trailing delimiters. Проверки запрета
записи, batch, state changes и passthrough сохранены; 7 новых precision cases
включают фактический HTTP/MCP submission неизменённого DECIMAL literal.

Неподдерживаемый SQLGlot синтаксис остаётся fail-closed, включая некоторые явные
CAST к новым parametric interval types. Nullable interval проверен через
IF(false, literal, NULL), а не через обход policy. Общий native SQL относится к 3.2.
Параметризованные interval result types уже проходят через существующий raw
converter, включая nested children; values.py менять не потребовалось.

### 2.2 — ARRAY/ROW

[Recursive evidence](../../../docs/evidence/recursive-trino-484.json):
5 SELECT-only live cases через настоящий MCP stdio и отдельный raw driver reference,
31 applicable checks — pass. Проверены quoted/duplicate ROW fields (в том числе
comma/parentheses/escaped quote), unnamed ROW, порядок и глубина ARRAY, empty/NULL
контейнеры и дети, timestamp(12) у верхней границы, отрицательная DATE, binary
empty/null. qdigest внутри ARRAY(ROW) сравнивается как точный raw coordinator
base64 рядом с VARBINARY/timestamp; семантический sketch decoder не заявляется.
Два новых wire/MCP cases подтверждают те же границы с несколькими строками,
включая synthetic unknown connector leaf. Исходный рекурсивный codec прошёл эти
проверки без изменения реализации.

Воспроизведение: `scripts/local_trino.py up` с локальным Unix Docker socket,
затем `scripts/trino_scalar_smoke.py` и `scripts/trino_recursive_smoke.py` через
`.venv/bin/python`, после чего `scripts/local_trino.py down`. Только generated
fixture state; `.env` внешней БД не читается. Политика тестов — SELECT-only,
HTTPS с private CA verification и собственный Basic user; credentials и runtime
не входят в evidence. Успех не распространяется на spooled-storage equivalence,
внешние OAuth/Kerberos providers, все MAP keys или NUMBER/VARIANT.

### Итоговые acceptance checks этого checkpoint

[Scalar evidence](../../../docs/evidence/scalar-trino-484.json) и
[воспроизведение](../../../docs/scalar-compatibility.md): **30/30 MCP calls**,
15 групп × 2 settings profiles, **300 scalar values**. Это число вызовов MCP,
не всех SQL/HTTP requests fixture. Прямой stock-driver interval reference
проверен отдельно и подтверждает потерю precision/qualifier без capability.

Подтверждены BOOLEAN и границы всех integer размеров, точный BIGINT >2^53,
REAL/DOUBLE finite/±0/NaN/±Infinity, DECIMAL p=1/18/19/38 со scale=0/8/38 и знаком,
CHAR padding, пустой/Unicode/date-like VARCHAR, JSON text, binary empty/00ff,
UUID и IPv4/IPv6. DATE включает отрицательный/нулевой/расширенный год; time и
оба timestamp семейства — зоны и верхние границы. Дополнительный sweep
**P=0..12 для всех четырёх TIME/TIMESTAMP семейств** (52 значения на profile)
сравнивает независимое ожидаемое SQL CAST округление через Decimal ROUND_HALF_UP.
Интервалы покрывают все qualifiers YEAR/MONTH/DAY/HOUR/MINUTE/SECOND, отрицательные
и picosecond значения, соответствующие declared types и nullable результаты.
Для всех live cases проверены exact JSON kinds/values/types и отсутствие truncation
при обоих profiles. Два новых scalar wire/MCP cases отдельно проверяют 38 колонок
и typed NULL без внешнего coordinator.

- `.venv/bin/pytest -q` — **219 passed / 5.00 s** (все 184 предыдущих + 35 новых).
- `.venv/bin/ruff check . --no-cache` — pass.
- `.venv/bin/ruff format --check . --no-cache` — 49 files already formatted.
- `.venv/bin/mypy src --cache-dir /tmp/just-another-mcp-trino-mypy-cache` —
  success, 9 source files.
- Новые corpus scripts прошли live acceptance; `.env`, generated state, CA и
  credentials не включены в отчёты. Runtime и свой контейнер удалены через `down`.
- `openspec validate enable-full-trino-compatibility --strict --no-interactive --json` —
  valid=true, issues=[]. `git diff --check` и локальные Markdown links — pass.
- Docker context остался `colima-pg17-three-servers`; исходный read-only Trino
  остался healthy, disposable контейнер отсутствует.
- Матрица и [codec contract](../../../docs/result-codecs.md) обновлены с отдельными
  границами live, contract, stock-driver limitation и оставшихся gaps.

После проверки отмечены 2.1 и 2.2: **6/37 завершено, 31 осталось**. Следующая
готовая задача — 2.3 (scalar/composite MAP keys и tagged raw при необратимом wire),
затем 2.4 и 2.5. Внешние auth providers по-прежнему не проверены live; это не
blocker для следующих codec задач. Текущих blockers нет. Пакет остаётся в feature
branch; новый full API, session lifecycle и финальная поставка ещё не завершены.

## 2026-12-16 — MAP и opaque/NUMBER/VARIANT, задачи 2.3–2.4

Входной checkpoint — `cf652c5`; повторно использованы существующие branch и
прикреплённый worktree. Прочитаны config, apply instructions, proposal/design,
все семь specs, tasks и automation. Чужих изменений и конкурирующего этапа не
было. Существующие шесть read-tools, read-only default, TLS verification,
max_attempts=1 и temporal precision 0.1.1 сохранены. Full mode пока не добавлен.

### 2.3 — типизированные MAP keys и фактические wire collisions

Parser известных ARRAY/MAP/ROW теперь сохраняет exact declared child type
вместе с деревом типов. Boolean/integer/real/double ключи остаются JSON-типами,
DECIMAL/NUMBER/temporal — точными строками, binary — прежним base64 wrapper.
Timestamp(12) и interval(12) ключи, отличающиеся на 1 ps, не сливаются.
MAP со строковыми ключами остаётся объектом; остальные — entries.

Прямой raw HTTP probe подтвердил, что Trino 484 MapEncoder пишет ключи через
Java Object.toString(), без обратимого структурного формата. ARRAY из одной
строки `a, b` и ARRAY из двух строк `a`, `b` дают одинаковое поле `[a, b]`.
Также доказаны ROW, MAP и VARIANT collisions: coordinator cardinality=2,
в raw JSON два одинаковых field names, обычный json.loads оставляет одну запись.
Все composite/opaque keys теперь явно tagged raw с trino_type,
encoding=trino-object-value-to-string и исходным текстом. Неоднозначный текст
не выдаётся за восстановленную структуру.

Новый response hook на успешных statement endpoints своего coordinator
обнаруживает duplicate JSON names до разбора driver. Представление с потерей
entries отклоняется с representation error, доступным query ID/типом и без
raw cell. Client сохраняет redaction/cleanup и добавляет уже доступный query ID
при локальной ошибке codec. Обычные response bytes и HTTP error handling
остаются прежними; JSON column text не разбирается как вложенный wire object.

[MAP evidence](../../../docs/evidence/map-trino-484.json): **92/92 MCP calls**,
46 cases × standard/bounded profiles, **70 value results + 22 expected errors**.
Отдельно **14 raw probes**: 8 exact representations, 4 actual collisions,
2 native limitations. Corpus охватывает все доступные scalar keys,
Geometry/SphericalGeography/BingTile/color/JSON/NUMBER, ARRAY/ROW/MAP/VARIANT raw
keys, nested MAP, NULL/empty и native noncomparable/indeterminate key errors.
P4 constructor CAST отклоняется текущим read guard, но actual native key
noncomparability подтверждена raw probe и дополнительным MCP SELECT seeded
P4 column в O-live. Grammar gap относится к 3.2, не к отсутствию типа.

Шесть новых wire/MCP cases проверяют 14 MAP columns и тот же набор SQL NULL,
а также first/late nested/top collisions, query ID, MCP isError и один POST.
26 отдельных guard/codec cases проверяют escaped duplicate names, privacy,
точное nested type spelling, temporal-looking ROW field names и новые
encoding boundaries ниже. Прежние opaque-adjacent codec tests не ослаблены.

### Найденный review gap — inline/spooled обход guard

Независимый read-only review воспроизвёл silent MAP entry loss внутри inline
base64 segment: официальный driver по умолчанию объявлял json+zstd/json+lz4/json,
а hook видел только внешний JSON envelope. Это реальная причина временно
ограничить текущий codec checkpoint direct JSON, пока task 5.5 не проверит
каждый segment payload до его json.loads.

Фабрика явно задаёт encoding=None; ResultSession дополнительно убирает
X-Trino-Query-Data-Encoding на своих statement requests. В driver 0.341.0 None
сам по себе может снова объявить доступную часть codecs, когда optional codec
отсутствует. Неожиданный data object с segmented encoding теперь даёт явную
representation error до driver decode или storage fetch. Семь новых регрессий
проверяют header suppression и inline/spooled × json/json+lz4/json+zstd,
query ID, isError, один submission и отсутствие storage/ack requests.
Спулинг не выдан за verified и не заменён незаметным повтором SQL.
После этого изменения MAP live corpus повторён целиком: 92/92 и 14/14.

### 2.4 — доступные opaque, NUMBER и VARIANT

[Opaque evidence](../../../docs/evidence/opaque-trino-484.json) и
[representation registry](../../../docs/opaque-compatibility.md):
**20/20 MCP SELECT cases, 156/156 checks**, 17 value results и 3 native errors,
каждый с отдельным official-driver reference. Trino 484, driver 0.341.0,
CPython 3.13.14; HTTPS+Basic, CA verification, 10 rows/8192 bytes,
query/request 20/5 s. Все value results без truncation.

Подтверждены все 12 перечисленных sketch/spatial/plugin вариантов:
HyperLogLog, P4HyperLogLog, qdigest(bigint/real/double), tdigest, SetDigest,
Geometry, SphericalGeography, BingTile, KdbTree и color. Обычные opaque values
сохраняют raw base64/WKT/JSON/text контракт 0.1.1 и declared column.type;
encoding документирован, semantic decoder не заявляется. P4 binary reference
использует поддерживаемый P4 → HyperLogLog → VARBINARY, поскольку прямой
P4 → VARBINARY native cast недоступен. Неизвестный synthetic leaf не отключает
известные binary/temporal siblings; внешние модули не сертифицированы.

NUMBER остаётся точной coordinator строкой: ±50 значащих цифр, 200 digits,
координаторское HALF_UP до 200 при 201-й цифре, trailing-zero normalization,
ноль, +Infinity/-Infinity/NaN/SQL NULL. Нормализованный scale Trino 484 —
[-16384,16383]; unit-coefficient boundaries 1e16384/1e-16383 успешны,
соседние 1e16385/1e-16384 дают native INVALID_LITERAL (59) через driver и MCP.
Это ограничения целевого типа, а не произвольная точность и не ошибка MCP.

Production ResultSession теперь объявляет VARIANT_BINARY без VARIANT fallback.
Новый VARIANT codec сохраняет точные Parquet Variant metadata/value bytes
в явно tagged wrapper и валидирует shape/base64, без семантического decoder.
SQL NULL, variant-null, binary/string и typed DATE/TIMESTAMP/BIGINT/DECIMAL
различаются; вложенные ARRAY/ROW сохраняют точные внешние siblings. Legacy
stock-driver reference показывает, что binary 00ff и string AP8= иначе дают
одинаковый JSON-текст. Сам coordinator CAST в VARIANT может отбросить temporal
precision до wire; raw bytes не обещают восстановить исходные picoseconds.
33 новых contract tests проверяют registry/compatibility, malformed VARIANT,
negotiation, pages, nested/null и scoped redirects.

Для P4/Kdb constructor grammar fixture driver создал только один уникальный
Memory schema/table, MCP читал настоящие колонки; оба объекта удалены в finally,
все четыре cleanup counters=1. Первый exploratory setup выявил отсутствие
schema из state, затем fixture исправлен на собственную уникальную schema.
Пробный unsupported P4 → VARBINARY заменён native reference через HyperLogLog.
Ни одна из этих диагностик не выдана за отсутствие доступного value type.

### Проверки checkpoint и дальнейшая работа

`.venv/bin/pytest -q` — **284 passed / 9.04 s**: все 219 предыдущих и 65 новых
(6 MAP, 33 opaque/Variant, 26 guard/codec). После итогового live прогона script
изменён только AST-equivalent wrapping строк для Ruff; SQL/values не менялись.
Compatibility matrix и codec/protocol docs разделяют live, contract,
protocol-limited и будущие gaps; сохранены 52 requirement IDs / 15 type families.
Evidence проверен на согласованность counts/statuses и отсутствие generated
password/user/CA path/ephemeral endpoint. `.env` внешней БД не читался.

Owned контейнер `mcp-trino-compat-70dbe726153a795a` и runtime удалены через down.
Docker context остался `colima-pg17-three-servers`; исходный read-only
`just-another-mcp-trino-local` остался healthy, disposable контейнеров нет.


- `.venv/bin/ruff check . --no-cache` — pass.
- `.venv/bin/ruff format --check . --no-cache` — 57 files already formatted.
- `.venv/bin/mypy src --cache-dir /tmp/just-another-mcp-trino-mypy-cache` —
  success, 11 source files.
- `git diff --check` и проверка локальных Markdown links/trailing whitespace — pass.
- OpenSpec strict validation и актуальный apply status проверены перед commit.

После acceptance отмечены 2.3 и 2.4: **8/37 завершено, 29 осталось**.
Следующая готовая задача — 2.5 (update_type/update_count, warnings и completion
metadata), затем 3.1–3.5 для explicit access modes/native execution API.
Task 5.5 обязан закрыть segment payload validation до включения spooling;
P4/Kdb constructor grammar ждёт native SQL в 3.2. Эти границы сохранены в matrix,
не выданы за готовность полного режима. Внешние OAuth/Kerberos providers и
другие Python/Trino версии ещё не проверены live. Текущих blockers нет;
автоматизация продолжает работу по оставшимся tasks. Финальный draft PR и
поставка выполняются после всех 37 задач, отдельного release пока нет.

## 2026-12-16 — результаты операторов и подтверждение завершения, задача 2.5

Входной checkpoint — `94d653c`; повторно использованы существующие branch и
прикреплённый worktree. Проверены чистые main/feature checkout и worktree inventory;
прочитаны config, apply instructions, proposal/design, все семь specs, tasks и
automation. Следующая готовая задача была 2.5; чужой или конкурирующей реализации
не было. Full-mode MCP tool, auth providers и managed sessions в этом этапе не
добавлялись. Прежние read-tools, read-only default и temporal fix сохранены.

### Аддитивная модель без изменения read-tools

Добавлены внутренний `TrinoClient.execute_statement` и `StatementResult`, который
сохраняет прежние fields и дополняет их nullable update_type/update_count,
нативными typed warnings и completion=completed|not_confirmed. Старый execute
остаётся QueryResult с прежними output schema, аргументами и семантикой усечения.
Оба пути используют один execution loop и официальный driver, без второго
HTTP-драйвера, SQL regeneration или ручной интерполяции параметров.
Новый внутренний default rows=min(100,configured cap); legacy default прежний.
Публичная policy для нового execute относится к 3.x, этот метод её не подменяет.

### Публичный hook для фактической metadata и terminal proof

Read-only исследование установленного driver 0.341.0 подтвердило два gaps:
при пропуске update metadata на следующей странице он заменяет type/count на
None, а warnings обновляет только из исходного POST, теряя добавления на GET.
Публичны cursor.update_type/rowcount/warnings/query_id, но cursor.finished нет.
Доступ к cursor._query и monkeypatch не использованы.

Новый ExecutionMetadataTracker включён только для detailed statement path через
публичный ResultSession response hook. Сначала проходит lossless guard 2.3–2.4,
затем сохраняются last-present updateType/updateCount, включая explicit null и 0,
и stable warning union по code/name/message. WarningCode/QueryWarning валидируются
без coercion; ошибочная metadata даёт безопасную representation error, не raw cell.
QueryError page не подменяется ошибкой optional metadata и не подтверждает успех.
Snapshot immutable/deep-copy; состояния разделены по query ID и ограничены 32 IDs.
SQL, headers и nextUri не сохраняются. Helper PREPARE/EXECUTE/DEALLOCATE не меняют
metadata результата, выбираемого по публичному cursor.query_id.

Completion подтверждается только успешной response page без nextUri, независимо
от stats.state, первых rows и раннего update count. Поздний QueryError сохраняет
name/code/query ID в ExecutionError attributes; прежний безопасный message не
изменён. Общая structured error taxonomy и сетевой outcome_unknown ещё относятся
к 6.3–6.4, не заявлены завершёнными этой работой.

Driver может prefetch следующую страницу до первой выдаваемой строки. Wire cases
учитывают это реальное поведение. Усечённые buffered rows после terminal proof
возвращают completed; если raw statement упёрся в row/byte cap до proof, возникает
ExecutionError(outcome=outcome_unknown) с доступным query_id. Cleanup предпринимает
cancel, без обещания rollback или безопасности повтора. Это относится также к
bounded SELECT нового raw метода: SQL-классификация здесь не угадывается.
Legacy query по-прежнему может вернуть truncated result и прежние поля.

Warnings сохраняют native warningCode/message shape, порядок и поздние добавления;
message/name/update_type редактируют настроенный пароль без разрезания строк.
Размер всего StatementResult включает update/warnings/completion metadata;
поздний рост UTF-8 metadata удаляет только целые rows либо даёт metadata-size error.
Ни предупреждения, ни binary/nested значения не обрезаются посередине.

### Контрактные acceptance checks

38 новых pure metadata cases: null/zero/missing fields, типы без coercion,
atomic validation/privacy, cumulative/delta warning dedupe, query-ID isolation,
error/terminal handling, immutable snapshots, eviction без stale success и
ограниченная concurrent update проверка.

22 новых real-driver/wire cases: SELECT/DDL/CALL shapes, INSERT counts 0/7/null
отдельно от row_count=1, last-present metadata, empty terminal, intermediate
FINISHED/count с nextUri и late ACCESS_DENIED с code/query ID; GET warnings,
Unicode/redaction, row/byte terminal-vs-unknown truncation, metadata overflow и
whole-row trim. Public legacy_prepared_statements=False/True проверяют
EXECUTE IMMEDIATE и PREPARE/EXECUTE/DEALLOCATE без global/private patches.
Actual MCP tools/list и query подтверждают ровно прежние шесть инструментов,
output schema/property keysets и legacy truncation. Автоматический capability
feature-probe не выдан за отдельный wire case этих 22 тестов.

### Live acceptance внутреннего execution layer

[Statement evidence](../../../docs/evidence/statement-trino-484.json) и
[воспроизведение](../../../docs/statement-results.md): **8/8 application statements,
94/94 checks** через новый internal execute_statement, отдельно от публичного
MCP API и независимых driver verification queries. Trino 484, image ID
`sha256:0d22d9d4333a49dbb3194118d9a14e6726ed90f7eb76afdfe883df90a8b6ece1`,
driver 0.341.0, Python 3.13.14; HTTPS+CA verification+Basic. Cap 10 rows/8192 bytes,
query/request 20/5 s. Все восемь ответов completed, без truncation.

- SELECT сохранил timestamp(12) `2024-01-02T03:04:05.123456789012` и
  binary `{base64:AP8=}`, update metadata=null.
- CREATE SCHEMA/TABLE и DROP TABLE/SCHEMA — соответствующий native update_type,
  пустые columns/rows, count=null, row_count=0.
- INSERT0 и INSERT2 — update_count=0/2, rows=[[0]]/[[2]], row_count=1 в обоих
  случаях; содержимое принадлежащей прогону Memory table проверено отдельно.
- CALL system.runtime.kill_query завершил только собственный held TPCH query:
  RUNNING → FAILED. Native CALL result содержит metric_name varchar и
  metric_value bigint при rows=[], update_count=null; metrics не выданы за count.
- Target закрыт, отсутствие собственной schema после DROP проверено отдельно.
  Во всех live results warnings=[]: настоящая генерация warning live этим
  прогоном не подтверждена; поздние warnings доказаны отдельно контрактом.

Отчёт проверен на counts/statuses/cleanup и отсутствие generated password/user,
CA path, ephemeral endpoint, schema/query identifiers. `.env` внешней БД не читался.
Fixture `mcp-trino-compat-7d5fc722e09691f9` и runtime удалены через down.
Docker context остался `colima-pg17-three-servers`; исходный read-only
`just-another-mcp-trino-local` остался healthy, disposable контейнеров нет.

### Проверки checkpoint

`.venv/bin/pytest -q` — **344 passed / 9.79 s** (все 284 предыдущих + 38 metadata
+ 22 statement cases). Перед live также прошли 125 focused new/legacy/opaque tests.
Ruff и mypy source integration прошли; независимый scoped review не нашёл
существенных проблем с legacy, terminal proof, public hooks, query IDs,
redaction и UTF-8 budget. Matrix/protocol docs обновлены с отдельной границей
internal execution и будущего public MCP full API.


- `.venv/bin/ruff check . --no-cache` — pass.
- `.venv/bin/ruff format --check . --no-cache` — 62 files already formatted.
- `.venv/bin/mypy src --cache-dir /tmp/just-another-mcp-trino-mypy-cache` —
  success, 12 source files.
- `git diff --check` — pass; 21 Markdown files / 93 local links проверены,
  trailing whitespace/missing targets нет. Сохранены 52 requirement IDs / 15 type IDs.
- Strict OpenSpec validation и актуальный apply status проверены перед commit.

После acceptance отмечена 2.5: **9/37 завершено, 28 осталось**.
Следующие готовые задачи — 3.1–3.5: валидируемый explicit access mode,
native SQL/parameter binding и public execute/capabilities с runtime policy.
Новый StatementResult уже подготовлен для этого API, legacy tools не расширены.
Пока не сертифицированы общая network outcome taxonomy, cancellation/shutdown,
managed sessions, spool payload equivalence, внешние auth services и другие
Python/Trino версии. Это будущие tasks, текущих blockers нет.
Автоматизация продолжает реализацию; финальный draft PR и release checks —
после всех 37 задач. Новый пакет не опубликован и main не изменён.


## 2026-12-16 — startup access mode, задача 3.1

Повторно использован прикреплённый feature checkout, база `a48f07a`;
main `b760250` и feature branch перед работой были чистыми. Прочитаны config,
proposal, design, все семь specs, tasks и automation; актуальный apply показал
9/37 complete, state=ready. Параллельной реализации этапа не обнаружено.

Добавлен `Settings.access_mode`: Literal `read-only|full`, default `read-only`,
поле frozen после валидации. Неизвестные значения, иной регистр, whitespace,
пустая строка, bool/int/None отклоняются. Процесс/явный dotenv используют прежний
приоритет; автоматической загрузки `.env` нет. Mode не добавлен в driver kwargs
или Trino session properties. Invalid-mode CLI останавливается с кодом 2 до
создания MCP server/driver connection, не печатает stdout и неверное секретное
значение в stderr.

### Acceptance и границы

13 новых configuration cases и 3 новых CLI cases проверяют default, оба режима,
неизменяемость, точный enum, приоритет settings sources и safe startup error.
Новые [5 policy cases](../../../tests/test_access_policy.py) подтверждают:

- In-process MCP tools/list в default/full возвращает ровно прежние шесть tools,
  одинаковые input/output schemas, required fields и все четыре read annotations.
  Discovery не вызывает connect.
- 11 классов unsafe SQL × query/explain × default/full = **44 отказа до connect**:
  INSERT, DROP, CALL, SET SESSION, START TRANSACTION, EXECUTE IMMEDIATE с DELETE,
  GRANT, batch, неизвестная грамматика, EXPLAIN ANALYZE и connector passthrough.
  Ещё 4 вызова с `access_mode=full`/`read_only=false` в tool arguments не открывают
  соединение и не повышают разрешения.
- Два настоящих stdio subprocess (default и full) работают с официальным driver
  и локальным fake coordinator. На каждый приходится SHOW COLUMNS, SELECT с
  директивой режима в комментарии/ячейке и обычный EXPLAIN: **6 фактических SQL**.
  Полученные строки/legacy fields точны. Повторные 8 query/explain с SQL из
  untrusted table comment/cell отклоняются без новых coordinator requests.

Targeted конфигурация/CLI/policy: **65 passed / 1.56 s**. Полный regression corpus:
**365 passed / 10.51 s** (все 344 предыдущих + 21 новый case). Source change —
только startup setting; SQL guard и контракты read tools не ослаблены.

- Ruff check — pass; format --check — 64 files already formatted.
- Mypy — success, 12 source files.
- Strict OpenSpec validation — valid=true, issues=[].
- `git diff --check` — pass; 22 Markdown files / 107 local links проверены,
  сохранены все 52 requirement IDs матрицы.
- Независимый scoped review config/CLI/docs и read boundary — без существенных
  замечаний. Первый запуск agent wire tests в sandbox был ограничен localhost
  binding; разрешённый повтор и итоговый full suite прошли.

[Описание режима](../../../docs/execution-policy.md), пример окружения и
[матрица](../../../docs/compatibility-matrix.md) различают настройку и будущий API:
**full native execute/get_capabilities ещё не опубликованы**, обе конфигурации пока
предоставляют прежние шесть guarded read tools. POL-01 оставляет их отсутствие
known-gap. Внутренний raw driver adapter не объявлен публичной policy boundary.
Изменяющие live tests для этого setting не требуются; disposable Trino не запускался,
внешние параметры подключения/.env не использовались.

После acceptance отмечена только 3.1: **10/37 complete, 27 осталось**.
Далее — 3.2 native forwarding, затем binding/end-to-end/API в 3.3–3.5 и session
lifecycle в 4.x. Точность temporal values, read-only default и explicit full opt-in
сохранены. Реальных blockers нет; автоматизация остаётся активной до завершения
плана. Публичная публикация пакета, main merge и финальный draft PR не выполнялись.


## 2026-12-16 — native SQL и binding, задачи 3.2–3.3

База feature checkpoint `2606522`; worktree и main были чистыми. Повторно прочитаны
config, proposal/design, все specs, tasks, automation и apply instructions:
10/37 complete, state=ready. Параллельного запуска этапа не обнаружено.
Работа продолжена в том же прикреплённом checkout/feature branch.

### Реализация

Добавлен внутренний `StatementExecutor(settings).execute(sql, parameters=None,
session_id=None, max_rows=None)`. Он применяет captured startup access mode до
обращения к raw TrinoClient. В full исходная строка передаётся неизменённой,
без SQLGlot parse/tokenize/round-trip и без разбиения по semicolon. `parameters`
передаются отдельным аргументом public cursor.execute официального драйвера.
Повторного выполнения, ручной подстановки значений или эмуляции batch нет.

`TRINO_MAX_SQL_LENGTH` задаёт cap 1–100000 символов, default 100000; oversized,
пустой и comment-only ввод отклоняется до подключения. Внутренний read-only путь
сохраняет старый AST guard и добавляет ограниченные metadata SHOW/DESCRIBE и
неисполняющий EXPLAIN только над разрешённым чтением. Прежние MCP query/explain
не переведены на новый guard и сохраняют свой контракт.

Небольшой prefix lexer следует Trino 484: ASCII keywords/whitespace, CR/LF,
ненаслоенные block comments, quoted identifiers и normal/U& SQL literals с
UESCAPE. USE/SET/RESET, роли/auth, prepared statements и START/COMMIT/ROLLBACK
отклоняются без managed session; любой supplied session_id сейчас явно invalid,
без открытия подменного подключения. Stateless EXECUTE IMMEDIATE разрешён full,
но literal с SET/USE/COMMIT наследует session requirement. Учтены prepared имя
IMMEDIATE и самостоятельный DESCRIBE OUTPUT(query); dynamic scan ограничен
16 уровнями. SQL UDF с локальным SET в теле при этом проходит как native statement.

### Контрактные проверки

30 [driver/wire cases](../../../tests/test_native_execution.py): byte-for-byte
comments/CRLF/Unicode/UDF с внутренними semicolons/CALL/admin/passthrough;
unknown grammar и batch сохраняют native SYNTAX_ERROR(code/query ID), один POST.
Read-only/stateful/invalid-session/input-limit матрицы завершаются до connect.
Проверены оба public driver binding paths: EXECUTE IMMEDIATE и
PREPARE/EXECUTE/DEALLOCATE с BIGINT 9007199254740993, DECIMAL(38,8), Python date,
hostile quote/SQL text, NULL, bool и DOUBLE. В каждом случае mutation отправлена
один раз. Disconnect/503 не приводят к blind retry; общая outcome_unknown taxonomy
по-прежнему относится к 6.3, здесь не заявлена завершённой.

24 [policy cases](../../../tests/test_statement_policy.py), включая вложенные
матрицы: первая */ вместо nested comments, CR/LF против Unicode separators,
BOM/Unicode whitespace/keyword boundaries, U&4/6hex/custom/doubled escape,
invalid literal privacy, wrapper depth, metadata completeness, EXPLAIN safety
и отсутствие вызовов SQLGlot в full. Независимый review нашёл излишний отказ
EXPLAIN (SELECT 1); исправлен и покрыт регрессией. Пунктуация проверяется по
типу token, SHOW FUNCTIONS поддерживает catalog.schema. Новых bypass не найдено.
Добавлены 2 configuration bound cases для max_sql_length.

Targeted native/policy/config: **106 passed / 0.57 s**. Полный regression corpus:
**421 passed / 11.21 s** (все 365 предыдущих + 56 новых cases). Ruff check pass,
format --check: **70 files already formatted**; mypy success, **14 source files**.
После полного прогона менялись только documentation/docstrings и evidence.

### Live acceptance и cleanup

[Native evidence](../../../docs/evidence/native-trino-484.json),
[сценарий](../../../scripts/trino_native_smoke.py),
[воспроизведение и границы](../../../docs/native-execution.md): **12 cases,
107/107 checks** на owned disposable Trino 484, image ID
`sha256:0d22d9d4333a49dbb3194118d9a14e6726ed90f7eb76afdfe883df90a8b6ece1`,
driver 0.341.0/Python 3.13.14, HTTPS/CA/Basic, 10 rows/8192 bytes,
query/request 20/5 s. Только внутренний StatementExecutor, не публичный MCP API.

- Native UDF с CRLF, кириллицей, DECLARE/SET/RETURN и внутренними semicolons
  дошёл exact UTF-8 одним POST: результат 42, timestamp12 и DECIMAL(38,18) точны.
- 8 успешных command results имеют completed, без truncation/warnings.
  CREATE/INSERT/DROP ограничены новой собственной Memory schema/table.
- Связанные BIGINT/DOUBLE/DECIMAL, Python date, даты -2001 и 9999 через CAST,
  кавычки/SQL-подобный текст и NULL сохранились. Bound INSERT отправлен один раз;
  независимое чтение подтвердило ровно одну строку и существование таблицы.
- Direct stateless EXECUTE IMMEDIATE работает без сессии. Capability probe
  драйвера учитывается отдельно от mutation; в двух bound calls новых probe не
  было из-за уже заполненного driver cache. Оба wire paths доказаны отдельно.
- Batch CREATE…;DROP… передан целиком одним неизменённым POST и получил
  SYNTAX_ERROR (1) с query ID; первая таблица отсутствует по независимому чтению.
- Три negative controls (read-only CREATE/IMMEDIATE, full stateless USE) не
  отправили SQL. Собственная schema после DROP отсутствует.
- Дополнительный SELECT-only lexer probe с U+017F вместо S дал native
  SYNTAX_ERROR (1), подтвердив ASCII keyword boundary; это не 13-й case отчёта.

Evidence независимо проверен на 12 статусов/107 booleans/cleanup и отсутствие
actual generated password/user/CA path, endpoint, namespace/container, schema/query
identifiers. Полные тела/headers не сохраняются; HTTPAdapter.send wrapper только
наблюдает и передаёт запрос без изменений. Внешняя .env/БД не использовались.
После агентов fixture `mcp-trino-compat-4cd9ac8199037a0e` удалена через down,
runtime_removed=true. Docker context остался colima-pg17-three-servers;
исходный read-only container healthy на 18443, disposable контейнеров не осталось.

Matrix, execution policy и config example обновлены с явным internal-only scope.
Strict OpenSpec validation — valid=true, issues=[]. Проверены 23 Markdown files /
123 local links, все 52 requirement IDs, git diff --check; index review — перед
commit. После acceptance отмечены только 3.2 и 3.3: **12/37 complete, 25 осталось**.
Следующая связанная группа — 3.4/3.5: end-to-end SQL corpus и публичные
execute/get_capabilities с прежними read-tools, truthful annotations, runtime
policy и MCP errors. Managed sessions, lifecycle/cancel, spooling и внешний auth
остаются следующими задачами; текущих blockers нет. Автоматизация продолжается,
main merge/PyPI/final draft PR не выполнялись.


## 2026-12-16 — публичный stateless MCP execute, задачи 3.4–3.5

База feature checkpoint `a1fa6f7`, прежний прикреплённый worktree. Main и
feature branch перед работой чистые, параллельного исполнения этапа нет.
Повторно получен apply status 12/37 complete, state=ready; текущие config,
proposal/design/specs, tasks и automation использованы для scoped реализации.

### Публичный контракт

В обоих режимах добавлены `execute(sql, parameters?, session_id?, max_rows?)`
и `get_capabilities`. Новый execute вызывает существующий mode-aware
StatementExecutor; startup read-only остаётся default, запись требует явного
`TRINO_ACCESS_MODE=full` и прав Trino. Исходный SQL и binding проходят тем же
путём, что в 3.2–3.3. Любой non-null session_id отвергается до сети, как и
stateful SQL без управляемой сессии; open/close/session ownership относятся к 4.x.

В MCP SDK 2.3 публичная аннотация `Annotated[CallToolResult, StatementResult]`
публикует success schema, сохраняет backward-compatible JSON text и выдаёт
structured content. Ошибки имеют isError=true и пять полей: message, error_name,
error_code, query_id, outcome. Native diagnostics сохраняются, настроенный
пароль редактируется в сообщении и строковых metadata. Untyped non-integer
error_code не выдаётся за настоящий code. Локальная ошибка возвращает null
для недоступных native attrs. Строгая проверка raw arguments выполняется до
SDK coercion, чтобы не принимать JSON-строки как массивы, строку `"null"` как
пустой session ID или неизвестные аргументы и не выводить отвергнутые значения.
Публикуется та же input schema с запретом extra keys. Настройки и шесть прежних
функций/API не расширяют свои полномочия; добавлены только два инструмента.

Execute аннотирован false/true/false/true для readOnly/destructive/idempotent/
openWorld, capabilities — true/false/true/false. get_capabilities локально
возвращает actual access mode, server/driver/tested Trino versions, семейства,
request/query/row/byte/input limits и отсутствие managed sessions. При omitted
max_rows действует min(100, cap); explicit overcap отвергается до сети. Tested
Trino version не подменяет introspection подключённого coordinator.

### Контрактные проверки

9 новых [MCP tests](../../../tests/test_mcp_execute.py), включая реальный stdio
и fake coordinator: обе schema/annotation группы, lazy tools/list/capabilities,
pre-wire read-only, unknown session и strict rejected inputs без echo,
row cap 2/150, native Unicode forwarding и driver binding. Native code/ID и
structured isError прошли SDK auto и legacy. Pending truncation с query ID
возвращает outcome_unknown и инициирует DELETE; это не доказательство active
MCP request cancellation или taxonomy любого transport failure. Redaction
контракт подтверждён реальными драйвером и fake HTTP через in-process MCP.
Четыре прежних discovery assertions расширены на два имени; проверки точных
полей/схем/annotations и поведения всех шести legacy tools сохранены.

Targeted: **63 passed / 5.01 s**. Полный suite: **430 passed / 13.86 s**
(все 421 предыдущий + 9 новых). Ruff check pass, format --check 73 files,
mypy success 14 source files. Независимый review публичного MCP SDK path,
матрицы ошибок и legacy assertions не нашёл существенных замечаний.

### Live acceptance и cleanup

[Сценарий](../../../scripts/trino_mcp_execute_smoke.py),
[публичный контракт](../../../docs/mcp-execution.md),
[обезличенный отчёт](../../../docs/evidence/mcp-execute-trino-484.json):
**29 cases / 278 из 278 checks**. Реальные два stdio subprocess с явным full и
read-only default. Trino 484 image
`sha256:0d22d9d4333a49dbb3194118d9a14e6726ed90f7eb76afdfe883df90a8b6ece1`,
driver 0.341.0, MCP SDK 2.3.0, CPython 3.13.14, HTTPS с CA verification и Basic,
10 rows/8192 bytes, 20-second query и 5-second request limits. Проверки изменения
данных и CALL использовали только собственную одноразовую Memory/TPCH/system fixture.

- Ровно восемь tools в обоих режимах. Default legacy query и default execute
  SELECT прошли; temporal/date/VARBINARY exact. SHOW CATALOGS/TABLES, DESCRIBE
  и EXPLAIN вернули фактические результаты.
- CREATE SCHEMA/TABLE, INSERT 0/2, CTAS 2, ADD COLUMN, TRUNCATE и DROP прошли.
  Оба INSERT имеют row_count=1 при update_count=0/2; DDL без счётчика сохраняет
  null. Independent reads подтвердили эффекты, nullable-столбец и пустую таблицу.
- CALL system.runtime.kill_query с именованными bound parameters вызван только
  для собственного held TPCH query, проверенного RUNNING→FAILED. Возвращены
  metric_name/metric_value без строк; target закрыт.
- Memory UPDATE/DELETE/MERGE вернули native NOT_SUPPORTED (13) с isError и
  доступным query ID, данные не изменились. Invalid SQL сохранил SYNTAX_ERROR (1);
  default write, legacy query write при full и full USE без сессии отвергнуты
  локально. Отдельные wire tests доказали нулевое число SQL запросов при отказах.

Отчёт независимо проверен на 29 cases/278 booleans, verified schema absence,
закрытый CALL target и отсутствие generated password/user/CA path, endpoint,
namespace, schema/query IDs. Внешняя .env/БД не использовались. Disposable
контейнер `mcp-trino-compat-ba9db0a169d5d74c` и runtime удалены. Docker context
остался colima-pg17-three-servers, исходный read-only container healthy на 18443.

Matrix и README различают stateless API текущей ветки и старый релиз 0.1.1.
Завершены только **3.4 и 3.5: 14/37 complete, 23 осталось**. Ближайшая задача —
4.1: open_session/close_session, owner-scoped handles и проверяемый контекст.
Full lifecycle, общий timeout/cancel/error contract, auth/spooling и упаковка
остаются в плане. Блокеров и действий пользователя нет; автоматизация активна.
Main, версия пакета, публичная публикация и финальный draft PR не менялись.

## 2026-12-17 — 4.1: начальный контекст управляемой сессии

- `open_session` и `close_session` доступны в обоих режимах, а
  `get_capabilities` сообщает `supports_managed_sessions: true`. `execute`
  c handle повторно использует то же DBAPI-соединение и освобождает курсор после
  каждого вызова. Без handle по-прежнему создаётся отдельное соединение.
- Владелец создаётся один раз на поток MCP в lifespan SDK. Handle содержит
  256 случайных бит; чужой, неизвестный или закрытый handle одинаково
  отклоняется без SQL и повторного подключения. При закрытии потока
  освобождаются локальные ресурсы его сессий.
- Проверены catalog, schema, зона IANA и строковые session properties:
  локальная проверка не выводит значения отклонённых аргументов. Эффективная
  схема требует каталог; `query_max_run_time` остаётся настройкой сервера,
  а `time_zone_id` задаётся через `timezone`. Коннектор и свойства проверяет
  Trino при первом SQL-вызове. Read-only default и контракты шести read-tools
  сохранены. SQL, меняющий состояние сессии, остаётся закрыт до 4.3–4.5.

Проверки:

- `test_managed_sessions.py`: 25 случаев, включая раздельные соединения,
  ownership по идентичности, одинаковую ошибку для чужого/закрытого/неизвестного
  ID, точное число закрытий, невалидные свойства и защиту начального контекста.
- `test_mcp_sessions.py`: 3 случая. Два peer'а одного сервера с реальным
  драйвером проверены в режимах SDK auto и legacy. Изменение тестового response
  header видно только в следующем вызове той же сессии. Реальный stdio
  subprocess проверяет discovery, изоляцию и URL-кодирование заголовков,
  pre-wire отказы и отсутствие чувствительного ввода в ответах и stderr.
- Полный `pytest -q`: **458 passed**. Ruff check, Ruff format (76 файлов),
  mypy (15 модулей), `uv lock --check --offline` и `git diff --check` прошли.
- [Живая проверка 4.1](../../../docs/evidence/managed-sessions-trino-484.json):
  **41/41**, Trino 484, драйвер 0.341.0, MCP 2.3.0, CPython 3.13.14, HTTPS/Basic.
  Два handle дали TPCH tiny/Europe/Paris и Memory default/UTC; одноразовые
  вызовы сохранили TPCH sf1/UTC. Начальное свойство применилось. Запросы
  с закрытым и неизвестным handle не дошли до координатора; контрольный
  запрос присутствовал в system.runtime.queries.
- Повторный запуск `scripts/trino_mcp_execute_smoke.py` на том же disposable
  стенде: **278/278, 29 случаев**, включая запись, DDL, собственный CALL и
  прежние read-tools. Проверены закрытие CALL target и отсутствие тестовой
  схемы. Runtime и контейнер удалены; исходный локальный Trino остался healthy.
  Отчёт не содержит реальных handle, query ID, адреса или credentials.

Отмечена только **4.1: 15/37 complete, 22 осталось**. Ближайшая задача —
4.2 (квоты, ограниченное ожидание, idle TTL и lifetime). Поддержка пользовательских
команд состояния, транзакций и rollback при отключении остаётся в плане.
Блокеров и действий пользователя нет. Main, версия пакета и draft PR не изменены.

## 2026-12-17 — 4.2: квоты и время жизни сессий

- Сервер хранит максимум 32 управляемых сессии, из них до 8 на MCP-клиента
  по умолчанию. Открывающиеся и закрывающиеся ресурсы входят в квоту до
  их освобождения. При исчерпании квоты сервер возвращает ошибку, не вытесняя сессии.
- Для одного handle действует одна активная операция: одновременные execute и
  close получают ошибку занятости до SQL. Другие handles и stateless execute
  работают независимо. Драйвер открывает, использует и закрывает соединение
  вне блокировки реестра.
- Idle TTL 300 с отсчитывается после завершения операции; абсолютный срок
  3600 с — с момента готовности сессии. Используются монотонные часы. Срок
  проверяется при обращении и фоновой очисткой раз в секунду. Истечение
  не прерывает активную операцию, но после абсолютного срока её handle
  недоступен и ресурс освобождается при выходе. Неизвестный и истёкший ID
  не создают replacement connection.
- Значения валидируются при запуске и публикуются через get_capabilities.
  [Контракт сессий](../../../docs/mcp-sessions.md) и матрица отделяют этот
  контракт от транзакционного rollback и общей политики отмены.

Проверки:

- 12 [тестов менеджера](../../../tests/test_session_limits.py) с управляемыми
  часами и синхронизацией потоков: точные границы idle/lifetime, busy и
  независимость другого ID, освобождение слота после failed connect,
  закрытие и cleanup владельца при активном запросе и открытии.
- 4 [MCP-теста](../../../tests/test_mcp_session_limits.py): квоты двух клиентов
  одного сервера, настоящий stdio при удержанном запросе, истечение handle,
  фоновое закрытие DBAPI до нового вызова или EOF. 11 дополнительных проверок
  настроек подтверждают чтение env, границы и отсутствие этих полей в driver kwargs.
- Полный pytest: **485 passed / 19.37 s**. Ruff check, Ruff format (79 файлов),
  mypy (15 модулей), `uv lock --check --offline` и `git diff --check` прошли.
- На disposable Trino 484, driver 0.341.0, MCP 2.3.0, Python 3.13.14,
  HTTPS/Basic повторно прошёл `scripts/trino_mcp_execute_smoke.py`:
  **278/278, 29 случаев** в read-only default и явном full. Проверены новые
  defaults 32/8/300s/3600s в capabilities, прежние read-tools, timestamp(12),
  запись, DDL, собственный CALL и исходные ограничения Memory. Тестовый
  CALL target закрыт, отсутствие своей схемы подтверждено, runtime и
  контейнер удалены, исходный Trino остался healthy. Проверка не использовала
  внешнюю БД и не заявляет live-покрытие гонок или истечения TTL.

Отмечена только **4.2: 16/37 complete, 21 осталось**. Далее 4.3: сохранение
USE/SET/RESET, ролей и SQL path через response headers в full mode.
Блокеров и действий пользователя нет. Main, версия пакета и draft PR не изменены.

## 2026-12-17 — 4.3: команды контекста Trino

- `execute` отправляет исходный USE, SET/RESET SESSION, SET TIME ZONE, SET PATH,
  SET ROLE и SET/RESET SESSION AUTHORIZATION только с действительным
  `session_id` в явном full mode. Stateless и read-only отклоняют эти команды
  до SQL. `query_max_run_time` остаётся под контролем настройки MCP;
  именованные prepared statements и транзакции остаются в 4.4/4.5.
- Через публичный `requests.Session` добавлены PATH и Original-Roles для
  managed full. Изменения свойств, ролей, catalog/schema, path и authorization
  накапливаются по query ID и применяются только после успешной последней
  страницы. Прежние роли и Original-* очищаются при переключении или сбросе
  по правилам Trino 484. Отказ, неизвестный handle и redirect за пределы
  statement endpoint не меняют состояние соседних сессий.

Проверки:

- `test_statement_policy.py`: 43 случая (19 новых), включая native SQL,
  обязательный ID, read-only, `EXECUTE IMMEDIATE` и зарезервированный лимит.
  Два [stdio-сценария](../../../tests/test_mcp_session_state.py) проверяют 17
  исходных SQL-запросов, изоляцию, reset Original-* и поздний отказ.
  Четыре [HTTP/DBAPI-сценария](../../../tests/test_managed_protocol.py)
  проверяют последнюю страницу, приоритет CLEAR, некорректные ответы и redirect.
  Выборка протокола и управляемых сессий: **75 passed**. Полный `pytest -q`:
  **510 passed / 20.11 s**. Ruff check, Ruff format (82 файла), mypy (15 модулей),
  `uv lock --check --offline` и `git diff --check` прошли.
- [Live-отчёт](../../../docs/evidence/managed-session-state-trino-484.json):
  **114/114** через публичный MCP stdio на disposable Trino 484, driver 0.341.0,
  MCP 2.3.0, Python 3.13.14, HTTPS/Basic; повтор на отдельном стенде дал тот
  же результат. Проверены USE, SET/RESET, TIME ZONE LOCAL, замена SQL path,
  состояние другого handle и stateless, один контрольный managed запрос
  и ноль отправок для отклонённых stateless команд. SET ROLE NONE/ALL выполнены
  без выданных ролей; Memory вернул `NOT_SUPPORTED` (13), смена пользователя —
  `PERMISSION_DENIED` (4) с сохранением identity. Успешная impersonation и
  Original-Roles проверены только на wire, поиск UDF по path не заявлен.
  Записи данных не было; оба handle и отдельный стенд очищены.

Отмечена только **4.3: 17/37 complete, 20 осталось**. Далее 4.4:
PREPARE/EXECUTE/DEALLOCATE и DESCRIBE INPUT/OUTPUT. Блокеров и действий
пользователя нет. Main, версия пакета и draft PR не изменены.

## 2026-12-17 — 4.4: подготовленные операторы

- Управляемая сессия в явном full mode поддерживает нативные PREPARE,
  EXECUTE с USING, DESCRIBE INPUT/OUTPUT по имени и DEALLOCATE PREPARE.
  `get_capabilities` показывает `prepared_statements`. Одноразовые вызовы
  и read-only отклоняют эти команды до сети. PREPARE FROM не обходит защиту
  `query_max_run_time` или запрет транзакционных команд до 4.5.
- Официальный драйвер хранит определения и сохраняет кодировку имён Trino.
  ResultSession передаёт Added/Deallocated-Prepare драйверу только после
  успешной последней страницы. Подтверждённое удаление также очищает устаревшие
  HTTP defaults, чтобы следующий свежий курсор не вернул удалённое имя. Другие
  имена, другие ID и служебные операции привязки драйвера работают независимо.

Проверки:

- Три [stdio/wire сценария](../../../tests/test_mcp_prepared.py): точный SQL,
  закодированное Unicode-имя, DESCRIBE, повторное выполнение и замена, изоляция,
  поздний отказ с промежуточными заголовками, очистка после DEALLOCATE и native
  NOT_FOUND. Проверены предзапросные отказы и fallback драйвера на собственные
  PREPARE/EXECUTE/DEALLOCATE: его имя исчезает, именованный запрос остаётся.
  53 проверки политики покрывают управляемые и запрещённые формы.
  Полный `pytest -q`: **523 passed / 21.25 s**. Ruff check, Ruff format
  (84 файла), mypy (15 модулей), `uv lock --check --offline` и `git diff --check`
  прошли.
- [Live-отчёт](../../../docs/evidence/managed-prepared-trino-484.json):
  **45/45** через публичный MCP stdio на disposable Trino 484, driver 0.341.0,
  MCP 2.3.0, Python 3.13.14, HTTPS/Basic. Одноимённые операторы двух ID
  независимы, четыре вызова к удалённому имени дали `NOT_FOUND` (5) с query
  ID. Нативный EXECUTE USING и привязка обычных SQL через MCP `parameters`
  работают; их вложенную комбинацию Trino отклонил с
  `INVALID_PARAMETER_USAGE` (80). Повторно прошли **114/114** проверок
  контекста (4.3) и **278/278** stateless read/full проверок (29 случаев).
  В prepared fixture не менялись таблицы; отдельно принадлежавшие
  регрессионному сценарию схема и целевой запрос очищены. Оба временных
  стенда удалены; исходный локальный Trino остался healthy.

Отмечена только **4.4: 18/37 complete, 19 осталось**. Далее 4.5: нативные
START TRANSACTION/COMMIT/ROLLBACK и заголовки транзакций. Блокеров и действий
пользователя нет. Main, версия пакета и draft PR не изменены.

## 2026-12-17 — 4.5: нативные транзакции

- `execute` в явном full mode поддерживает START TRANSACTION с опциями,
  COMMIT и ROLLBACK в управляемой сессии. `get_capabilities` публикует
  `transactions`. Read-only и stateless отвергают команды до сети;
  PREPARE FROM с управляющей командой и отдельный массив параметров для
  неё также отвергаются до SQL.
- Публичный HTTP adapter передаёт `X-Trino-Transaction-Id` по подтверждённому
  состоянию этого соединения (`NONE` объявляет поддержку без активного ID).
  STARTED/CLEAR собираются по query ID и вступают в силу после завершения.
  Валидная нативная ошибка с CLEAR очищает ID и остаётся ошибкой; обычная
  ошибка сохраняет ID для ROLLBACK. Идентификаторы транзакций не выводятся
  в результате. Нет автоматического COMMIT или повторной отправки.
- При потерянном ответе, незавершённой операции управления или отсутствии
  ожидаемого ID/CLEAR возвращается `outcome_unknown` с известным query ID;
  дальнейший SQL на этой сессии блокируется. Явное освобождение и rollback
  при закрытии/истечении остаются в 4.6.

Проверки:

- Семь [MCP/stdio wire-сценариев](../../../tests/test_mcp_transactions.py)
  с официальным драйвером: исходный SQL и параметры обычного запроса,
  ID в POST/GET, ранние заголовки и изоляция, успешный rollback/commit,
  native error с CLEAR и без, некорректный error с CLEAR, три варианта
  неопределённого COMMIT (потеря POST, потеря GET после раннего CLEAR,
  отсутствие CLEAR) и START без ID. Каждый COMMIT отправлен один раз.
  Полный `pytest -q`: **533 passed / 24.24 s**. Ruff check, Ruff format (86
  файлов), mypy (15 модулей), `uv lock --check --offline` и `git diff --check`
  прошли.
- [Live-отчёт](../../../docs/evidence/managed-transactions-trino-484.json):
  **55/55** через публичный MCP stdio на disposable Trino 484, driver 0.341.0,
  MCP 2.3.0, Python 3.13.14, HTTPS/Basic; повтор дал тот же результат.
  `system.runtime.transactions` подтвердил два разных ID (TPCH и Memory):
  COMMIT убрал только первый, ROLLBACK — второй. Ошибки 21, 8 и 22 возвращены
  как нативные; явный ROLLBACK после abort восстановил возможность читать.
  Memory отклонил transactional INSERT с `AUTOCOMMIT_WRITE_CONFLICT` (25);
  один INSERT, исходная строка не изменилась, своя схема удалена. Успешная запись
  в ручной транзакции и её откат на поддерживающем connector не заявлены.
  Аудит нашёл один контрольный START и ноль отправок для шести запрещённых
  вызовов. Прежние live-сценарии контекста и подготовки повторены (114/114
  и 45/45). Временные стенды удалены, исходный Trino остался healthy.

Отмечена только **4.5: 19/37 complete, 18 осталось**. Далее 4.6: освобождение
курсоров и rollback при закрытии, истечении и потере соединения. Блокеров и
действий пользователя нет. Main, версия пакета и draft PR не изменены.

## 2026-12-17 — 4.6: освобождение управляемых сессий

- Закрытие, истечение TTL, разрыв MCP stdio и сбой соединения выводят ID сессии
  из обращения. Новое подключение вместо старого не создаётся. Явное закрытие
  занятой сессии по-прежнему возвращает `session_busy`. При отключении активного
  клиента worker завершает текущий HTTP-запрос, не начинает следующий опрос,
  закрывает курсор и только затем освобождает соединение.
- Для подтверждённой открытой транзакции выполняется одна попытка нативного
  ROLLBACK на том же соединении. Успех требует терминального ответа и CLEAR;
  неполученный ответ или нативная ошибка дают `outcome_unknown`. COMMIT
  автоматически не отправляется, SQL не воспроизводится. Время сетевых запросов
  при закрытии управляемого курсора и при откате ограничено отдельными
  пятисекундными бюджетами; полный дедлайн запроса остаётся в 6.1.

Проверки:

- Девять [MCP/stdio wire-сценариев](../../../tests/test_mcp_session_cleanup.py) с
  официальным драйвером: close/expiry/EOF, busy и stale ID, нативная ошибка
  ROLLBACK с CLEAR и отсутствующий CLEAR, потеря страницы при записи, DELETE
  перед ROLLBACK при EOF во время запроса. Усилены прежние тесты START/COMMIT
  с неопределённым исходом: один COMMIT, одна попытка ROLLBACK известной
  транзакции, отсутствие SQL со старым ID. Полный `pytest -q`: **542 passed /
  30.72 s**. Ruff check, Ruff format (88 файлов), mypy (15 модулей),
  `uv lock --check --offline` и `git diff --check` прошли.
- [Live-отчёт](../../../docs/evidence/managed-session-cleanup-trino-484.json):
  **46/46** через публичный MCP stdio на disposable Trino 484, driver 0.341.0,
  MCP 2.3.0, Python 3.13.14, HTTPS/Basic; повтор на отдельной fixture дал тот же
  отчёт с точностью до времени запуска. `system.runtime.transactions` подтвердил
  ROLLBACK после явного закрытия, idle TTL без последующего MCP-вызова и EOF
  без активного курсора. Соседние сессии изолированы. Аудит подтвердил пять
  завершённых ROLLBACK (три проверяемые и два освобождения соседних сессий),
  ноль COMMIT, один контрольный запрос и ноль отправок для старых ID.
  Данные не менялись, откат записанных данных не заявлен. Обе fixture удалены.

Отмечена только **4.6: 20/37 complete, 17 осталось**. Далее 5.1: конфигурация
подключения, заголовки и проверка redaction. Блокеров и действий пользователя
нет. Main, версия пакета и draft PR не изменены.

## 2026-12-17 — 5.1: начальная конфигурация подключения

- Добавлены `TRINO_SOURCE`, `TRINO_ROLES`, `TRINO_CLIENT_TAGS`,
  `TRINO_SESSION_PROPERTIES`, `TRINO_TIMEZONE` и `TRINO_EXTRA_CREDENTIALS`.
  Они передаются через публичные аргументы официального драйвера. Контекст
  наследуется во всех новых соединениях; свойства из `open_session` заменяют
  только одноимённые свойства новой сессии, а лимит `query_max_run_time`
  сохраняется. Формат и размер заголовков проверяются локально. TLS и read-only
  по умолчанию сохранены. Схема без эффективного каталога, HTTP с секретами
  или с CA bundle отклоняются до отправки SQL.
- Extra credentials передаются по HTTPS только на statement endpoint
  настроенного координатора. Переход на другой origin удаляет также
  Authorization, в том числе при прямом nextUri. Значения и URL-encoded формы
  скрыты в ошибках, warnings и stderr; ключи входных JSON-объектов не
  включаются в ошибки CLI. Параметры внешней авторизации относятся к 5.2–5.4.

Проверки:

- 85 [конфигурационных тестов](../../../tests/test_config.py), включая
  противоречивые параметры TLS, поля с управляющими символами, неверный IANA
  timezone, ограничения query/header и отсутствие секретов в диагностике.
  Четыре [MCP/stdio wire-сценария](../../../tests/test_mcp_connection_settings.py)
  подтвердили заголовки stateless и managed запросов, приоритет managed свойств,
  реальную TLS-передачу Basic и extra credentials, redaction в ошибке,
  предупреждении MCP и stderr официального драйвера. После redirect и чужого
  nextUri второй адрес не получил Authorization или extra credentials.
  Полный `pytest -q`: **568 passed / 30.21 s**. Ruff check, Ruff format (90
  файлов), mypy (15 модулей), `uv lock --check --offline` и `git diff --check`
  прошли.
- [Live-отчёт](../../../docs/evidence/connection-configuration-trino-484.json):
  **72/72** через публичный MCP stdio на disposable Trino 484, driver 0.341.0,
  MCP 2.3.0, Python 3.13.14, HTTPS/Basic в режиме read-only. Проверки SQL и
  coordinator QueryInfo для собственных запросов подтвердили source, tags,
  роль Memory NONE, catalog/schema/timezone и свойства сессии. Переопределение
  каталога, зоны и свойства в managed контексте не меняет следующий stateless
  запрос. Данные не менялись; live connector с extra credentials и вход во
  внешний provider не заявлены. Временная fixture удалена, исходная здорова.

Отмечена только **5.1: 21/37 complete, 16 осталось**. Далее 5.2: единый
auth adapter для none/Basic/JWT/certificate. Блокеров и действий пользователя
нет. Main, версия пакета и draft PR не изменены.

## 2026-12-17 — 5.2: аутентификация none, Basic, JWT и сертификат

- Режим выбирается через `TRINO_AUTH_MODE`; прежняя конфигурация без
  этой настройки по-прежнему включает Basic при наличии пароля, иначе none.
  Basic login можно задать отдельно через `TRINO_AUTH_USER`; пользователь
  SQL остаётся `TRINO_USER`. Выбранный метод использует адаптер официального
  драйвера. JWT требует токен, certificate — доступную согласованную пару PEM
  с незашифрованным ключом. Несовместимые настройки и HTTP с секретами
  отклоняются при запуске. OAuth2/Kerberos/GSSAPI остаются в 5.3–5.4.
- TLS проверяет координатора, явный CA имеет приоритет. `.netrc` не
  подмешивает настройки на запросе или redirect. Authorization и TLS client
  certificate не передаются другому origin. HTTP 401 и сбой TLS дают
  безопасные категории; JWT и пароль (включая Base64 Basic) скрыты в
  диагностике. Read-only по умолчанию и явный opt-in full сохранены.

Проверки:

- 17 целевых [проверок конфигурации](../../../tests/test_config.py) и
  [протокола](../../../tests/test_protocol_contract.py): фабрика, конфликты,
  отсутствие JWT/PEM, локальная проверка пары и запрет implicit netrc.
  Семь [MCP/stdio TLS и HTTP wire-тестов](../../../tests/test_mcp_authentication.py):
  legacy и explicit Basic, раздельные логин и SQL user, отказ без повторной
  отправки, signed JWT и скрытие секрета, обязательная клиентская TLS-пара,
  отсутствие client cert на чужом nextUri, none и безопасный отказ при
  конфликтующей конфигурации. Полный `pytest -q`: **592 passed / 32.92 s**.
  Ruff check, Ruff format (92 файла), mypy (15 модулей),
  `uv lock --check --offline` и `git diff --check` прошли.
- [Live-отчёт](../../../docs/evidence/authentication-profiles-trino-484.json):
  **40/40** через публичный MCP stdio на двух disposable Trino 484, driver
  0.341.0, MCP 2.3.0, Python 3.13.14. Explicit none по loopback HTTP и Basic
  по HTTPS с частным CA подтверждены для stateless и managed запросов,
  прежний inferred Basic — для legacy query. Неверный пароль, несовпадающий
  login, none на защищённом coordinator и недоверенный CA отвергнуты.
  Аудит нашёл один контрольный запрос и ноль отправок для отклонённых вызовов.
  Данные не менялись. JWT и client certificate подтверждены только на wire,
  отдельный live hostname mismatch не проверен. Временные стенды удалены,
  исходный Trino остался healthy.

Отмечена только **5.2: 22/37 complete, 15 осталось**. Далее 5.3: OAuth2 через
официальный драйвер с ленивым входом и контрактными проверками challenge/refresh.
Блокеров и действий пользователя нет. Main, версия пакета и draft PR не изменены.

## 2026-12-17 — 5.3: OAuth2 через официальный драйвер

- OAuth2 включается явно через `TRINO_AUTH_MODE=oauth2` поверх HTTPS.
  Драйвер создаёт адаптер при первом запросе, а не при discovery или открытии
  managed session. Браузер разрешается отдельно: `TRINO_OAUTH2_OPEN_BROWSER=true`.
  Если без браузера вход невозможен, MCP возвращает
  `TRINO_OAUTH2_LOGIN_REQUIRED` с инструкцией без URL или токена.
- Официальный OAuth2 flow отвечает только на Bearer challenge с HTTP 401.
  Получение токена и все polling nextUri ограничены TLS origin координатора,
  протокольными маршрутами и бюджетом запроса. Для отклонённого 401 вызова
  допустим один повтор того же запроса с токеном; у 403, сетевого сбоя или
  повторного отказа такого повтора нет. Переход на другой origin и подмена
  маршрутов браузера и опроса отклоняются. Ошибки provider заменяются
  безопасной диагностикой; выданные токены скрываются и в предупреждениях Trino.

Проверки:

- 107 [проверок конфигурации](../../../tests/test_config.py), включая шесть
  OAuth2 проверок: требование HTTPS, несовместимость с другими credentials,
  проверка opt-in и безопасные значения по умолчанию.
- 12 [MCP/stdio TLS сценариев](../../../tests/test_mcp_oauth2.py) с официальным
  драйвером 0.341.0 и локальным wire-координатором: discovery без запросов
  и браузера, opt-in, token polling, кэш и обновление после 401, отказ без
  provider и при 403, единственный повтор даже при втором 401, отказ при
  redirect, чужом token URL/nextUri и подмене маршрутов. Ошибки, предупреждения
  и stderr не раскрывают токены, callback URL и сообщения provider. Браузер
  заменён заглушкой, в том числе проверена изоляция stdout его процесса.
- Полный `pytest -q`: **610 passed / 37.26 s**. Ruff check, Ruff format (94 файла),
  mypy (16 модулей), `uv lock --check --offline` и `git diff --check` прошли.
  Внешний OAuth2 provider и live Trino с OAuth2 не проверялись. Это
  ограничение явно отмечено в [матрице](../../../docs/compatibility-matrix.md).

Отмечена только **5.3: 23/37 complete, 14 осталось**. Далее 5.4: Kerberos и
GSSAPI как необязательные зависимости. Блокеров и действий пользователя
нет. Main, версия пакета и draft PR не изменены.

## 2026-12-18 — 5.4: optional Kerberos и GSSAPI

- Выбранный `TRINO_AUTH_MODE` передаёт principal, service, hostname override,
  mutual mode, preemptive mode, delegation и CA bundle соответствующему
  адаптеру официального драйвера. SQL user остаётся отдельной настройкой.
  Точка подключения требует HTTPS с проверкой сертификата. Сервис по
  умолчанию — `HTTP`; для прямого Trino 484 mutual mode — `optional`,
  поскольку координатор не возвращает завершающий Negotiate token.
  Preemptive и delegation выключены. Read-only default и opt-in full сохранены.
- `tools/list` и `get_capabilities` не загружают optional backends. Перед
  созданием соединения проверяются выбранный Python/native backend,
  явно заданный `KRB5_CONFIG` и нативные credentials. Без них сервер
  возвращает `TRINO_AUTH_DEPENDENCY_ERROR` или `TRINO_AUTHENTICATION_ERROR`
  до SQL и не переключает метод входа. Нативный hook может продолжить обмен
  после 401 Negotiate только для того же HTTPS statement; 403, redirect
  и потеря ответа после отправки токена не приводят к повторной отправке SQL.

Проверки:

- 9 новых [проверок настроек](../../../tests/test_config.py) и 20
  [MCP/stdio TLS сценариев](../../../tests/test_mcp_negotiate_auth.py) для
  обоих режимов. Проверены адаптеры и изоляция SQL user; отсутствующие Python
  и native dependencies, неверный KRB5_CONFIG, отсутствие и истечение
  билета; ошибки нативного hook без SQL; 401 challenge, 403, redirect и
  потеря ответа на аутентифицированный запрос. Контрактные тесты используют
  фиктивные credentials и локальный TLS fixture, stderr и MCP не раскрывают
  диагностические данные. Сетевой сбой сохраняет свою категорию.
- Три чистых окружения CPython 3.13.14 arm64 macOS, установка
  `uv sync --locked --no-dev --no-editable`: база (43 пакета) без обоих
  нативных стеков; extra `kerberos` (48 пакетов) импортирует
  requests_kerberos/spnego/gssapi/krb5; extra `gssapi` (47 пакетов)
  импортирует requests_gssapi/gssapi/krb5. Это проверка установки и загрузки
  модулей. Живой вход через Kerberos/GSSAPI realm остаётся
  `unverified` в [матрице](../../../docs/compatibility-matrix.md);
  реальные билеты, инфраструктура и внешняя БД не использовались.
- Полный `pytest -q`: **639 passed / 51.85 s**. Ruff check, Ruff format
  (96 файлов), mypy (17 модулей), `uv lock --check --offline`,
  strict OpenSpec validation и `git diff --check` прошли.

Отмечена только **5.4: 24/37 complete, 13 осталось**. Далее 5.5:
проверка direct/spooled encodings, response headers и negotiated errors
без повторной отправки SQL. Блокеров и действий пользователя нет.

## 2026-12-18 — 5.5: direct и spooled результаты

- `TRINO_RESULT_ENCODING` сохраняет direct по умолчанию и явно включает
  `json`, `json+lz4` или `json+zstd`. Отсутствие выбранного codec отклоняется
  до SQL. Прямой ответ от coordinator без несовместимого negotiation
  используется как есть. Несовпадающие response header/envelope и
  повреждённый сегмент дают явный `RESULT_ENCODING_ERROR` без переотправки.
- Валидатор проверяет размеры/число строк при наличии, распаковку и
  дублирующиеся JSON-ключи в каждом сегменте. Нормализованные raw rows идут
  в прежний драйверный путь с теми же колонками, session updates, warnings,
  лимитами и точными temporal codecs. Текущая страница проверяется целиком
  в пределах wire/decode caps; SQL и следующие страницы остаются у драйвера.
- Сегменты и ACK используют отдельную HTTP-сессию без открытых в SQL
  соединении credentials, TLS client cert или session headers. Допускаются
  собственные download/ack маршруты coordinator и отдельно разрешённые HTTPS
  origins. Проверяется CA; чужой URL/redirect отклоняется. Flows 5.1–5.4
  и legacy read-интерфейс сохранены.

Проверки:

- 6 новых [проверок конфигурации](../../../tests/test_config.py) и 13
  [MCP/stdio TLS сценариев](../../../tests/test_mcp_spooled_results.py).
  Прямой fallback, inline/remote и все три формата совпадают по значениям
  и типам; сохранены timestamp(12), DECIMAL, VARBINARY, вложенный MAP,
  лимит строк legacy tool, warnings и изменения свойств managed session.
  Дублирующиеся ключи, несовпадающий формат, запрещённый storage и redirect
  отклоняются. На wire fixture у каждого отклонённого full-mode DDL один
  POST; TLS storage и ACK не получают Basic или Trino extra credentials.
- [Обезличенный отчёт](../../../docs/evidence/spooling-trino-484.json) и
  [harness](../../../scripts/trino_mcp_spooling_smoke.py): 27 MCP stdio
  вызовов на disposable Trino 484, driver 0.341.0, TLS/Basic, локальный
  SeaweedFS через COORDINATOR_PROXY. Для всех четырёх вариантов одинаковые
  72 строки и 7 колонок, точные temporal values, лимит 5 строк и managed
  timezone. Координатор подтвердил negotiated encoding; wire checks
  прочитали и подтвердили 18 удалённых сегментов, из них 12 сжаты,
  плюс отдельные inline сегменты всех трёх форматов. Стенд удалён,
  исходный Trino остался healthy. Внешний storage, worker redirect и
  SSE-C отдельно не заявлены как live-совместимые.
- Полный `pytest -q`: **658 passed / 53.89 s**; целевой прогон config,
  result protocol и spooling: **161 passed / 7.94 s**. Ruff check,
  Ruff format (101 файл), mypy (20 модулей), `uv lock --check --offline`,
  strict OpenSpec validation и `git diff --check` прошли.

Отмечена только **5.5: 25/37 complete, 12 осталось**. Далее 6.1:
request/query deadlines, включая очередь, планирование и освобождение
ресурсов. Блокеров и действий пользователя нет.

## 2026-12-18 — 6.1: общие и сетевые таймауты

- Общий монотонный бюджет `execute` начинается до ожидания worker и
  включает проверку SQL, получение сессии, запросы и чтение результата.
  Coordinator по-прежнему получает `query_max_run_time` с учётом
  очереди и планирования. Каждый HTTP-обмен ограничен собственным
  бюджетом и остатком общего; чтение не получает новый лимит на каждом
  фрагменте ответа. Redirect, обмен авторизации и загрузка сегментов
  учитывают остаток бюджета.
- Ошибки `TRINO_QUERY_TIMEOUT` и `TRINO_REQUEST_TIMEOUT` сохраняют доступный
  query ID. Terminal error coordinator остаётся нативной ошибкой. При
  возможной отправке full-mode SQL без терминального ответа указывается
  `outcome_unknown`; таймаут служебной проверки драйвера блокирует
  дальнейшую отправку SQL. Cleanup получает отдельный короткий бюджет
  для попытки DELETE известного запроса и освобождения соединения.
  Не подтверждённая после отправки managed операция инвалидирует сессию.
- Занятая сессия сохраняет немедленный отказ, независимые сессии остаются
  доступными. Открытие и закрытие сессий больше не занимают поток MCP,
  ожидание worker ограничено. Legacy read tools, read-only default и
  точность temporal values сохранены.

Проверки:

- 9 [MCP/stdio HTTP сценариев](../../../tests/test_mcp_statement_deadlines.py)
  и 2 [проверки очереди worker](../../../tests/test_worker_deadline.py).
  Воспроизведены таймауты первого ответа, неполного тела и следующей
  страницы, общий бюджет нескольких быстрых запросов, busy/другая сессия,
  освобождение слота, один DELETE при известном query ID, отсутствие
  повторной отправки full-mode SQL, остановка после timeout проверки версии
  драйвера и сохранение нативного EXCEEDED_TIME_LIMIT. Оба ожидания worker
  ограничены и не запускают просроченную работу.
- [Обезличенный отчёт](../../../docs/evidence/statement-deadlines-trino-484.json)
  и [harness](../../../scripts/trino_mcp_deadline_smoke.py), disposable
  Trino 484, driver 0.341.0, HTTPS/Basic, MCP stdio. Resource group
  с concurrency 0 удерживала только два целевых read-only SELECT.
  Общий бюджет 2 с: TRINO_QUERY_TIMEOUT за **2,020 с**. Сетевой
  бюджет 0,45 с: TRINO_REQUEST_TIMEOUT за **0,479 с**. В каждом случае
  аудитор подтвердил один submission, состояние QUEUED, совпадающий
  query ID, завершение FAILED/USER_CANCELED и нулевое время планирования.
  Старый handle инвалидирован, новый успешно выполнил контрольный SELECT.
  Записи не выполнялись; временный стенд удалён, исходный Trino остался healthy.
- Финальный `pytest -q`: **669 passed / 86.78 s**. Целевой прогон deadline,
  OAuth2 и spooling: **36 passed / 27.12 s**. Ruff check, Ruff format
  (106 файлов), mypy (22 модуля), `uv lock --check --offline`,
  strict OpenSpec validation и `git diff --check` прошли.

Отмечена только **6.1: 26/37 complete, 11 осталось**. Далее 6.2: связывание
MCP cancellation и disconnect с реальной отменой исполняющегося SQL.
Блокеров и действий пользователя нет.

## 2026-12-18 — 6.2: отмена MCP-вызова и disconnect

- Настоящее `notifications/cancelled` или EOF останавливает опрос и
  связывает MCP-вызов с последним известным `nextUri` координатора. Один
  DELETE может быть отправлен отдельным HTTP transport, пока SQL worker ждёт
  GET. Общая очередь SQL workers не задерживает этот transport. Другой
  origin и redirect не получают DELETE; неполный ответ не стирает прежний
  валидный адрес.
- Курсор закрывает его worker, отменённый managed handle инвалидируется.
  Если открыта транзакция, cleanup даёт уже запущенному DELETE ограниченное
  время завершиться перед попыткой rollback. Отказ DELETE выдаёт безопасную
  диагностику в stderr. Отмена не гарантирует rollback или безопасный повтор.
  Нативный Kerberos/GSSAPI cleanup не переиспользует токен из другого запроса.
  Схемы и ограничения read tools, read-only default и явный full opt-in
  сохранены.

Проверки:

- 9 [сценариев MCP stdio](../../../tests/test_mcp_statement_cancellation.py):
  уведомление, EOF и обычный read tool; DELETE во время открытого GET,
  независимый read, освобождение session slot, неправильный и повторный ID;
  HTTP 500/307, чужой origin, неизвестный nextUri и неполный terminal 200.
  На отклонённых DELETE в stderr нет SQL, URL, тела либо причины MCP.
  Целевой прогон вместе с [контрактами read tools](../../../tests/test_server.py):
  **26 passed / 6.22 s**.
- [Отчёт живой проверки](../../../docs/evidence/statement-cancellation-trino-484.json)
  и [harness](../../../scripts/trino_mcp_cancellation_smoke.py), одноразовый
  Trino 484, драйвер 0.341.0, HTTPS Basic. Пять ограниченных read-only
  запросов: managed/stateless execute и legacy query через уведомление,
  managed/stateless execute через EOF. Каждый отправлен один раз и переведён
  из RUNNING в FAILED/USER_CANCELED за **0,125–0,247 с** после сигнала,
  раньше таймаутов HTTP/SQL 8/12 с. Другая managed сессия ответила до и
  после; оба процесса с EOF завершились штатно. Записей не выполнялось,
  временный стенд удалён, исходный Trino остался healthy. Внешние провайдеры
  OAuth2, Kerberos и GSSAPI не использовались для живой проверки отмены.
- Финальный `pytest -q`: **678 passed / 99.28 s**. Ruff check, Ruff format
  (109 файлов), mypy (23 модуля), `uv lock --check --offline`,
  strict OpenSpec validation и `git diff --check` прошли.

Отмечена только **6.2: 27/37 complete, 10 осталось**. Далее 6.3:
классификация ошибок выполнения, `outcome_unknown` и wire-проверки
деталей coordinator. Блокеров и действий пользователя нет.

## 2026-12-18 — 6.3: диагностика выполнения и неопределённый исход

- Ошибки `execute` сохраняют `isError` и прежние пять полей. Нативный
  терминальный отказ сохраняет имя, числовой код и query ID Trino. Локальная
  диагностика различает явный HTTP-отказ, сбой подключения до SQL,
  потерю ответа и отсутствие терминального подтверждения. Из ответа HTTP
  в диагностику попадает статус, без тела или адреса.
- Для возможной записи, изменения состояния или запроса в открытой
  транзакции потеря ответа после возможной отправки даёт
  `outcome_unknown`; сервер не повторяет SQL. Урезанный до терминального
  ответа `execute` сообщает `TRINO_RESULT_INCOMPLETE` независимо от
  режима. Подтверждение терминальной страницы и подтверждение изменения
  состояния транзакции проверяются отдельно.
- Следующая страница с чужим query ID не подменяет нативную диагностику
  исходного запроса. Для legacy binding отказ служебного DEALLOCATE
  не заменяет ID и неопределённый исход основного EXECUTE. Схемы
  read tools, read-only default и явный full opt-in сохранены.

Проверки:

- 19 [сценариев MCP stdio](../../../tests/test_mcp_execution_errors.py):
  отказ собственного координатора 401/403 на POST и после принятия запроса,
  ответ шлюза 502, отказ подключения до отправки, потеря POST/GET для
  DML/DDL/CALL и managed SET, потеря чтения в обоих режимах, лимиты
  незавершённого результата, терминальная нативная ошибка после update
  count, чужой ID и сбой DEALLOCATE. Проверены категории, доступные ID/код,
  отсутствие сырого тела/URL в диагностике и ровно одна отправка оператора.
  Новый файл: **19 passed / 6.73 s**. Целевой набор с opaque results,
  prepared SQL, транзакциями, deadlines и cancellation: **80 passed / 24.20 s**.
- Это контрактные проверки на loopback HTTP с официальным драйвером.
  Фактическое применение INSERT/COMMIT перед потерей ответа, отказ
  DELETE и поздняя терминальная ошибка в соответствующем сценарии
  остаются в 6.4. Внешние базы и OAuth/Kerberos provider не использовались.
- Финальный `pytest -q`: **697 passed / 70.58 s**. Ruff check, Ruff format
  (110 файлов), mypy (23 модуля), `uv lock --check --offline`,
  strict OpenSpec validation и `git diff --check` прошли.

Отмечена только **6.3: 28/37 complete, 9 осталось**. Далее 6.4:
потерянный ответ после записи и COMMIT, отказ DELETE и поздний terminal error.
Блокеров и действий пользователя нет.

## 2026-12-18 — 6.4: потеря подтверждения записи и COMMIT

- Отказ DELETE или потеря его ответа фиксируются безопасным предупреждением
  и после SQL timeout, когда MCP-клиент сам не отменял вызов. Сохраняются
  исходные причина ошибки, query ID и `outcome_unknown`; сервер не повторяет
  запрос или DELETE и не сообщает об успешном rollback.
- Если лимит результата оставил известное продолжение запроса внутри
  открытой транзакции, managed handle инвалидируется. Он не принимает
  COMMIT, даже когда DELETE и попытка ROLLBACK не получили подтверждения.

Проверки:

- 5 [новых сценариев MCP stdio](../../../tests/test_mcp_write_ambiguity.py)
  с независимым чтением состояния: потерян первый или финальный ответ на
  применённый INSERT, потерян ответ на COMMIT, отказ DELETE при явной
  отмене и поздний нативный отказ после промежуточного update count.
  Каждый оператор отправлен ровно один раз; проверены видимые строки,
  нативный код/ID, отсутствие гарантии rollback и приватных данных в stderr.
- [Отказ и обрыв DELETE](../../../tests/test_mcp_statement_deadlines.py)
  после таймаута сохранили исходную ошибку, а
  [лимит внутри транзакции](../../../tests/test_mcp_session_cleanup.py)
  сохранил неизвестный исход и не отправил COMMIT с закрытым handle.
  Вместе с проверками отмены и транзакций: **42 passed / 28.17 s**.
- [33 живые проверки](../../../docs/evidence/ambiguous-write-trino-484.json)
  за 1,82 с [сценарием](../../../scripts/trino_mcp_ambiguous_write_smoke.py).
  Одноразовый Trino 484, драйвер 0.341.0, stdio MCP 2.3.0, доверенный
  HTTPS/Basic, Hive с локальным файловым metastore на tmpfs. Дочерний HTTP
  adapter скрыл по одной настоящей терминальной странице GET для
  autocommit INSERT и COMMIT; в COMMIT был реальный Trino clear header.
  У каждой операции один исходящий POST, одна запись FINISHED в
  независимом аудите и совпавший query ID. MCP вернул
  `TRINO_RESPONSE_LOST/outcome_unknown`; SELECT из отдельного подключения увидел
  первую строку сразу и вторую только после COMMIT. Транзакция исчезла,
  старый handle закрыт, контрольный SELECT сработал. Собственный schema,
  контейнер и runtime удалены; исходный Trino остался healthy.
  Повтор с заданными фиктивными HTTP/SOCKS proxy подтвердил прямой loopback.
- Финальный `pytest -q`: **705 passed / 77.25 s**. Ruff check, Ruff format
  (112 файлов), mypy (23 модуля), `uv lock --check --offline`,
  strict OpenSpec validation и `git diff --check` прошли.

Отмечена только **6.4: 29/37 complete, 8 осталось**. Далее 6.5:
точные границы строк и UTF-8 bytes с metadata, binary и composite keys.
Блокеров и действий пользователя нет.

## 2026-12-18 — 6.5: точные лимиты строк и UTF-8 размера

- При достижении границы учтены метаданные, уже полученные драйвером.
  Окончательный компактный JSON учитывает длину счётчика строк, разделители,
  статистику, предупреждения, update type/count, completion и причину
  усечения. Финальный расчёт удаляет только целые строки с конца; число
  сериализаций метаданных не растёт вместе с числом удалённых строк.
- Если метаданные завершённого оператора не помещаются, возвращается
  `TRINO_RESULT_LIMIT` с query ID и сообщением о завершении оператора.
  Без подтверждения сохраняется `TRINO_RESULT_INCOMPLETE/outcome_unknown`.
  При открытой транзакции с непрочитанным продолжением handle закрыт
  даже при отказе DELETE и ROLLBACK; COMMIT не отправлен.
- [8 проверок точной границы](../../../tests/test_result_budget_boundaries.py)
  независимо измеряют компактный UTF-8 на лимите и на один байт ниже.
  Счётчик меняет ширину на 10 и 100; проверены legacy и execute, уменьшение
  предварительной статистики, рост предупреждений и update_count=0.
  [5 MCP stdio сценариев](../../../tests/test_mcp_result_budgets.py) проверяют
  VARBINARY, двоичные и составные ключи MAP, слишком большую первую строку
  и поздние update/warnings/completion. Добавлены
  [2 случая отказа отмены](../../../tests/test_mcp_session_cleanup.py) при
  превышении размера начальных и поздних метаданных. SQL идёт только
  в loopback wire fixture; нового живого запуска нет.
- Целевые проверки лимитов и совместимости: **79 passed / 9.23 s**.
  Финальный `pytest -q`: **720 passed / 79.56 s**. Ruff check, Ruff format
  (114 файлов), mypy (23 модуля), `uv lock --check --offline`,
  strict OpenSpec validation и `git diff --check` прошли. Матрица:
  LIMIT-contract, SQL-05, ENC-10, MCP-04 и VER-08.

Отмечена только **6.5: 30/37 complete, 7 осталось**. Далее 6.6:
параллельная нагрузка, квоты и очистка при shutdown. Блокеров нет.

## 2026-12-18 — 6.6: общая параллельность и штатное завершение

- Выделен отдельный пул: до 40 операций Trino и до 80 одновременно
  выполняющихся и ожидающих вызовов на сервер. Эти поля публикует
  `get_capabilities`. При переполнении возвращается `TRINO_SERVER_BUSY`;
  срок ожидания входит в существующий дедлайн. Stdio не зависит от
  занятых SQL-потоков. Фоновая очистка освобождает до четырёх подключений
  параллельно, не занимая слоты Trino или независимой отмены.
- [Burst через MCP stdio](../../../tests/test_mcp_concurrency_stress.py):
  пиковые 2 активных операции, 5 допущенных, 3 отказа до SQL. Проверены
  контексты двух managed ID, stateless и legacy query, квота клиента,
  занятый ID, отзывчивый discovery, восстановление слотов и request timeout
  ожидающего open_session без расходования квоты сессий.
- [Насыщенный stdin EOF](../../../tests/test_mcp_shutdown_stress.py)
  с настоящим SDK, драйвером и loopback HTTPS Basic: 3 активных и 3
  ожидающих операции, ping отвечает до снятия блокировки SQL. Получены
  3 DELETE до освобождения страниц, в том числе отказ HTTP 500 с безопасным
  предупреждением, и по одному ROLLBACK для трёх раздельных транзакций.
  Нет COMMIT, повторов или запуска очереди; процесс завершился с кодом 0.
  Raw stdout — JSON-RPC, пароли в обычном и Basic виде, SQL, URI и тело
  отказа не попали в stdout/stderr/errors. Отдельно проверены
  [одновременные idle rollback](../../../tests/test_mcp_session_cleanup.py)
  и [ошибки аргументов legacy tools](../../../tests/test_server.py) без
  исходных значений. Это контрактные проверки штатного EOF, без нового
  запуска настоящего Trino или проверки принудительного завершения.
- Целевые проверки MCP, deadlines и сессий: **75 passed / 28.28 s**.
  Финальный `pytest -q`: **726 passed / 81.92 s**. Ruff check, Ruff format
  (116 файлов), mypy (23 модуля), `uv lock --check --offline`,
  strict OpenSpec validation и `git diff --check` прошли. Матрица:
  LOAD-contract, SES-05/06, MCP-01/05/06 и VER-07/08.

Отмечена только **6.6: 31/37 complete, 6 осталось**. Далее 7.1:
полный read-only/full live corpus на одноразовом Trino и обновление матрицы.
Блокеров нет.

## 2026-12-18 — 7.1: повторный полный корпус Trino 484

- [Сводка и версии](../../../docs/evidence/live-corpus-trino-484.json),
  [команды](../../../docs/live-corpus.md). Код MCP из `a501bbb`: официальный
  driver 0.341.0, MCP 2.3.0, Python 3.13.14. Только одноразовые профили на
  локальном Docker socket. Shared HTTPS Basic + TPCH/Memory: foundation
  13 сценариев (4 ожидаемых connector ограничения), публичный read-only/full
  SQL 29 сценариев / 278 проверок; внутренние проверки statement 94 и native 107.
  Конфигурация 72, начальный контекст и состояние сессии 114, prepare 45,
  транзакции Memory 55, очистка 46. Для очистки аудит ROLLBACK теперь ограничен
  уникальным source; этот прогон не принимает прежнюю историю за свой rollback.
- 147 вызовов MCP для scalar/recursive/MAP/opaque и ещё 14 raw MAP probes.
  Новый [native opaque smoke](../../../scripts/trino_mcp_opaque_native_smoke.py)
  прошёл 20 проверок: точное значение и typed NULL для P4/KdbTree, нативная
  ошибка P4 MAP key, шесть отказов read-only/legacy до отправки SQL.
- [Hive rollback](../../../scripts/trino_mcp_hive_rollback_smoke.py): 33 проверки.
  Каждая запись затронула одну строку; независимый SELECT видел первую только
  после COMMIT. Две другие строки остались невидимыми после явного ROLLBACK
  и после close_session; Trino подтвердил ровно один COMMIT и два ROLLBACK.
  Таблица и схема удалены. Повтор потери ответа: 33 проверки, реальные
  INSERT и COMMIT без повторов; MCP вернул неопределённый исход.
- Basic/none — 40 проверок, deadlines — 2 сценария, cancellation — 5.
  Spooling — 35 MCP-вызовов на direct/json/lz4/zstd, одинаковые 72×7
  значения, 18 загруженных сегментов, 12 сжатых. Legacy query везде
  вернул первые 5 строк. При том же лимите direct execute не имел terminal
  proof; три spooled формата завершились с усечением. В каждом профиле
  один нативный TABLE_NOT_FOUND (46), ID совпал; ошибок бэкенда не скрывали.
- Все принадлежащие прогонам контейнеры, сеть спулинга, хранилище и runtime
  удалены. Исходный контейнер остался healthy, Docker context не менялся.
  Матрица отдельно помечает непроверенные live OAuth2, Kerberos/GSSAPI,
  JWT/mTLS и внешний storage; hostname mismatch подтверждён только
  локальным TLS MCP контрактом. Обязательных открытых known-gap/failed
  пунктов корпуса 7.1 нет.
- `pytest -q`: **727 passed / 84.93 s**. Ruff check и format (119 файлов),
  mypy (23 модуля), `uv lock --check --offline`, strict OpenSpec и
  `git diff --check` прошли. Сводка проверена на отсутствие endpoint,
  credentials, query IDs и идентификаторов тестовых ресурсов.

Отмечена только **7.1: 32/37 complete, 5 осталось**. Далее 7.2:
сопоставимое повторное сравнение с Akko. Блокеров нет.

## 2026-12-18 — 7.2: сопоставимый live-прогон с Akko

- [Обезличенный JSON](../../../docs/evidence/akko-comparison-trino-484.json),
  [отчёт и воспроизведение](../../../docs/comparison.md#current-checkout-comparison).
  Checkout `408fac7` (версия пакета 0.1.1) и Akko 0.10.2: у обоих CPython
  3.13.14, официальный драйвер 0.341.0, MCP 2.3.0, SQLGlot 30.40.0.
  Новый [runner](../../../scripts/trino_mcp_akko_comparison.py) использовал
  один disposable Trino 484, те же HTTPS Basic и CA, TPCH `tiny`. SQL
  подтвердил общий начальный контекст: `tpch`, без схемы, UTC.
- На сервер: 1 `tools/list` и 19 сопоставимых вызовов MCP (15 принимают
  SQL, включая EXPLAIN и две ожидаемые ошибки; 4 получают метаданные).
  Наш сервер прошёл 105 проверок, Akko — 106. Фактические отправки SQL
  координатору отдельно не считали; замеров времени не было.
- Точные DECIMAL и BIGINT, duplicate columns, nested и 12-значные
  temporal, метаданные и план прошли. На номинальных 10 строках/8192 байтах
  оба вернули первые 10 из 100 строк и отбросили массив, превышающий бюджет.
  Структурный JSON и JSON-текст измеряются по-разному. Отдельно зафиксированы
  представления binary/MAP и зоны и разница ошибок: наш MCP ставит
  `isError`, Akko возвращает `kind: table`/`read_only` в теле.
- Сверены идентичность набора кейсов и счётчики JSON, проверено отсутствие
  секретов и идентификаторов fixture, в JSON нет SQL, сырых ответов или
  stderr. Одноразовый контейнер вместе с runtime удалён; исходный контейнер
  остался healthy, Docker context не изменился. Внешние базы не использовали.
- `pytest -q`: **727 passed / 82.48 s**. Ruff check и format (120 файлов),
  mypy (23 модуля), offline lock check, strict OpenSpec и
  `git diff --check` прошли. Синтаксис команд воспроизведения проверен.

Отмечена только **7.2: 33/37 complete, 4 осталось**. Далее 7.3:
воспроизводимая CI-матрица Python 3.11–3.14. Блокеров нет.

## 2026-12-18 — 7.3: матрица Python 3.11–3.14

[Workflow](../../../.github/workflows/ci.yml) запускается при push и pull request
на Ubuntu 24.04 x86_64. Версии CPython и uv зафиксированы, оба actions привязаны к
коммитам, uv проверяется по SHA-256. Каждый job запускает `uv sync --locked --group dev`,
проверяет версию Python и отсутствие `requests_kerberos`, `requests_gssapi`,
`gssapi` и `krb5`. Ruff, mypy и полный pytest выполняются в каждом job.
Для pytest оставлены только PATH, временный HOME, CI и loopback NO_PROXY: у
тестов нет пользовательских Trino settings, прокси и внешних credentials.

Локальные окружения macOS arm64 (исходники `453dac7`) и
[GitHub Actions](https://github.com/wa-pis/just-another-mcp-trino/actions/runs/50233820428) на Ubuntu 24.04 x86_64 (`bbbc2e1`, 4/4 jobs)
использовали `uv 0.11.23` без auth extras. Во всех прошли `python -m pytest -q`,
`ruff check .`, `ruff format --check .` и `mypy`:

| CPython | pytest macOS arm64 | pytest Ubuntu x86_64 |
| --- | --- | --- |
| 3.11.15 | 727 passed / 101.29 s | 727 passed / 194.86 s |
| 3.12.13 | 727 passed / 101.33 s | 727 passed / 178.84 s |
| 3.13.14 | 727 passed / 101.10 s | 727 passed / 148.53 s |
| 3.14.6 | 727 passed / 107.71 s | 727 passed / 168.64 s |

`actionlint 1.7.12`, `uv lock --check --offline`, strict OpenSpec и
`git diff --check` прошли. Pytest использует локальные loopback HTTP/HTTPS
fixtures, временные сертификаты и заглушки провайдеров. Эти проверки не
присваивают live-статус внешней OAuth2, Kerberos/GSSAPI или другой интеграции.

Отмечена только **7.3: 34/37 complete, 3 осталось**. Далее 7.4:
README, конфигурационные примеры и migration. Блокеров нет.

## 2026-12-18 — 7.4: руководство, примеры и миграция

- Обновлены [README](../../../README.md), [шаблон](../../../.env.example),
  [настройка подключения](../../../docs/configuration.md),
  [JSON-кодеки](../../../docs/result-codecs.md) и
  [миграция с 0.1.1](../../../docs/migration.md). Матрица содержит DOC-live
  с границами прогона. Документация сохраняет read-only default и явный
  `full`, отличает результат чтения от подтверждения SQL, описывает
  изоляцию сессий, квоты, COMMIT/ROLLBACK и отказ от слепого повтора.
- Команды из разобранных TOML/JSON конфигураций Codex и Claude Desktop
  запущены через MCP stdio с `uv run --locked` из checkout `45e1c36`.
  **59 проверок, 25 вызовов MCP и один `tools/list`** на disposable Trino 484
  (HTTPS Basic, тестовый CA). Проверены `timestamp(12)` со всеми цифрами,
  отрицательная DATE с параметром, явный `--env-file` и приоритет окружения.
  Без флага файл не загрузился. В read-only запись отклонена; даже в full
  legacy query не создал таблицу. В собственном namespace Memory прошли
  CREATE/INSERT/SELECT/DROP; `update_count=1`, следующий SELECT вернул 42.
  Сессия TPCH выполнила транзакцию чтения с COMMIT, вернула `[[25]]` для
  `count(*)`, закрылась и отказала по прежнему ID.
- Проверены именно команды запуска из конфигураций, без редактирования
  настроек GUI. Собственная схема и одноразовый стенд удалены; исходный
  контейнер остался healthy, Docker context не изменился. Внешние базы
  и провайдеры авторизации не использовались.
- Проверены 178 локальных ссылок, 13 якорей, 6 JSON, один TOML и 7 shell
  snippets; шаблон загрузился в реальные Settings с режимами read-only
  и direct. `pytest` для CLI, конфигурации, точности и MCP execute/sessions:
  **151 passed**. Ruff check/format, mypy, offline lock check, strict OpenSpec
  и `git diff --check` прошли.
- Gitleaks 8.30.1 с полной редакцией значений проверил Git-индекс и историю
  refs: одно и то же совпадение `generic-api-key` вручную сверено с обычным
  предложением в журнале 7.3; подтверждённых секретов не обнаружено.
  Среди путей Git нет реальных dotenv, ключей, сертификатов или runtime.
  `.env.example` содержит только шаблон, `.env` и `.env.full` игнорируются.

Отмечена только **7.4: 35/37 complete, 2 осталось**. Далее 7.5:
версия, wheel/sdist и проверки чистой установки. Блокеров нет.

## 2026-12-18 — 7.5: дистрибутивы 0.2.0

- Исходники `10a6c54`, `uv 0.11.23`, `uv build --no-sources`: собраны
  `just_another_mcp_trino-0.2.0-py3-none-any.whl` и
  `just_another_mcp_trino-0.2.0.tar.gz`. Сверены имя, версия, Python >=3.11,
  entry point, extras и 23 исходных модуля; в архивах нет tests, runtime
  или пользовательской конфигурации. Пакеты не опубликованы.
- [Скрипт](../../../scripts/check_package_artifacts.sh) устанавливает каждый
  артефакт в отдельное окружение вне checkout с базовыми зависимостями и
  хешами из `uv.lock`, без dev-зависимостей и auth extras. `uv pip check`
  и [MCP smoke](../../../scripts/trino_installed_package_smoke.py) проверяют
  точку входа, установку без editable-режима, `timestamp(12)`, отказ записи до SQL в
  read-only, native CREATE/INSERT в `full`, `update_count` и редактирование
  ошибки по wire. Все 8 установок на macOS arm64 и все 8 на Ubuntu 24.04 x86_64
  прошли: CPython 3.11.15, 3.12.13, 3.13.14, 3.14.6. На Ubuntu также прошли
  pytest, Ruff и mypy во всех четырёх [заданиях CI](https://github.com/wa-pis/just-another-mcp-trino/actions/runs/50247853805).
- Дополнительно оба финальных артефакта на macOS arm64, CPython 3.13.14,
  отдельно прошли по **32 проверки, 11 вызовов MCP и одному `tools/list`**
  через установленный CLI на disposable Trino 484, HTTPS Basic с проверкой
  CA. Проверены точный `timestamp(12)`, отказ DDL по умолчанию и через legacy
  query в full; в своём Memory namespace прошли CREATE, INSERT с
  `update_count=1`, SELECT со значением 42 и DROP. Namespace, контейнер и
  его runtime удалены; исходный контейнер и Docker context не изменились.
- Локально **727 passed / 92.57 s**; Ruff check и format (123 файла), mypy
  (23 модуля), offline lock check, actionlint 1.7.12, `sh -n`, strict OpenSpec
  и `git diff --check` прошли. Границы live/contract — в
  [матрице](../../../docs/compatibility-matrix.md#python-и-поставка).

**36/37 задач выполнено.** Осталась итоговая сверка 7.6: draft PR и пауза
автоматизации. Блокеров нет.

## 2026-12-18 — 7.6: итоговая сверка

- Сверены proposal, design, семь specs и VER-01–VER-10. Уточнены нативный
  `START TRANSACTION`, поведение `execute` без terminal response и границы
  cleanup при штатном MCP EOF. Строгая валидация OpenSpec прошла; все 21
  отчёт в `docs/evidence` разобраны как JSON. В корпусе 7.1 подтверждены
  29 публичных SQL-сценариев (278 проверок) и видимые эффекты Hive:
  один COMMIT и два ROLLBACK. Отчёт 7.2 отдельно фиксирует 19 сопоставимых
  MCP-вызовов на сервер без выводов о производительности.
- В [матрице](../../../docs/compatibility-matrix.md#границы-итогового-прогона)
  нет обязательных открытых known-gap/failed. Версия 0.2.0 проверена на
  Trino 484, включая обе чистые установки на живом HTTPS Basic стенде.
  Успешная внешняя авторизация и внешние способы получения spooled
  сегментов остаются live-unverified. Ограничения Memory, VARIANT и MAP
  отражены отдельно от возможностей MCP. Тестовые записи были только
  в собственных namespace одноразовых стендов.
- [CI для 0.2.0](https://github.com/wa-pis/just-another-mcp-trino/actions/runs/50247853805):
  4/4 задания, 727 тестов в каждом, по два package smoke в каждом; локальные
  Ruff, mypy и offline lock check повторно прошли. Проверка Gitleaks 8.30.1
  индекса и истории refs повторила только прежнее ложное совпадение в 7.3.
  В Git нет пользовательского dotenv, приватных ключей, runtime-файлов
  или архивов поставки. Публичной публикации не было.
- [Draft PR №1](https://github.com/wa-pis/just-another-mcp-trino/pull/1)
  открыт в приватном репозитории и прикреплён к чату. Проверены `OPEN`,
  `isDraft=true`, base `main` и head `codex/full-trino-compatibility`.
  После отправки и проверки этого checkpoint автоматизация ставится на
  паузу в Codex; результат проверяется в самом расписании.

**37/37 задач выполнено; обязательных блокеров нет.**
