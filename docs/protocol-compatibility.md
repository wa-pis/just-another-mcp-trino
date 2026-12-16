# Контракт протокола Trino 484

База проверки: официальный trino-python-client 0.341.0, Python 3.13,
настоящий драйвер поверх локального HTTP fixture. Live-проверки используют
Trino 484, проверяемый TLS и Basic через настоящий MCP stdio. Контрактные
проверки не заменяют live-проверку конкретного connector.

## Расширения через публичный HTTP session

Выбранный driver 0.341.0 не объявляет PARAMETRIC_INTERVAL и PATH, не сохраняет
SQL path и не обрабатывает X-Trino-Set-Path. Изолированные расширения в
[protocol.py](../src/just_another_mcp_trino/protocol.py) используют публичный
аргумент connect(http_session=...) и методы requests.Session. Глобальные классы
и private API драйвера не изменяются; auth, TLS, polling, поддерживаемые headers
и получение страниц остаются ответственностью официального драйвера.

**ResultSession уже подключён к основной фабрике.** Он добавляет только
PARAMETRIC_INTERVAL к statement-запросам своего coordinator. Это сохраняет
qualifier/precision в metadata и полную дробь interval до передачи в raw codec.
Без negotiation coordinator округляет day-time interval до миллисекунд, в том
числе внутри ARRAY/ROW/MAP; преобразование готового Python-значения потерянные
цифры не восстановит. Расширение не объявляет PATH, VARIANT или VARIANT_BINARY,
не декодирует значения и не сохраняет SQL-состояние.

Каждый connection получает отдельный ResultSession. Фабрика явно переносит
проверку TLS в session.verify: официальный driver не применяет connect(verify=...)
к переданному http_session. Проверены verify=true, путь к частному CA и cleanup
при ошибке создания/закрытия connection. Session освобождается в finally;
max_attempts=1 не допускает автоматического повторного submission драйвером.

Capability добавляется только на /v1/statement и дочерние endpoints своего
origin. Redirect за эту границу удаляет только добавленную capability, сохраняя
остальные driver headers. Scoped IPv6 с исходным `%en0` и URL-формой `%25en0`
сопоставляется по одному RFC 6874 delimiter; произвольный URL не unquote-ится,
другой интерфейс остаётся другим origin. Проверки не требуют внешнего адреса.

**SqlPathSession пока проверен отдельно и не подключён к фабрике.** Интеграция
SQL path и совмещение capabilities относятся к 4.3. Adapter хранит path одного
connection как непрозрачный текст, объявляет PATH, применяет успешный
X-Trino-Set-Path и отправляет X-Trino-Path только своим statement endpoints.
Пустое обновление сохраняется; ошибочный или не-JSON ответ не меняет состояние.
Redirect удаляет добавленные path headers; другие connection и внешние endpoints
их не получают. Наличие этого adapter не означает готовность managed sessions.

## Инвентаризация headers и capabilities

| Контракт Trino 484 | Драйвер 0.341.0 | Доказательство / следующая задача |
| --- | --- | --- |
| Catalog/schema set headers | Применяет | Wire-проверка следующего запроса |
| Set/Clear-Session | Применяет | Значения URL-decoded, удаление проверено |
| SET TIME ZONE / LOCAL | Через Set/Clear-Session time_zone_id | Wire-проверка обновления и сброса; отдельного Set-Time-Zone header нет |
| Set-Role | Применяет | Wire-проверка следующего запроса |
| Added/Deallocated-Prepare | Применяет при повторном использовании cursor | Новый cursor может повторно отправить устаревший header из HTTP defaults; known-gap для 4.4 |
| Set/Reset-Authorization-User, Original-User | Применяет | Переключение и возврат проверены |
| Set-Original-Roles / Original-Roles | Не обрабатывает | known-gap; проверить при 4.3/5.1 |
| Path / Set-Path и capability PATH | Не обрабатывает | SqlPathSession проверен отдельно; production integration в 4.3 |
| Started/Clear-Transaction при ручном SQL | Не обновляет состояние автоматически | known-gap для 4.5; публичный transaction API проверен отдельно |
| NUMBER, PARAMETRIC_DATETIME, SESSION_AUTHORIZATION | Объявляет | Проверен фактический request header; это не сертификация всех значений NUMBER |
| PARAMETRIC_INTERVAL | Не объявляет сам | Production ResultSession добавляет capability; negotiation-off/on wire proof и точные raw interval(12) |
| VARIANT / VARIANT_BINARY | Не объявляет | Не объявлять до decoder/raw-контракта в 2.4 |

Отдельный wire case выявляет stale prepared header: новый cursor после DEALLOCATE
может сохранить старое значение в defaults requests.Session. Повторное
использование cursor обрабатывает очистку корректно; выбор lifecycle и проверка
этого случая обязательны при интеграции управляемых сессий.

