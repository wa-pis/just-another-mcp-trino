# Контракт протокола Trino 484

База проверки: официальный trino-python-client 0.341.0, Python 3.13,
настоящий драйвер поверх локального HTTP fixture. Live-проверки используют
Trino 484, проверяемый TLS и Basic через настоящий MCP stdio. Контрактные
проверки не заменяют live-проверку конкретного connector.

## Расширения через публичный HTTP session

Выбранный driver 0.341.0 не объявляет PARAMETRIC_INTERVAL, VARIANT_BINARY и PATH, не сохраняет
SQL path и не обрабатывает X-Trino-Set-Path. Изолированные расширения в
[protocol.py](../src/just_another_mcp_trino/protocol.py) используют публичный
аргумент connect(http_session=...) и методы requests.Session. Глобальные классы
и private API драйвера не изменяются; auth, TLS, polling, поддерживаемые headers
и получение страниц остаются ответственностью официального драйвера.

**ResultSession уже подключён к основной фабрике.** Он добавляет
PARAMETRIC_INTERVAL и VARIANT_BINARY к statement-запросам своего coordinator. Это сохраняет
qualifier/precision в metadata и полную дробь interval до передачи в raw codec.
Без negotiation coordinator округляет day-time interval до миллисекунд, в том
числе внутри ARRAY/ROW/MAP; преобразование готового Python-значения потерянные
цифры не восстановит. VARIANT_BINARY сохраняет declared variant и точные base64
metadata/value bytes для явного raw wrapper. VARIANT capability с JSON fallback
не используется. Поддержка SQL state включается отдельно для managed full.

Публичный response hook успешных statement pages проверяет duplicate JSON field
names до driver json.loads. MAP composite/opaque ключи могут иметь одинаковый
Java object-to-string текст: их молчаливое объединение запрещено. Такие страницы
дают representation error с доступным query ID/типом. Обычные bytes response
остаются прежними; invalid/empty и HTTP error ответы обрабатывает driver.
По умолчанию фабрика выбирает direct JSON: ResultSession удаляет
`X-Trino-Query-Data-Encoding`, который driver 0.341.0 иначе может объявить даже
при `encoding=None`. Незапрошенные сегменты отклоняются до декодирования и
сетевого запроса. В 5.5 добавлен явный `TRINO_RESULT_ENCODING`:
`direct`, `json`, `json+lz4` или `json+zstd`.

При выбранном spooling ответ может содержать прямые строки, если coordinator
не включил spooling. Явная кодировка в response header и в envelope должна
совпадать с запрошенной. Декодер проверяет объявленные размеры, число строк
при его наличии, JSON и дублирующиеся ключи, в том числе внутри MAP в inline
и загруженных сегментах. Значения из корректных сегментов передаются драйверу
как raw JSON rows того же query page. Заголовки обновления сессии, ID,
предупреждения, ошибки coordinator и типы колонок идут по обычному тракту.
Отказ согласования или доступа к сегменту не вызывает повтор SQL.

Сегменты загружаются отдельной HTTP-сессией без SQL credentials, cookies,
`.netrc` и клиентского сертификата. Обычные download/ack маршруты coordinator
разрешены автоматически; внешний storage и его разрешённые redirects требуют
точного HTTPS origin из `TRINO_SPOOLING_ALLOWED_ORIGINS`. Проверяется тот же
CA; используются только допустимые заголовки из сегмента. Пределы — 32 MiB
на один segment до и после распаковки, 64 MiB суммарно и 64 сегмента на
страницу. Подтверждение GET отправляется после проверки страницы; при его
сетевом сбое coordinator очищает сегмент по TTL. Проверка не имитирует
доставку результата, если сегмент не прочитан.

[Контракт MCP/stdio](../tests/test_mcp_spooled_results.py) проверяет
сравнение direct и всех трёх кодировок, управляемые заголовки, ошибки
согласования и сетевые границы. [Live-отчёт Trino 484](evidence/spooling-trino-484.json)
отдельно подтверждает inline и `COORDINATOR_PROXY` на локальном S3-совместимом
хранилище. Внешний облачный storage, реальный worker redirect и SSE-C
на этом стенде не проверялись.

