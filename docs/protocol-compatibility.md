# Контракт протокола Trino 484

База проверки: официальный trino-python-client 0.341.0, Python 3.13,
настоящий драйвер поверх локального HTTP fixture. Существующий MCP работает
через stdio. Контрактные проверки не заменяют live-проверку connector.

## Выбор расширения

На 2026-12-16 актуальная опубликованная версия драйвера — 0.341.0.
В ней и в проверенном master нет SQL PATH state, обработки X-Trino-Set-Path
или объявления capability PATH. Поэтому обновление драйвера не закрывает gap.

Решение — небольшой SqlPathSession в protocol.py, передаваемый через публичный
аргумент connect(http_session=...). Он сохраняет только SQL path одного connection,
использует публичные методы requests.Session и не меняет классы драйвера глобально.
Драйвер по-прежнему отвечает за auth, TLS, polling, свои headers и codecs.

Adapter сохраняет path как непрозрачный текст, объявляет PATH, применяет успешный
X-Trino-Set-Path и отправляет X-Trino-Path только statement endpoints своего
coordinator. Пустое обновление сохраняется; ошибочный или не-JSON ответ не меняет
состояние. Redirect за пределы statement endpoint удаляет добавленные headers.
Другие connection и внешние spooled/auth endpoints не получают этот path.

Фабрика подключения должна создавать отдельный adapter для каждого connection
и устанавливать его публичное verify в соответствии с настройками TLS: официальный
драйвер не переносит аргумент connect(verify=...) в уже переданный http_session.
На этом этапе adapter не подключён к основной фабрике; интеграция относится к 4.3.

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
| Path / Set-Path и capability PATH | Не обрабатывает | Изолированный adapter, wire-проверки |
| Started/Clear-Transaction при ручном SQL | Не обновляет состояние автоматически | known-gap для 4.5; публичный transaction API проверен отдельно |
| NUMBER, PARAMETRIC_DATETIME, SESSION_AUTHORIZATION | Объявляет | Проверен фактический request header |
| PARAMETRIC_INTERVAL | Не объявляет | known-gap; включать вместе с точным codec в 2.1 |
| VARIANT / VARIANT_BINARY | Не объявляет | Не объявлять до decoder/raw-контракта в 2.4 |

Наличие capability не означает, что приложение уже проверило все её значения.
Например, без PARAMETRIC_INTERVAL coordinator может округлять interval до
миллисекунд и терять qualifier/precision ещё до получения данных приложением.

Отдельный wire case выявляет stale prepared header: создание нового cursor после
DEALLOCATE может сохранить старое значение в defaults requests.Session. Повторное
использование cursor обрабатывает очистку корректно; выбор lifecycle и проверка
этого случая обязательны при интеграции управляемых сессий.

SET TIME ZONE использует обычное свойство time_zone_id. Coordinator отдаёт
Set-Session либо Clear-Session; Session.getTimeZoneKey отдаёт этому свойству
приоритет над исходным X-Trino-Time-Zone. Поэтому неизменный исходный header
UTC не означает потерю нового timezone. Дополнительный adapter здесь не нужен.

Ручной cursor.execute(START TRANSACTION) и публичный connection.start_transaction()
имеют разные контракты в 0.341.0. Только сохранения connection недостаточно для
заявления о поддержке transaction SQL; wire fixture фиксирует transaction ID
публичного API до COMMIT и его очистку после подтверждения. Отсутствие повторного
submission при потере ответа проверено с max_attempts=1.

## Воспроизведение

    .venv/bin/python -m pytest -q tests/test_protocol_contract.py
    .venv/bin/python -m pytest -q

Fixtures tests/support/wire.py строят страницы, headers, QueryError, raw-ответы
и разрыв соединения с записью запросов. tests/support/mcp.py запускает настоящий
MCP-клиент, удаляя внешние TRINO_* настройки перед локальным подключением.
Существующие end-to-end тесты не переписаны.

## Источники

- [ProtocolHeaders Trino 484](https://github.com/trinodb/trino/blob/484/client/trino-client/src/main/java/io/trino/client/ProtocolHeaders.java)
- [StatementClientV1 Trino 484](https://github.com/trinodb/trino/blob/484/client/trino-client/src/main/java/io/trino/client/StatementClientV1.java)
- [Client protocol Trino 484](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/develop/client-protocol.md)
- [Python driver constants 0.341.0](https://github.com/trinodb/trino-python-client/blob/0.341.0/trino/constants.py)
- [Python driver processing 0.341.0](https://github.com/trinodb/trino-python-client/blob/0.341.0/trino/client.py)
- [Public requests.Session hook](https://github.com/trinodb/trino-python-client/blob/0.341.0/README.md#custom-requests-session)
- [Published driver release](https://pypi.org/project/trino/)

- [SET TIME ZONE task 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/SetTimeZoneTask.java)
- [Session timezone precedence 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/Session.java)