SET TIME ZONE использует обычное свойство time_zone_id. Coordinator отдаёт
Set-Session либо Clear-Session; Session.getTimeZoneKey отдаёт этому свойству
приоритет над исходным X-Trino-Time-Zone. Неизменный исходный header UTC
не означает потерю нового timezone; дополнительный adapter здесь не нужен.

Ручной cursor.execute(START TRANSACTION) и connection.start_transaction() имеют
разные контракты в 0.341.0. Только сохранения connection недостаточно для
заявления о transaction SQL; wire fixture фиксирует transaction ID публичного
API до COMMIT и очистку после подтверждения. Потеря ответа при max_attempts=1
не приводит к повторному submission. Managed MCP lifecycle остаётся в плане.

## Проверки и воспроизведение

    .venv/bin/python -m pytest -q tests/test_protocol_contract.py tests/test_interval_protocol.py tests/test_result_session_client.py
    .venv/bin/python -m pytest -q tests/test_read_literal_precision.py tests/test_sql.py
    .venv/bin/python scripts/trino_scalar_smoke.py
    .venv/bin/python scripts/trino_recursive_smoke.py

Первая команда: **47 passed** — 23 исходных protocol cases, 20 interval cases,
включая два scoped IPv6, и 4 проверки production session/TLS/cleanup. Interval
fixtures проверяют negotiation off/on, metadata, 12 цифр в scalar/ARRAY/ROW/MAP,
отрицательные scalar/NULL, страницы, errors без повторного SQL и redirects.
Это точные wire-контракты; они не сертифицируют полный набор MAP-ключей.

Read-only policy продолжает проверять AST по allowlist, затем отправляет исходный
проверенный token span без внешних комментариев и завершающих `;`. Это сохраняет
DECIMAL literal и его scale: генерация SQLGlot через `.sql()` могла заменить
DECIMAL '1.23' на CAST с default scale=0. Семь regression cases и общий policy
corpus проверяют сохранение текста и отказ небезопасному SQL. Неизвестная новая
грамматика interval CAST по-прежнему получает отказ до сети; native full SQL
относится к 3.2, разрешения read-only не расширены.

[Scalar live report](evidence/scalar-trino-484.json): **30/30 MCP-вызовов**,
15 групп × 2 профиля, 150 scalar columns на профиль, всего 300 значений.
Проверены четыре temporal семейства при каждом P=0..12, точный DECIMAL scale,
scalar границы/NULL и все 13 interval qualifiers. Отдельный stock-driver запрос
подтверждает legacy bare interval metadata и округление до миллисекунд;
production MCP сохраняет qualifier и 12 цифр. Все результаты помещаются как
в cap 100 rows / 100000 bytes, так и в 1 row / 8192 bytes. Это не benchmark
и не доказательство NUMBER/VARIANT, полного MAP corpus или spooled equivalence.
Два [scalar wire tests](../tests/test_scalar_contract.py) проверяют 38 columns
с values и typed NULL через две страницы и настоящий MCP subprocess.

[Recursive live report](evidence/recursive-trino-484.json): 5 SELECT cases,
31/31 проверок через direct driver и MCP. ARRAY/ROW сохраняют порядок, duplicate,
quoted/unnamed fields, NULL, пустые массивы и timestamp(12). Настоящий qdigest
остаётся raw base64 рядом с корректно преобразованными VARBINARY/timestamp;
семантический sketch decoder не заявлен.

Fixtures tests/support/wire.py строят страницы, headers, QueryError, raw-ответы
и разрыв соединения с записью запросов. tests/support/mcp.py запускает настоящий
MCP-клиент, удаляя внешние TRINO_* настройки перед локальным подключением.
Существующие end-to-end тесты не переписаны.

## Источники

- [ProtocolHeaders Trino 484](https://github.com/trinodb/trino/blob/484/client/trino-client/src/main/java/io/trino/client/ProtocolHeaders.java)
- [StatementClientV1 Trino 484](https://github.com/trinodb/trino/blob/484/client/trino-client/src/main/java/io/trino/client/StatementClientV1.java)
- [Client protocol Trino 484](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/develop/client-protocol.md)
- [Interval metadata negotiation 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestProtocolUtil.java)
- [Interval serialization 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestJsonEncodingUtils.java)
- [Python driver constants 0.341.0](https://github.com/trinodb/trino-python-client/blob/0.341.0/trino/constants.py)
- [Python driver processing 0.341.0](https://github.com/trinodb/trino-python-client/blob/0.341.0/trino/client.py)
- [Public requests.Session hook](https://github.com/trinodb/trino-python-client/blob/0.341.0/README.md#custom-requests-session)
- [SET TIME ZONE task 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/SetTimeZoneTask.java)
- [Session timezone precedence 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/Session.java)