Каждый connection получает отдельный ResultSession. Фабрика явно переносит
проверку TLS в session.verify: официальный driver не применяет connect(verify=...)
к переданному http_session. Проверены verify=true, путь к частному CA и cleanup
при ошибке создания/закрытия connection. Session освобождается в finally;
max_attempts=1 не допускает автоматического повторного submission драйвером.

Capabilities добавляются только на /v1/statement и дочерние endpoints своего
origin. Redirect за эту границу удаляет добавленные capabilities; для managed
full дополнительно удаляются все X-Trino-* headers. Scoped IPv6 с исходным `%en0` и URL-формой `%25en0`
сопоставляется по одному RFC 6874 delimiter; произвольный URL не unquote-ится,
другой интерфейс остаётся другим origin. Проверки не требуют внешнего адреса.

**В managed full ResultSession сохраняет состояние контекста.** Он объявляет PATH
вместе с другими capabilities, хранит SQL path как непрозрачный текст и передаёт
X-Trino-Path на следующие запросы той же сессии. Catalog, schema, session
properties, roles и authorization updates сначала собираются по query ID.
После успешной последней страницы adapter передаёт поддерживаемые headers
драйверу и сохраняет PATH и Original-Roles. Ошибка, недействительный ответ и
отмена до подтверждения не применяют отложенное состояние. При одновременных
SET и CLEAR одного свойства применяется CLEAR; смена или сброс authorization
user очищает прежние роли, а сброс удаляет Original-User и Original-Roles.
Original-Roles передаётся только пока действует смена пользователя.
Эти headers не передаются за пределы statement endpoints того же origin.
У read-only, stateless и старых read tools прежний контракт. Отдельный
SqlPathSession остаётся в исходных wire-проверках.

## Аутентификация и TLS

