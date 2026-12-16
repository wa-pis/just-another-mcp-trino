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