Сервер выбирает один режим при запуске. Для Basic, JWT и сертификата он
передаёт в `connect` соответствующий объект из
[официального драйвера 0.341.0](https://github.com/trinodb/trino-python-client/blob/0.341.0/trino/auth.py):
`BasicAuthentication`, `JWTAuthentication` или `CertificateAuthentication`.
OAuth2 использует обёртку, которая создаёт `OAuth2Authentication` при первом
реальном запросе в рамках подключения.
`TRINO_AUTH_USER` задаёт логин Basic, а `TRINO_USER` — пользователя запроса
Trino. В режиме `none` адаптер аутентификации не создаётся. Если режим не
задан, наличие `TRINO_PASSWORD` выбирает `basic`, отсутствие — `none`.

Аутентификация и дополнительные учётные данные требуют HTTPS. При проверке
сертификата координатора используется доверенный CA по умолчанию или явно
настроенный `TRINO_CA_BUNDLE`. В режиме `certificate` файлы
`TRINO_CLIENT_CERT` и `TRINO_CLIENT_KEY` задают отдельную клиентскую пару в
формате PEM с незашифрованным ключом. Пара проверяется при запуске.
Отсутствующие параметры и сочетания разных методов отклоняются до обращения
к Trino. `.netrc` не подменяет выбранный метод. Authorization и клиентский
сертификат не передаются на другой origin при redirect или nextUri.
Ответ 401, для которого нет поддерживаемого способа входа, выдаёт безопасную
ошибку аутентификации. Настройки перечислены в [руководстве по настройке](configuration.md#способ-входа-и-доверие-tls).

OAuth2 включается явно через `TRINO_AUTH_MODE=oauth2`. Сервер использует
[интерактивный flow Trino](https://trino.io/docs/current/security/oauth2.html#authorization-code-flow)
через официальный драйвер и не запрашивает вход при старте или `tools/list`.
URL открытия браузера и получения токена должны указывать на HTTPS origin
координатора. При разрешённом входе координатор перенаправляет браузер на
страницу провайдера. Браузер может открыться только в ответ на запрос входа
от координатора и при `TRINO_OAUTH2_OPEN_BROWSER=true`. Если нужен вход без
такого разрешения, сервер возвращает инструкцию без URL и токена.

После поддерживаемого HTTP 401 драйвер может один раз повторить тот же запрос
с новым токеном. При 403, сетевом сбое или иной ошибке OAuth2 не повторяет SQL.
Получение и повторный опрос token endpoint ограничены временем запроса и
HTTPS origin координатора; redirect на этих HTTP-вызовах отклоняется.
В стандартной установке токены кэшируются в памяти адаптера одного
подключения с учётом имени хоста и пользователя. Если доступен отдельно установленный системный keyring,
драйвер может сохранять токены между запусками. Режим не принимает client ID
и secret для client credentials flow. Живая проверка с внешним провайдером
OAuth2 пока не проводилась.

Режимы `kerberos` и `gssapi` используют `KerberosAuthentication` и
`GSSAPIAuthentication` официального драйвера с одноимёнными extras пакета.
Они требуют HTTPS и координатор с
[настроенным Kerberos](https://trino.io/docs/current/security/kerberos.html).
Отдельные зависимости и действующий билет проверяются при первом подключении
к Trino, до отправки SQL. `tools/list` работает независимо от этих проверок.

Билет получают заранее через `kinit`. Нативная библиотека читает конфигурацию
`KRB5_CONFIG` и кеш `KRB5CCNAME` из окружения процесса. При необходимости
`TRINO_KERBEROS_PRINCIPAL` выбирает клиентский principal, а имя сервиса и хост
задают principal координатора. Сервис по умолчанию — `HTTP`, а GSSAPI
берёт хост из `TRINO_KERBEROS_HOSTNAME_OVERRIDE` или `TRINO_HOST`.
По умолчанию взаимная аутентификация проверяет токен, если он есть.
[Координатор Trino 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/security/KerberosAuthenticator.java#L152-L165)
не возвращает завершающий Negotiate token; проверка TLS остаётся обязательной.
Отправка токена до challenge и делегирование выключены. Настройки не принимают содержимое keytab;
при отсутствии нужных зависимостей или билета сервер объясняет причину и
не пробует другой метод входа. Оба адаптера проверены на Trino 484
с локальным MIT KDC; внешний realm в
[этот прогон](evidence/codex-pypi-020-auth-trino-484.json) не входил.

## Инвентаризация headers и capabilities

Настройки запуска передаются в параметры официального драйвера. Он отправляет
`TRINO_SOURCE` как `X-Trino-Source`, `TRINO_CLIENT_TAGS` как
`X-Trino-Client-Tags`, `TRINO_ROLES` как `X-Trino-Role`,
`TRINO_SESSION_PROPERTIES` как `X-Trino-Session`, `TRINO_TIMEZONE` как
`X-Trino-Time-Zone` и `TRINO_EXTRA_CREDENTIALS` как
`X-Trino-Extra-Credential`. Свойства и дополнительные учётные данные передаются
парами имя–значение; драйвер экранирует значения. Именованную роль указывают
без обёртки `ROLE{…}`. Семантику заголовков определяет
[протокол Trino](https://trino.io/docs/current/develop/client-protocol.html#client-request-headers).

Заголовок `X-Trino-Extra-Credential` содержит секреты для коннектора и требует
HTTPS. Настройки не предоставляют произвольных HTTP-заголовков. Managed и
stateless вызовы получают одинаковую исходную конфигурацию; `open_session`
может переопределить начальные каталог, схему, часовой пояс и отдельные
свойства сессии. См. [начальный контекст](mcp-sessions.md#начальный-контекст).

| Контракт Trino 484 | Драйвер 0.341.0 | Доказательство / следующая задача |
| --- | --- | --- |
| Catalog/schema set headers | Применяет | Managed full: wire и Trino 484, обновление после успешной последней страницы |
| Set/Clear-Session | Применяет | Wire: URL-кодирование, приоритет CLEAR и отсутствие обновления после отказа; SET/RESET подтверждены на Trino 484 |
| SET TIME ZONE / LOCAL | Через Set/Clear-Session time_zone_id | Wire-проверка обновления и сброса; отдельного Set-Time-Zone header нет |
| Set-Role | Применяет | Wire: передача и очистка при смене пользователя. Trino 484: NONE/ALL без grants; catalog-specific Memory role не поддерживается |
| Added/Deallocated-Prepare | Применяет, имена хранит в закодированном виде | Managed full: обновления после успешной последней страницы, очистка устаревшего HTTP-заголовка после удаления |
| Set/Reset-Authorization-User, Original-User | Применяет для текущего request | Managed full: переключение и возврат проверены wire через новые cursor'ы. Trino 484: отказ impersonation без изменения пользователя |
| Set-Original-Roles / Original-Roles | Не обрабатывает | Managed full adapter передаёт строку SelectedRole и очищает при RESET; подтверждено wire, не успешным live impersonation |
| Path / Set-Path и capability PATH | Не обрабатывает | Managed full adapter включает PATH и передаёт обновление; wire и Trino 484 подтверждают изоляцию и замену path |
| Started/Clear-Transaction при ручном SQL | Не обновляет состояние автоматически | Managed full: ResultSession сохраняет ID и учитывает CLEAR даже при нативной ошибке завершения |
| NUMBER, PARAMETRIC_DATETIME, SESSION_AUTHORIZATION | Объявляет | Проверен фактический request header; это не сертификация всех значений NUMBER |
| PARAMETRIC_INTERVAL | Не объявляет сам | Production ResultSession добавляет capability; negotiation-off/on wire proof и точные raw interval(12) |
| VARIANT / VARIANT_BINARY | Не объявляет сам | Production ResultSession включает только VARIANT_BINARY; точный parquet-variant raw wrapper, nested/null и scoped redirects проверены в 2.4 |

Драйвер хранит карту подготовленных запросов в DBAPI-соединении. Trino 484
кодирует имена и значения в `X-Trino-Added-Prepare` и имена в
`X-Trino-Deallocated-Prepare`; значение может содержать сжатое представление
`$zstd:…`. В managed full ResultSession собирает добавления и удаления по ID
запроса и передаёт заголовки драйверу после успешной последней страницы. Имена
остаются закодированными, значения передаются драйверу без распаковки, удаления
применяются после добавлений. Ошибка или потерянный ответ не применяют
отложенные изменения. Карта остаётся у драйвера.

При создании курсора драйвер копирует `X-Trino-Prepared-Statement` в заголовки
по умолчанию `requests.Session`. После удаления последнего имени следующий
запрос драйвера не заполняет этот заголовок и мог унаследовать устаревшее
значение. Поэтому после подтверждённого удаления ResultSession убирает только
значение по умолчанию; оставшиеся имена драйвер передаёт сам. Та же обработка
действует для служебных prepared statements драйвера в managed full при
привязке параметров через его прежний путь PREPARE/EXECUTE/DEALLOCATE.

SET TIME ZONE использует обычное свойство time_zone_id. Coordinator отдаёт
Set-Session либо Clear-Session; Session.getTimeZoneKey отдаёт этому свойству
приоритет над исходным X-Trino-Time-Zone. Неизменный исходный header UTC
не означает потерю нового timezone; дополнительный adapter здесь не нужен.

В 0.341.0 публичный `connection.start_transaction()` и ручной
`cursor.execute("START TRANSACTION ...")` имеют разные контракты. Для ручного
SQL драйвер не обновляет ID. Managed full использует публичный HTTP hook и
сохраняет нативный SQL, включая опции изоляции и доступа. Нет обращения к
внутреннему состоянию драйвера или к контекстному менеджеру DBAPI.

На statement endpoints своего origin ResultSession передаёт
`X-Trino-Transaction-Id` с `NONE` до начала или после очистки. Присутствие
заголовка сообщает [Trino 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/HttpRequestSessionContextFactory.java),
что клиент поддерживает транзакции. Значения `X-Trino-Started-Transaction-Id`
и `X-Trino-Clear-Transaction-Id` собираются по query ID. Новый ID применяется
только после успешной последней страницы. Координатор выставляет `CLEAR`
до завершения [COMMIT](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/CommitTask.java)
или [ROLLBACK](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/RollbackTask.java),
поэтому `CLEAR` в подтверждённом ответе с ошибкой очищает ID и сохраняет
нативную ошибку. Ошибка без `CLEAR` оставляет прежний ID.

При потере подтверждения MCP возвращает `outcome_unknown` и больше не
отправляет SQL по этому ID сессии. Драйвер работает с `max_attempts=1`;
автоматического повтора SQL или COMMIT нет. Если обработчик завершает
сессию с известным активным ID, он один раз выполняет нативный `ROLLBACK`
через курсор на том же подключении. Подтверждение требует успешной последней
страницы с `X-Trino-Clear-Transaction-Id`. При потере ответа локальные ресурсы
всё равно освобождаются, и сессия не восстанавливается с новым подключением.

Если входной поток MCP закрывается во время запроса, HTTP-запрос, который
уже начался, успевает вернуть ответ или ошибку. Дальнейший опрос прекращается;
`cursor.close()` в потоке выполнения отменяет запрос по известному `nextUri`.
Затем освобождается аренда подключения и становится возможен откат. Отмена
курсора и сам откат — разные HTTP-операции; ответ на отмену не подтверждает
откат. При истечении срока активная операция сохраняет свою аренду до
завершения. См. [контракт очистки](mcp-sessions.md#закрытие-и-очистка).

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
и не доказательство spooled equivalence; отдельные MAP/opaque probes приведены ниже.
Два [scalar wire tests](../tests/test_scalar_contract.py) проверяют 38 columns
с values и typed NULL через две страницы и настоящий MCP subprocess.

[Recursive live report](evidence/recursive-trino-484.json): 5 SELECT cases,
31/31 проверок через direct driver и MCP. ARRAY/ROW сохраняют порядок, duplicate,
quoted/unnamed fields, NULL, пустые массивы и timestamp(12). Настоящий qdigest
остаётся raw base64 рядом с корректно преобразованными VARBINARY/timestamp;
семантический sketch decoder не заявлен.

[Managed full wire tests](../tests/test_mcp_session_state.py) проверяют SQL и
следующие HTTP headers через subprocess MCP и официальный драйвер.
[Четыре HTTP/DBAPI-сценария](../tests/test_managed_protocol.py) проверяют
отложенное применение headers, приоритет CLEAR, ошибки протокола и redirect.
[Live report](evidence/managed-session-state-trino-484.json) подтверждает 114
проверок с Trino 484, включая USE, SET/RESET, TIME ZONE LOCAL, замену SQL path,
изоляцию и нативный отказ impersonation. Успешная смена authorization user
и передача Original-Roles проверены только на wire fixture.

[MCP/wire сценарии подготовленных запросов](../tests/test_mcp_prepared.py) и
[сценарий на Trino 484](../scripts/trino_mcp_prepared_smoke.py) относятся к 4.4;
область и порядок воспроизведения описаны в [контракте сессий](mcp-sessions.md).

[MCP/wire сценарии транзакций](../tests/test_mcp_transactions.py) проверяют
точный SQL, идентификаторы до и после подтверждения, ошибку с CLEAR и отсутствие
повторной отправки. Отдельный [сценарий на Trino 484](../scripts/trino_mcp_transactions_smoke.py)
описан в [контракте транзакций](mcp-sessions.md#транзакции).

[MCP/wire сценарии очистки](../tests/test_mcp_session_cleanup.py) и
[сценарий на Trino 484](../scripts/trino_mcp_session_cleanup_smoke.py) относятся
к 4.6: освобождение подключений, нативный `ROLLBACK` и отказ при неизвестном
исходе очистки.

Fixtures tests/support/wire.py строят страницы, headers, QueryError, raw-ответы
и разрыв соединения с записью запросов. tests/support/mcp.py запускает настоящий
MCP-клиент, удаляя внешние TRINO_* настройки перед локальным подключением.
Существующие end-to-end тесты не переписаны.

## Источники

- [ProtocolHeaders Trino 484](https://github.com/trinodb/trino/blob/484/client/trino-client/src/main/java/io/trino/client/ProtocolHeaders.java)
- [StatementClientV1 Trino 484](https://github.com/trinodb/trino/blob/484/client/trino-client/src/main/java/io/trino/client/StatementClientV1.java)
- [Применение обновлений в JDBC 484](https://github.com/trinodb/trino/blob/484/client/trino-jdbc/src/main/java/io/trino/jdbc/TrinoConnection.java)
- [SET SESSION AUTHORIZATION task 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/SetSessionAuthorizationTask.java)
- [Заголовки prepared statements в Trino 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/protocol/ExecutingStatementResource.java)
- [PreparedStatementEncoder Trino 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/protocol/PreparedStatementEncoder.java)
- [Client protocol Trino 484](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/develop/client-protocol.md)
- [Interval metadata negotiation 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestProtocolUtil.java)
- [Interval serialization 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestJsonEncodingUtils.java)
- [Python driver constants 0.341.0](https://github.com/trinodb/trino-python-client/blob/0.341.0/trino/constants.py)
- [Python driver processing 0.341.0](https://github.com/trinodb/trino-python-client/blob/0.341.0/trino/client.py)
- [Public requests.Session hook](https://github.com/trinodb/trino-python-client/blob/0.341.0/README.md#custom-requests-session)
- [SET TIME ZONE task 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/SetTimeZoneTask.java)
- [Session timezone precedence 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/Session.java)

## MAP и VARIANT negotiation, checkpoint 2.3–2.4

[MAP report](evidence/map-trino-484.json) содержит 92/92 MCP calls в двух profiles
и 14 raw probes, включая четыре доказанных wire collisions ARRAY/ROW/MAP/VARIANT.
[MAP wire tests](../tests/test_map_contract.py) проверяют 14 типов колонок и NULL,
а также duplicate errors на первой/поздней странице, в том числе nested MAP.
[Response guard tests](../tests/test_result_protocol.py) проверяют escaped duplicate
keys, неизменность valid bytes, JSON text, scope/status, privacy и query context.

[Opaque report и протокол VARIANT](opaque-compatibility.md) описывают base64/WKT/JSON
encodings, NUMBER и точный raw Parquet Variant. Контрактные проверки
[test_opaque_results.py](../tests/test_opaque_results.py) подтверждают negotiation
VARIANT_BINARY без VARIANT, scoped origin/redirects, nested SQL NULL/variant-null
и явный отказ неверному declared VARIANT format. Семантический decoder и полная
spooled/compressed equivalence этим checkpoint не заявляются.


## Metadata и terminal proof, checkpoint 2.5

Для внутреннего `TrinoClient.execute_statement` подключён отдельный optional
collector к тому же публичному ResultSession response hook. Сначала проходит
lossless guard, затем сохраняются только metadata по query ID; SQL, headers и
nextUri не удерживаются. Legacy read path не включает этот collector и оставляет
прежний QueryResult/output schema. Новый StatementResult описан в
[контракте результатов операторов](statement-results.md).

В driver 0.341.0 доступны cursor.update_type, rowcount, warnings и query_id,
но _update_state заменяет update metadata значением None на странице без поля,
а warnings устанавливаются только из исходного POST. Публичного cursor.finished
нет. Collector сохраняет last-present update_type/count (в том числе null/0),
объединяет warningCode/code/name/message в порядке первого появления и фиксирует
успех только успешной страницей без nextUri. Доступ через cursor._query не нужен.
При параметрах PREPARE/EXECUTE/DEALLOCATE получают разные IDs: результат выбирается
по публичному cursor.query_id, а helper metadata не смешиваются с пользовательскими.
Хранилище ограничено 32 IDs; неизвестный/вытесненный ID всегда not_confirmed.

[38 metadata cases](../tests/test_execution_metadata.py) и
[22 driver/wire cases](../tests/test_statement_results.py) подтверждают nullable
count, GET warnings, late QueryError, empty terminal, helper-ID isolation,
redaction и byte budget. Driver может prefetch terminal до выдачи первой строки:
поэтому truncation rows и completion — отдельные факты. При terminal proof
bounded statement возвращает completed; до proof внутренний raw path даёт
outcome_unknown и cleanup предпринимает cancel без гарантии rollback.

[Live report](evidence/statement-trino-484.json): 8 internal cases / 94 checks,
Memory CREATE/INSERT0/INSERT2/DROP, точные temporal/binary SELECT и controlled
CALL собственного запроса. CALL metric columns не превращаются в affected count.
Публичного execute tool на этом этапе ещё нет; live warnings были пусты.
Общая сетевая error taxonomy/cancellation lifecycle и spool equivalence остаются
отдельными tasks 6.x/5.5.
