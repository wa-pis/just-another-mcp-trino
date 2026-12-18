# Матрица совместимости с Trino 484

Снимок на 2026-12-18 для **0.2.0**, подготовленной по OpenSpec
`enable-full-trino-compatibility` (`b760250`). Историческая база 0.1.1 (`dace483`)
сохранена для сравнения. Матрица дополнена проверками
scalar/recursive/MAP/opaque результатов задач 2.1–2.4, metadata/completion в 2.5,
публичным stateless MCP execution в 3.1–3.5, начальным контрактом сессий в 4.1,
квотами и сроком жизни в 4.2, изменениями контекста в 4.3, подготовленными
операторами в 4.4, явными транзакциями в 4.5 и их завершением при освобождении
управляемых сессий в 4.6. Настройки подключения и проверка секретов дополнены в 5.1,
режимы аутентификации — в 5.2, OAuth2 — в 5.3, Kerberos/GSSAPI — в 5.4,
spooling — в 5.5, таймауты запросов — в 6.1, отмена MCP-вызовов — в 6.2,
классификация ошибок выполнения — в 6.3, неподтверждённая запись и COMMIT — в 6.4,
ограничения результата — в 6.5, общая параллельность и штатное закрытие — в 6.6.
В 7.1 корпус повторён на текущей реализации: [сводка](evidence/live-corpus-trino-484.json)
и [команды](live-corpus.md). В 7.2 отдельно повторено [сравнение с Akko](comparison.md#current-checkout-comparison).
Foundation write cases используют прямой driver, value probes — read-only MCP,
E-live/N-live — внутренние методы TrinoClient/StatementExecutor. X-live проверяет
публичный stateless execute через stdio на `73e8d3e`. SES-contract и SES-live
отдельно проверяют начальный контекст и владение сессией на этапе 4.1.
SES-limits-contract относится к ограничениям сессий в 4.2; SES-state-contract
и SES-state-live — к SQL-командам контекста в 4.3; SES-prepared-contract и
SES-prepared-live — к подготовленным операторам в 4.4; SES-tx-contract и
SES-tx-live — к явным транзакциям в 4.5; SES-cleanup-contract и SES-cleanup-live —
к освобождению управляемых сессий в 4.6; CON-config-contract и CON-config-live —
к начальным настройкам подключения и защите extra credentials в 5.1;
CON-auth-contract и CON-auth-live — к аутентификации в 5.2,
CON-oauth-contract — к OAuth2 в 5.3, CON-negotiate-contract — к Kerberos/GSSAPI
в 5.4, CON-spool-contract и CON-spool-live — к протоколам результатов в 5.5.
DEADLINE-contract/live относятся к 6.1, CANCEL-contract/live — к 6.2,
ERROR-contract — к 6.3, WRITE-FAULT-contract/live — к 6.4, LIMIT-contract — к 6.5,
LOAD-contract — к 6.6; CORPUS-live — к 7.1; AKKO-live — к 7.2; PY-contract — к 7.3;
DOC-live — к 7.4; PKG-contract и PKG-live — к 7.5.
Строка матрицы не заменяет проверку задачи.

## Версии и границы доказательств

| Компонент | Проверенная база / цель | Граница утверждения |
| --- | --- | --- |
| Сервер | Пакет 0.2.0 (`10a6c54`); историческая база 0.1.1 (`dace483`) | Шесть прежних read tools плюс execute/get_capabilities и open_session/close_session. Direct JSON; одноразовое подключение по умолчанию, повторное использование по `session_id`. На живом стенде проверены stateless full mode, начальный контекст read-only, обновления контекста, подготовленные операторы, явные транзакции и ROLLBACK при освобождении managed full сессий. Квоты и конкуренция проверяются отдельно контрактными тестами. Основной live corpus проверял исходники ветки; PKG-live отдельно проверяет установленный пакет 0.2.0. |
| Trino | 484 | B-live: локальный TPCH `tiny`, HTTPS/Basic через MCP. F-live: отдельная disposable Memory/TPCH/system fixture через прямой driver. Это не сертификат других версий, connector или производственной нагрузки. |
| Официальный Python driver | Установлен `trino==0.341.0`, диапазон проекта `>=0.341,<0.342` | [Релиз 0.341.0](https://pypi.org/project/trino/0.341.0/) объявляет Python >=3.11. Поддержка функции драйвером не означает, что MCP-сервер уже предоставляет её. |
| MCP | Установлен SDK 2.3.0, stdio | Серверный HTTP hosting MCP не входит в этот change. HTTP-протокол Trino рассматривается отдельно. |
| Python рабочего окружения | CPython 3.11.15, 3.12.13, 3.13.14, 3.14.6 | PY-contract: базовый pytest, статические проверки и stdio wire tests из checkout. Версии и среды — в разделе [Python и поставка](#python-и-поставка). PKG-contract: отдельные чистые установки wheel и sdist на тех же версиях. |

Официальные страницы `/current/`, приведённые ниже, при проверке 2026-12-16
помечены **Trino 484**. Для устойчивой привязки доступны исходники документации
[типов в теге 484](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/language/types.md)
и [REST-протокола в теге 484](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/develop/client-protocol.md).
При обновлении целевой версии нужно повторить probes, а не переносить статусы.

## Значения статусов

| Статус | Необходимое доказательство |
| --- | --- |
| `verified-live` | Наблюдаемый результат реального Trino с указанными версиями, connector и конкретным сценарием. |
| `verified-contract` | Unit / fake-coordinator / реальный MCP-driver contract test; среда и границы явно указаны. Это не live-интеграция. |
| `available-unverified` | Возможность есть в документации или существующем пути кода, но нужный сценарий не проверен. |
| `known-gap` | Требуемого API, поведения, codec или необходимого доказательства пока нет; указан следующий acceptance check. |
| `not-available` | Проверенная конфигурация/version/connector действительно не предоставляет возможность; требуется фактическая причина. |
| `protocol-limited` | Подтверждено ограничение wire-представления; сохранённое tagged raw не выдаётся за структурное декодирование. |
| `failed` | Выполненный acceptance check получил неожиданный результат; нужны команда, среда и безопасная диагностика. |

В исходном снимке нет оснований присваивать непроверенному составному ключу
`protocol-limited` или отсутствующему модулю `not-available` только по догадке.
Неоднородная строка явно разделяет доказанную часть и оставшийся gap.

## Существующие доказательства

- **PKG-contract** — [проверка дистрибутивов](../scripts/check_package_artifacts.sh)
  и [MCP stdio smoke](../scripts/trino_installed_package_smoke.py), версия 0.2.0.
  Wheel и sdist устанавливаются в разные чистые окружения вне checkout.
  Проверяются версия, точка входа, зависимости без optional auth extras,
  точный `timestamp(12)`, отказ записи до отправки SQL в read-only и native
  CREATE/INSERT в `full` через локальный HTTP wire fixture. Матрица ниже.
- **PKG-live** — оба установленных артефакта на CPython 3.13.14 (macOS arm64)
  отдельно прошли по 32 проверки, 11 вызовов MCP и одному `tools/list` на
  disposable Trino 484 с HTTPS Basic. Проверены точный `timestamp(12)`, отказ
  записи в read-only и через legacy query даже в full, а также нативные
  CREATE/INSERT/SELECT/DROP в отдельном namespace Memory. INSERT подтвердил
  `update_count=1`, чтение вернуло 42. Эта проверка не заменяет live corpus.
- **CODEX-PYPI-live** — [отчёт прогона](evidence/codex-pypi-020-trino-484.json):
  Codex App Server 0.179.0-alpha.5.1 запустил по stdio пакет 0.2.0 из PyPI.
  На одноразовом локальном Trino 484 с HTTPS Basic в режиме `full` выполнены
  `CREATE SCHEMA`, `CREATE TABLE`, `ALTER TABLE` и `DROP` в каталоге Memory.
  `INSERT` вернул `update_count=2`; две строки подтвердило отдельное подключение.
  `CALL system.runtime.kill_query` завершил собственный тестовый запрос:
  `RUNNING` → `FAILED` с `ADMINISTRATIVELY_KILLED`. Схема и стенд удалены.
  Проверка относится к App Server и этому стенду.
- **CODEX-PYPI-HIVE-live** — [отчёт прогона](evidence/codex-pypi-020-hive-trino-484.json):
  пакет 0.2.0 из PyPI через Codex App Server 0.179.0-alpha.5.1 на отдельном
  Trino 484 с Hive file metastore и HTTPS Basic. В двух управляемых сессиях
  каждый `INSERT` подтвердил одну записанную строку. Независимое подключение
  увидело `[]` до `COMMIT` и `[[1]]` после; до и после `ROLLBACK` — `[[1]]`.
  Trino зарегистрировал один `COMMIT` и один `ROLLBACK` со статусом `FINISHED`.
  Сессии закрыты, явных транзакций не осталось, тестовая схема и стенд удалены.
- **CODEX-PYPI-HIVE-CLOSE-live** — [отчёт прогона](evidence/codex-pypi-020-hive-close-trino-484.json):
  пакет 0.2.0 из PyPI через Codex App Server 0.179.0-alpha.5.1 на отдельном
  Trino 484 с Hive file metastore и HTTPS Basic. После `INSERT` в открытой
  транзакции `close_session` вернул `{"closed": true}`. Trino зарегистрировал
  ровно один `ROLLBACK` со статусом `FINISHED`; открытых транзакций не осталось.
  Независимый `SELECT` увидел прежнюю строку, а новая не сохранилась.
  Повторное использование `session_id` отклонено до отправки SQL в Trino.
- **CODEX-PYPI-HIVE-EOF-live** — [отчёт прогона](evidence/codex-pypi-020-hive-eof-trino-484.json):
  `INSERT` в управляемой сессии выполнен через Codex App Server 0.179.0-alpha.5.1
  и пакет 0.2.0 из PyPI на отдельном Trino 484 с Hive file metastore и HTTPS Basic.
  После контролируемого EOF на `stdin` MCP-процесс завершился с кодом `0`.
  Вызовов `close_session` не было. Trino подтвердил один `ROLLBACK` со статусом
  `FINISHED`. Команд `COMMIT` не было, открытых транзакций не осталось. Независимый `SELECT`
  до и после EOF вернул `[[1]]`: незавершённая вставка не сохранилась.
- **CODEX-PYPI-AUTH-live** — [отчёт прогона](evidence/codex-pypi-020-auth-trino-484.json):
  Codex App Server 0.179.0-alpha.5.1 запустил по stdio пакет 0.2.0 из PyPI
  в `read-only` на двух отдельных локальных Trino 484 с HTTPS и доверенным CA.
  На первом OAuth2 authorization code прошёл через Keycloak 26.4.7: два вызова
  `query` дали два входа, два `execute` в одной управляемой сессии — один
  вход и успешный `close_session`. Тестовый браузерный помощник дошёл до формы
  входа и получил HTTP 200 от callback Trino. При отключённом браузере Codex
  получил ошибку MCP с подсказкой включить вход, помощник не запустился.
  На втором стенде `kerberos` и `gssapi` выполнили по два запроса с билетом
  локального MIT KDC и отказали при пустом кеше. Во всех успешных запросах
  подтверждены `current_user` и версия Trino. Стенды удалены, `trino-local`
  остался в `read-only`.
- **CODEX-PYPI-JWT-MTLS-live** — [отчёт прогона](evidence/codex-pypi-020-jwt-mtls-trino-484.json):
  Codex App Server 0.179.0-alpha.5.1 запустил по stdio wheel 0.2.0 из PyPI
  в `read-only` на двух отдельных локальных HTTPS-стендах Trino 484.
  На каждом `query` и `execute` в управляемой сессии подтвердили
  `current_user` и версию Trino; сессии закрылись.
  На стенде JWT действительный RS256-токен принят. Без токена, при неверном
  `issuer` или `audience` и после истечения срока действия Trino вернул
  HTTP 401. На стенде mTLS доверенный клиентский сертификат принят. Без
  сертификата Trino вернул HTTP 401, а сертификат с тем же именем от
  недоверенного CA был отклонён во время TLS-рукопожатия. В Codex `execute`
  вернул `TRINO_AUTHENTICATION_ERROR` для отказов HTTP 401 и
  `TRINO_TLS_ERROR` для отказа TLS; ни один отказ не вернул ID запроса.
  Стенды удалены, `trino-local` остался в `read-only`.
- **DOC-live** — [README](../README.md), [настройка](configuration.md),
  [миграция](migration.md), [JSON-кодеки](result-codecs.md). В 7.4 разобраны
  конфигурации Codex/Claude Desktop, их команды выполнены через MCP stdio
  с `uv run --locked` на одном disposable Trino 484 с HTTPS Basic.
  59 проверок, 25 вызовов инструментов и один `tools/list`: read-only default,
  явный full opt-in, точный timestamp(12) и связывание отрицательной даты,
  CREATE/INSERT/SELECT/DROP в отдельной Memory-схеме, транзакция чтения TPCH
  с закрытием сессии, явный dotenv и приоритет окружения.
  Проверены команды из конфигураций, а не интерфейсы приложений.
- **B-live** — [зафиксированное сравнение 0.1.1 с Akko](comparison.md): 22 MCP-вызова
  на сервер, 96/96 assertions суммарно после исправления временных типов;
  отдельные typed/VARCHAR temporal probes и вложенный SELECT. Число assertions
  не равно числу SQL-запросов и не доказывает покрытие всех требований.
- **AKKO-live** — [повторное сравнение](comparison.md#current-checkout-comparison),
  [отчёт](evidence/akko-comparison-trino-484.json) и
  [runner](../scripts/trino_mcp_akko_comparison.py): `408fac7` и Akko 0.10.2 на
  одном Trino 484, TPCH `tiny`, с HTTPS Basic и общим контекстом `tpch`/UTC без
  схемы по умолчанию. На сервер: один `tools/list`, 19 вызовов инструментов
  (15 принимают SQL, 4 получают метаданные). Наш сервер прошёл 105 проверок,
  Akko — 106; число проверок не измеряет скорость и не является рейтингом.
  Оба сохранили проверенные значения и применили лимиты; форматы, метаданные
  и признаки ошибок различаются. Фактические отправки SQL и время не измерялись.
- **CORPUS-live** — [повторная проверка текущей реализации](evidence/live-corpus-trino-484.json)
  на собственных контейнерах Trino 484. Отчёт и [воспроизведение](live-corpus.md)
  разделяют MCP stdio, DBAPI/HTTP и локальные TLS-контракты. Включены оба
  режима, типы, SQL, изоляция сессий, Hive commit/rollback, четыре режима
  доставки результатов, Basic/none, таймауты, отмена и потеря ответа после
  записи. Здесь же перечислены непроверенные внешние интеграции и границы
  коннекторов и протокола.
- **B-contract** — существующие [тесты клиента](../tests/test_client.py),
  [SQL policy](../tests/test_sql.py), [сервера](../tests/test_server.py),
  [конфигурации](../tests/test_config.py), [CLI](../tests/test_cli.py),
  [преобразования значений](../tests/test_values.py) и
  [реального driver/MCP с fake coordinator](../tests/test_end_to_end.py).
  Базовые 152 теста повторно прошли за 3.28 s на CPython 3.13.14. Этот результат
  относится к baseline и не присваивается полной новой suite автоматически.
- **F-live** — [foundation evidence](evidence/foundation-trino-484.json) и
  [воспроизводимые команды](local-trino.md): новый локальный Trino 484, CPython
  3.13.14, driver 0.341.0; вызовы непосредственно через официальный driver,
  **без MCP execute/session API**. Образ `trinodb/trino:484`, image ID
  `sha256:0d22d9d4333a49dbb3194118d9a14e6726ed90f7eb76afdfe883df90a8b6ece1`.
  SQL проверен с TLS verification и Basic; отсутствие credentials и неверный
  пароль дают 401. Это не успешный live-профиль без авторизации.
- **F-contract** — отдельно прошли 9 safety unit cases новой fixture в
  [test_local_fixture.py](../tests/test_local_fixture.py). Общая foundation suite:
  **184 passed / 3.25 s** (152 baseline + 23 protocol + 9 fixture), см.
  [progress](../openspec/changes/enable-full-trino-compatibility/progress.md).
- **P-contract** — [protocol inventory](protocol-compatibility.md): 23 исходных
  [wire/MCP cases](../tests/test_protocol_contract.py), 20 новых
  [interval cases](../tests/test_interval_protocol.py), включая два scoped IPv6,
  и 4 проверки [production TLS/session cleanup](../tests/test_result_session_client.py).
  Все 47 прошли. ResultSession с PARAMETRIC_INTERVAL включён в connection factory;
  Исторический SqlPathSession проверен отдельно. Production PATH подключён в
  4.3 через ResultSession, см. SES-state-contract. Driver headers/pages/errors
  и публичный transaction lifecycle драйвера проверены отдельно от managed MCP.
- **S-live** — [scalar report](evidence/scalar-trino-484.json) и
  [воспроизведение](scalar-compatibility.md): 30/30 MCP-вызовов, 15 групп × 2
  профиля; 150 scalar columns на профиль, всего 300 значений. Standard: cap 100
  rows / 100000 bytes, query/request 30/10 s; bounded: 1 row / 8192 bytes,
  20/5 s. Все результаты без truncation. Четыре temporal семейства прошли каждый
  P=0..12 с независимой проверкой округления; stock-driver reference отдельно
  подтвердил legacy interval metadata и потерю дроби без capability.
- **S-contract** — [два scalar wire/MCP tests](../tests/test_scalar_contract.py):
  38 columns с настоящими wire JSON values и тот же набор typed NULL;
  проверены declared types, две страницы и PARAMETRIC_INTERVAL request header.
- **R-live** — [recursive report](evidence/recursive-trino-484.json), команда
  `.venv/bin/python scripts/trino_recursive_smoke.py`: 5/5 live SELECT cases,
  31/31 проверок. Trino 484, driver 0.341.0, Python 3.13.14, TLS+Basic,
  настоящий stdio MCP и direct-driver reference; cap 10 rows / 8192 bytes.
  ARRAY/ROW проверены с duplicate/quoted/unnamed fields, NULL/empty и timestamp(12).
  qdigest подтверждён только как raw base64 рядом с typed siblings.
- **R-contract** — два новых [recursive driver/MCP tests](../tests/test_recursive_results.py)
  и существующие codec tests проверяют точное вложенное преобразование.
- **M-live** — [MAP report](evidence/map-trino-484.json), воспроизведение
  `.venv/bin/python scripts/trino_map_smoke.py`: **92/92 MCP calls**, 46 cases ×
  2 profiles (standard 100 rows/100000 bytes, bounded 1 row/8192 bytes),
  70 value results и 22 ожидаемые ошибки. Отдельно **14 raw probes**: 8 exact
  representations, 4 actual collisions ARRAY/ROW/MAP/VARIANT с cardinality=2 и
  duplicate object field names, 2 native limitations. Итог повторён после
  direct-only negotiation fix. P4 key native error дополнительно подтверждён
  через seeded column в O-live и отдельным full execute в CORPUS-live.
- **M-contract** — 6 [wire/MCP MAP cases](../tests/test_map_contract.py):
  14 MAP columns плюс SQL NULL и четыре first/late nested/top collision cases;
  query ID, MCP isError и single submission. Ещё **26 guard/codec cases** в
  [test_result_protocol.py](../tests/test_result_protocol.py) проверяют privacy,
  escaped duplicates, exact raw type spelling, named ROW fields, unchanged
  bytes и direct-only boundary для inline/spooled json/json+lz4/json+zstd.
- **O-live** — [opaque report](evidence/opaque-trino-484.json) и
  [границы representations](opaque-compatibility.md): **20/20 MCP SELECT cases**,
  17 value results и 3 native errors, **156 checks** с отдельными official-driver
  references. Проверены все 12 перечисленных sketch/spatial/plugin вариантов,
  NUMBER с 50/200 digits, coordinator rounding на 201-й цифре, normalized-scale
  bounds, special values и NULL; VARIANT typed/binary/nested/SQL NULL.
  Cap 10 rows/8192 bytes, query/request 20/5 s. Только один generated Memory
  schema/table seeded прямым driver для P4/Kdb constructor grammar; оба удалены.
- **O-contract** — 33 [opaque/Variant cases](../tests/test_opaque_results.py):
  documented encodings без изменения opaque values 0.1.1, строгий VARIANT raw
  wrapper, negotiation/redirect scope и nested nulls.
- **E-live** — [statement report](evidence/statement-trino-484.json) и
  [воспроизведение](statement-results.md): **8/8 внутренних execution cases,
  94/94 checks**. Trino 484, driver 0.341.0, CPython 3.13.14, HTTPS/CA/Basic;
  cap 10 rows/8192 bytes, query/request 20/5 s. SELECT timestamp12/binary,
  CREATE/DROP, INSERT0/2 и CALL только над собственным running query. Affected
  counts проверены независимо по Memory data; row_count обоих INSERT=1.
  CALL вернул metric columns с пустыми rows/count=null; schema/table удалены,
  target закрыт. Это internal TrinoClient.execute_statement, не публичный MCP
  execute. Все live warnings пустые; генерация warning live не подтверждена.
- **E-contract** — 38 [metadata unit cases](../tests/test_execution_metadata.py)
  и 22 [real driver/wire cases](../tests/test_statement_results.py): nullable/zero
  counters, last-present semantics, поздние warnings, native QueryError code/ID,
  terminal proof без опоры на stats, UTF-8 metadata growth и whole-row truncation.
  Query IDs parameter helper/PREPARE/DEALLOCATE изолированы; новый raw statement
  до terminal при лимите даёт outcome_unknown, legacy query сохраняет контракт.
  Actual MCP tools/list и query подтверждают ровно прежние 6 схем/наборов полей.
- **LIMIT-contract** — 8 [границ в байтах](../tests/test_result_budget_boundaries.py)
  с официальным драйвером, 5 [вызовов через MCP stdio](../tests/test_mcp_result_budgets.py)
  и 2 дополнительных [сценария открытой транзакции](../tests/test_mcp_session_cleanup.py).
  Точное совпадение с лимитом и лимит минус один байт проверены для legacy и
  execute, в том числе при переходах 10/100 строк. Поздние метаданные могут
  уменьшаться или расти; сохранённый префикс содержит целые VARBINARY и
  составные ключи MAP. Для слишком больших метаданных подтверждённый оператор
  даёт `TRINO_RESULT_LIMIT` с query ID, незавершённый — `TRINO_RESULT_INCOMPLETE`
  и `outcome_unknown`. При отказе DELETE и ROLLBACK незавершённый запрос
  закрывает managed ID для дальнейших команд. Это проверки по loopback.
- **LOAD-contract** — [нагрузка stdio](../tests/test_mcp_concurrency_stress.py):
  2 SQL-слота, 5 допущенных вызовов, 3 отказа в переполненной очереди до POST;
  discovery отвечает, контексты изолированы, слот восстанавливается после
  дедлайна. [EOF под нагрузкой](../tests/test_mcp_shutdown_stress.py): 3 активных
  и 3 ожидающих вызова, 3 DELETE по loopback HTTPS Basic и 3 отдельных ROLLBACK
  (два активных и один простаивающий), без повтора/COMMIT/запуска очереди.
  Ошибки и логи не выводят введённые маркеры. Два независимых idle ROLLBACK
  [могут начаться параллельно](../tests/test_mcp_session_cleanup.py). Это проверки
  официального драйвера с управляемым стендом, без нагрузочного live Trino;
  принудительная остановка процесса не проверялась.
- **A-contract** — startup mode и [граница политики](execution-policy.md):
  13 новых [configuration cases](../tests/test_config.py), 3 новых
  [CLI cases](../tests/test_cli.py) и 5 [policy cases](../tests/test_access_policy.py).
  Default/read-only/full, invalid values, frozen setting и отсутствие driver kwargs;
  44 unsafe query/explain calls плюс 4 попытки передать mode через аргументы
  отвергнуты до connect. В двух actual stdio subprocess default/full получены
  6 ожидаемых read statements через официальный driver/fake coordinator;
  8 повторных вызовов с SQL из untrusted comments/cells не отправили новых requests.
  In-process tools/list подтверждает одинаковые шесть legacy schemas/annotations.
  Это контракт, а не live-проверка нового native execute/capabilities.
- **N-live** — [native report](evidence/native-trino-484.json) и
  [воспроизведение](native-execution.md): **12 cases / 107 checks**, Trino 484,
  driver 0.341.0, Python 3.13.14, HTTPS/CA/Basic, cap 10 rows/8192 bytes,
  query/request 20/5 s. Внутренний StatementExecutor в full: native SQL UDF с
  internal semicolons/CRLF/Unicode вернул 42, timestamp12 и DECIMAL точны;
  bound values сохранили числа, даты, кавычки/SQL-подобный текст и NULL.
  INSERT binding независимо подтверждён Memory data. Batch отправлен целиком
  один раз, получил SYNTAX_ERROR (1), первая таблица отсутствует. Stateless
  EXECUTE IMMEDIATE работает; 3 policy controls не отправили SQL. Собственная
  схема и disposable fixture удалены. Нового MCP tool здесь ещё нет.
- **N-contract** — 30 [native driver/wire cases](../tests/test_native_execution.py)
  и 24 [policy cases](../tests/test_statement_policy.py), плюс 2 configuration
  bounds: unchanged full SQL и неизвестная grammar, pre-connect limits/stateful,
  dynamic normal/U&/UESCAPE SQL, prepared-name IMMEDIATE и DESCRIBE OUTPUT(query),
  conservative read wrappers и два official binding paths с typed date/Decimal.
  Disconnect/503 после mutation дают ровно один POST на этом checkpoint;
  общая классификация ошибок проверяется отдельно в ERROR-contract.
  В 3.2 SQLGlot не участвует в отправке full-mode SQL; в 6.3 проверка
  чтения используется только для классификации ошибки.
- **X-live** — [публичный MCP report](evidence/mcp-execute-trino-484.json) и
  [воспроизведение](mcp-execution.md): **29 cases / 278 checks**, два реальных
  subprocess stdio (явный full и default read-only), Trino 484/driver 0.341.0/
  MCP SDK 2.3.0/CPython 3.13.14, HTTPS/CA/Basic, cap 10 rows/8192 bytes,
  query/request 20/5 s. На `73e8d3e` — ровно восемь инструментов и mode-aware
  capabilities, без управляемых сессий.
  SELECT/SHOW/DESCRIBE/EXPLAIN, CREATE/INSERT(0,2)/CTAS/ADD COLUMN/TRUNCATE/DROP;
  типы и эффекты подтверждены независимо. CALL с named binding завершил только
  собственный запрос RUNNING→FAILED. Memory UPDATE/DELETE/MERGE дали native
  NOT_SUPPORTED (13) без изменения строк; invalid SQL — SYNTAX_ERROR (1).
  Все три локальных отказа (default write, legacy query write в full и stateful SQL
  без сессии) подтвердили политику. Закрыт собственный target, удалена схема.
- **X-contract** — 9 [MCP execute tests](../tests/test_mcp_execute.py) с реальным
  stdio/fake coordinator и scoped in-process redaction case. Проверены точные
  tool/schema/annotation контракты, lazy capabilities, strict raw arguments,
  default cap ниже/выше 100, прежние read-tool guards, raw forwarding и driver
  binding. Структурированная native diagnostics проходит через SDK auto/legacy,
  включая query ID и error code. Pending result truncation отправляет DELETE и
  возвращает isError/outcome_unknown; это не проверка client cancellation.
- **SES-contract** — [контракт сессий](mcp-sessions.md),
  [тесты менеджера](../tests/test_managed_sessions.py) и три
  [MCP/wire сценария](../tests/test_mcp_sessions.py): по два параллельно открытых
  MCP-подключения к одному серверу в режимах SDK `auto` и `legacy`, плюс реальный
  stdio subprocess. Официальный driver отправляет начальные catalog/schema/timezone
  и свойства в заголовках; вызов с тем же ID получает принятое ранее обновление
  свойства только своей сессии. Чужой, закрытый и неизвестный ID отклоняются
  одинаково без SQL. Проверены публичные схемы и `supports_managed_sessions: true`,
  наследование настроек, отсутствие Trino-запроса при `open_session` и отсутствие
  отклонённых аргументов в ошибках. Это контрактные проверки с тестовым
  координатором, без проверки SQL-команд изменения контекста и транзакций.
- **SES-live** — [отчёт задачи 4.1](evidence/managed-sessions-trino-484.json):
  **41/41 проверок** через реальный stdio, Trino 484/driver 0.341.0/MCP SDK
  2.3.0/CPython 3.13.14, HTTPS/CA/Basic и режим read-only по умолчанию. Две
  сессии получили разные catalog/schema/timezone; повторный вызов сохранил
  контекст первой, а stateless вызовы использовали настройки сервера. Начальное
  свойство применилось. Аудит координатора нашёл контрольный SQL и не нашёл
  отправок при попытках использовать закрытый или неизвестный ID. Проверка
  сессий не меняла данные. На том же стенде повторный stateless smoke с новым
  набором tools прошёл **278/278 проверок в 29 случаях**; fixture удалена.
- **X-replay-4.2** — [повтор stateless smoke](mcp-execution.md) после добавления
  лимитов: **278/278 проверок в 29 случаях**, Trino 484/HTTPS/Basic, два stdio
  subprocess. Подтверждены поля `max_sessions`, `max_sessions_per_client`,
  `session_idle_ttl_seconds` и `session_max_lifetime_seconds` в обоих режимах.
  Повтор не является live-проверкой конкуренции или истечения сессий.
- **SES-limits-contract** — 12 [тестов менеджера](../tests/test_session_limits.py)
  с управляемыми часами и блокируемыми ресурсами: учёт открывающихся и закрывающихся
  подключений, точные границы idle/lifetime, обновление idle после `execute`,
  очистка владельца и завершение активной операции после истечения lifetime.
  11 [проверок конфигурации](../tests/test_config.py) покрывают значения по
  умолчанию, ограничения запуска и отсутствие этих настроек в аргументах драйвера.
  Четыре [MCP/wire сценария](../tests/test_mcp_session_limits.py) проверяют обе
  квоты, быстрый отказ второго execute/close для занятой сессии, независимые
  операции, capabilities, повторное выделение места после idle TTL и фоновое
  закрытие DBAPI без следующего MCP-вызова. Используется официальный драйвер
  и тестовый координатор; живой отчёт 4.1 не подтверждает это поведение.
- **SES-state-contract** — два [MCP/wire сценария](../tests/test_mcp_session_state.py)
  через реальный stdio subprocess и официальный driver 0.341.0 с тестовым
  координатором. Проверены исходный SQL, изоляция managed/full headers от другого
  ID и stateless, `PATH` только в managed full, смена catalog/schema, set/clear свойств,
  timezone и roles. Успешный wire-ответ на смену authorization user приводит к
  `X-Trino-Original-User` и `X-Trino-Original-Roles` в запросах этой сессии;
  RESET восстанавливает исходного пользователя, убирает Original-* и активные
  роли прежней identity. Late PERMISSION_DENIED с ошибочными update headers
  оставляет прежнее состояние, сохраняет native code/query ID и не повторяет SQL.
  Без ID и в read-only с действительным ID команды состояния отклоняются до сети;
  в 4.3 подготовленные операторы и транзакционные команды ещё не были открыты. Четыре [HTTP/DBAPI-сценария](../tests/test_managed_protocol.py)
  проверяют применение только после успешной последней страницы, приоритет CLEAR,
  отказ при некорректном ответе и scope headers при redirect.
- **SES-state-live** — [отчёт задачи 4.3](evidence/managed-session-state-trino-484.json)
  и [harness](../scripts/trino_mcp_session_state_smoke.py): **114/114 проверок**,
  реальный MCP stdio с явным `TRINO_ACCESS_MODE=full`, disposable Trino 484,
  HTTPS/CA/Basic, driver 0.341.0, MCP SDK 2.3.0, CPython 3.13.14. `USE` меняет
  `memory.default` на `tpch.tiny`; свойство — `100.00d → 7s → 100.00d`;
  timezone — `UTC → Europe/Paris → UTC` через `LOCAL`; SQL path читается через
  `current_path` и заменяется. Другой ID и stateless сохраняют свои значения;
  аудит координатора видит один контрольный managed запрос и ноль отправок для
  отклонённых stateless USE/SET. Системные `SET ROLE NONE/ALL` подтверждены при
  нуле выданных ролей; `SET ROLE ALL IN memory` даёт `NOT_SUPPORTED` (13).
  Fixture запрещает impersonation: `SET SESSION AUTHORIZATION` даёт native
  `PERMISSION_DENIED` (4) с query ID, `RESET` завершается с исходным пользователем.
  Успешная смена identity и заголовки Original-Roles подтверждены только в
  SES-state-contract; отсутствие UDF в path-схеме не доказывает UDF resolution.
  Таблицы/данные не менялись; оба handle закрыты, disposable fixture удалена.
- **SES-prepared-contract** — три [MCP/wire сценария](../tests/test_mcp_prepared.py)
  с официальным драйвером: исходные PREPARE/EXECUTE/DESCRIBE/DEALLOCATE,
  изоляция prepared headers и отсутствие устаревшего имени на новом курсоре.
  Поздняя ошибка не применяет заголовки промежуточной страницы; временное
  имя legacy DBAPI binding очищается, исходный оператор сохраняется.
  Read-only, stateless и недействительные ID отклоняются до отправки SQL.
- **SES-prepared-live** — [отчёт задачи 4.4](evidence/managed-prepared-trino-484.json)
  и [harness](../scripts/trino_mcp_prepared_smoke.py), **45/45 проверок** через
  MCP stdio на disposable Trino 484, driver 0.341.0, MCP 2.3.0, CPython 3.13.14,
  HTTPS/Basic. Повторный `EXECUTE … USING`, `DESCRIBE INPUT/OUTPUT`, замена
  оператора и одноимённые операторы разных ID работают. После `DEALLOCATE`
  четыре команды возвращают `NOT_FOUND` (5) с query ID; оставшиеся
  операторы сохраняются. Обычный MCP `parameters` работает, но вложенное
  `EXECUTE name USING ?, ?` с этим массивом даёт `INVALID_PARAMETER_USAGE`
  (80). Проверен оператор со строкой длиной 4096 символов; сжатие wire payload
  не измерялось. Аудит: один контрольный запрос, ноль отправок для десяти
  отклонённых stateless/read-only вызовов. Данные не менялись, стенд удалён.
- **SES-tx-contract** — семь [MCP/wire сценариев](../tests/test_mcp_transactions.py).
  Начало, обращение к coordinator со своим ID (включая параметризованный SELECT),
  подтверждённые COMMIT/ROLLBACK и изоляция. Нативный отказ без CLEAR сохраняет
  ID, валидный terminal error с CLEAR очищает его без подмены ошибки. Некорректный
  error payload с CLEAR не отсоединяет сессию. Потеря POST, потеря GET после
  раннего CLEAR и успешная страница без CLEAR дают `outcome_unknown`; COMMIT
  отправляется один раз, следующие запросы этой сессии блокируются. Начало
  без подтверждённого ID также не допускает продолжения вне транзакции.
- **SES-tx-live** — [отчёт задачи 4.5](evidence/managed-transactions-trino-484.json)
  и [harness](../scripts/trino_mcp_transactions_smoke.py), **55/55 проверок** через
  MCP stdio на disposable Trino 484, driver 0.341.0, MCP 2.3.0, CPython 3.13.14,
  HTTPS/Basic. Координатор видел две независимые READ ONLY транзакции: TPCH и
  Memory. COMMIT убрал только первую, ROLLBACK — вторую. Неначатая транзакция
  возвращает `NOT_IN_TRANSACTION` (21); `DIVISION_BY_ZERO` (8) оставляет handle
  в прерванной транзакции с `TRANSACTION_ALREADY_ABORTED` (22) до ROLLBACK.
  Memory отклонил INSERT с `AUTOCOMMIT_WRITE_CONFLICT` (25): один запрос,
  исходная строка сохранилась после ROLLBACK, собственная схема удалена.
  Это не подтверждает откат успешно записанных данных. Аудит нашёл один
  контрольный START и ноль отправок для шести запрещённых вызовов.
- **SES-cleanup-contract** — девять [MCP/wire сценариев](../tests/test_mcp_session_cleanup.py):
  закрытие, idle expiry, busy handle, разрыв RPC в ходе чтения страницы и
  закрытие stdio во время выполнения. При активном разрыве на wire видны DELETE
  курсора, затем одна попытка ROLLBACK с подтверждённым ID; устаревшие handles
  не заменяются новым соединением. Потеря ответа, отсутствие CLEAR и нативная
  ошибка с CLEAR дают `outcome_unknown`; COMMIT не отправляется.
- **SES-cleanup-live** — [отчёт задачи 4.6](evidence/managed-session-cleanup-trino-484.json)
  и [harness](../scripts/trino_mcp_session_cleanup_smoke.py), **46/46 проверок** через
  MCP stdio на disposable Trino 484, driver 0.341.0, MCP 2.3.0, CPython 3.13.14,
  HTTPS/Basic; повтор дал тот же результат. Координатор подтвердил завершение
  READ ONLY транзакций после явного закрытия, idle expiry без вызовов MCP и
  закрытия stdio при неактивном курсоре. Соседние транзакции не затронуты.
  Аудит: пять завершённых ROLLBACK (включая освобождение двух соседних сессий),
  ноль COMMIT, ноль SQL с устаревшими ID при одном контрольном запросе.
  Данные не менялись; сетевые сбои проверены только на wire fixture.
- **CON-config-contract** — [конфигурационные тесты](../tests/test_config.py)
  и четыре [MCP/wire сценария](../tests/test_mcp_connection_settings.py).
  Начальные настройки legacy query и managed execute, переопределение свойства
  с сохранением лимита сервера, HTTPS для extra credentials и запрет
  несовместимых параметров до SQL. Проводные сценарии проверяют разделение Basic
  и extra credentials, редактирование raw/URL-encoded значений в MCP warnings,
  ошибках и предупреждении драйвера на stderr. Между двумя loopback origins
  проверено отсутствие Authorization и extra credentials при redirect и при nextUri.
- **CON-config-live** — [отчёт задачи 5.1](evidence/connection-configuration-trino-484.json)
  и [harness](../scripts/trino_mcp_configuration_smoke.py), **72/72 проверки**
  через MCP stdio на disposable Trino 484, driver 0.341.0, MCP 2.3.0,
  CPython 3.13.14, HTTPS/Basic. Координатор подтвердил source, два client tags,
  catalog role NONE для Memory, исходный catalog/schema/timezone, установленные
  свойства и сохранение заданного query_max_run_time. Переопределение managed
  контекста не поменяло следующий stateless execute. Данные не менялись.
  Подключение connector с extra credentials и внешний вход не проверялись.
- **CON-auth-contract** — [конфигурационные тесты](../tests/test_config.py),
  [stdio/TLS тесты](../tests/test_mcp_authentication.py) и [проверка
  netrc](../tests/test_protocol_contract.py). JWT локально подписан и проверен
  тестовым сервером; в certificate mode TLS действительно требует клиентский
  PEM. При чужом nextUri TLS-получатель не видит клиентский сертификат.
  Basic login и Trino user передаются раздельно, HTTP 401 не ведёт к смене
  пользователя. Конфликты, недостающие token/key/cert и неверная пара
  отклоняются до сети; raw JWT и Basic в raw/Base64 формах скрыты.
- **CON-auth-live** — [отчёт задачи 5.2](evidence/authentication-profiles-trino-484.json)
  и [harness](../scripts/trino_mcp_auth_profiles_smoke.py), **40/40 проверок**
  через MCP stdio на двух disposable Trino 484, driver 0.341.0, MCP 2.3.0,
  CPython 3.13.14. Explicit none по HTTP и explicit Basic по HTTPS/CA
  подтверждены stateless и managed запросами; прежний Basic без явного
  режима подтверждён legacy query. Неверный пароль, отдельный неверный
  Basic login, отсутствие аутентификации на защищённом Trino и недоверенный
  CA дают безопасные ошибки. Аудит: один успешный контроль, ноль SQL
  для отклонённых вызовов. Данные не менялись. Эта проверка охватывает только
  none и Basic; JWT и mTLS на живом Trino проверены отдельно в
  CODEX-PYPI-JWT-MTLS-live. Несовпадение имени на живом Trino не проверялось.
  [Контроль имени](../tests/test_mcp_connection_settings.py) через локальный
  TLS и MCP: доверенный сертификат принят по IP, но отклонён для localhost,
  до отправки HTTP.
- **CON-oauth-contract** — [конфигурационные тесты](../tests/test_config.py)
  и двенадцать [MCP/stdio TLS сценариев](../tests/test_mcp_oauth2.py). На локальном
  wire-координаторе официальный драйвер получает токен после 401, опрашивает
  nextUri, использует кэш и заменяет просроченный токен в managed session.
  Проверены браузер по явному opt-in и только при вызове, безопасные ошибки
  без provider и при 403, повторно отклонённый запрос без второго повтора,
  отклонение чужого token origin, чужого polling nextUri, подмены путей
  входа и опроса и redirect после аутентифицированного запроса. Stdio не содержит callback URL, токенов
  и текста ошибок provider. Браузер заменён локальной заглушкой, внешнего
  OAuth2-входа и живого Trino с OAuth2 в этой проверке нет.
- **CON-negotiate-contract** — [конфигурационные тесты](../tests/test_config.py)
  и [MCP/stdio TLS сценарии](../tests/test_mcp_negotiate_auth.py) для обоих
  режимов. Проверены отдельные official adapters, параметры и SQL user,
  lazy discovery, отсутствие Python/native runtime, неверный KRB5_CONFIG,
  отсутствующий и просроченный билет, отказ без fallback и безопасная
  диагностика. На локальном TLS с заглушкой нативного обмена проверен
  повтор того же запроса после 401 Negotiate, запрет повтора при 403,
  отказ при redirect и сетевая ошибка после отправки токена. Чистые установки
  CPython 3.13 arm64 macOS: базовая без обоих optional backends, отдельно
  `kerberos` и `gssapi` с импортом своих стеков. Проверка не использует
  реальный KDC; живой вход с локальным MIT KDC подтверждён отдельно
  в CODEX-PYPI-AUTH-live.
- **CON-spool-contract** — 13 [MCP/stdio TLS сценариев](../tests/test_mcp_spooled_results.py):
  прямой режим и его server-side fallback, все три кодировки с inline и
  загруженными сегментами, несжатый хвост при codec negotiation, timestamp(12),
  DECIMAL/VARBINARY и вложенные MAP, лимит строк legacy tool, warnings и
  session updates. Дублирующиеся ключи отклоняются при чтении. При чужой
  кодировке, origin или redirect wire fixture наблюдает один full-mode DDL POST. Storage
  и ACK получают заголовки сегмента без Basic и Trino extra credentials.
- **CON-spool-live** — [отчёт](evidence/spooling-trino-484.json) и
  [harness](../scripts/trino_mcp_spooling_smoke.py), Trino 484 с disposable
  SeaweedFS через `COORDINATOR_PROXY`, TLS и Basic. Все четыре режима
  вернули одинаковые 72 строки и 7 типизированных колонок, лимит 5 строк
  и управляемую зону; отдельно совпали два inline ряда в каждой кодировке.
  Coordinator подтвердил выбранную кодировку для собственных запросов.
  CORPUS-live повторил 35 MCP-вызовов и подтверждение 18 удалённых сегментов
  (12 сжаты). Во всех форматах legacy query вернул ровно первые 5 строк.
  На том же лимите direct execute не увидел terminal и вернул
  `TRINO_RESULT_INCOMPLETE/outcome_unknown`; три spooled формата подтвердили
  завершение с усечением. Один `TABLE_NOT_FOUND` (46) от coordinator на
  каждый формат сохранил код, ID и отсутствие успешного результата.
  Внешний storage, worker redirect и SSE-C остаются `available-unverified`.
- **DEADLINE-contract** — 9 [MCP/stdio HTTP сценариев](../tests/test_mcp_statement_deadlines.py)
  и 2 [проверки очереди worker](../tests/test_worker_deadline.py). Раздельные
  таймауты при ожидании первого ответа, неполного тела и следующих страниц;
  общий бюджет не обновляется между ответами. Занятый ID возвращает busy,
  контрольная сессия отвечает, известный адрес результата получает один
  DELETE, ошибка сохраняет известный ID. При таймауте служебной проверки
  версии драйвера пользовательский SQL не отправляется. Terminal native
  EXCEEDED_TIME_LIMIT сохраняет код Trino.
- **DEADLINE-live** — [отчёт](evidence/statement-deadlines-trino-484.json) и
  [harness](../scripts/trino_mcp_deadline_smoke.py), disposable Trino 484,
  HTTPS Basic, официальный драйвер и публичный MCP stdio. Два read-only
  SELECT по одному разу попали в отдельную очередь с concurrency 0.
  Query budget 2 с: TRINO_QUERY_TIMEOUT за 2,020 с; HTTP budget 0,45 с:
  TRINO_REQUEST_TIMEOUT за 0,479 с. Совпали ID с coordinator audit;
  оба запроса закончили FAILED/USER_CANCELED без запуска планирования.
  Сессии инвалидированы, новый handle выполнил контрольный SELECT.
  Это проверка таймаутов и cleanup очереди; отключение MCP проверено отдельно.
- **CANCEL-contract** — 9 [сценариев MCP stdio](../tests/test_mcp_statement_cancellation.py).
  Настоящее `notifications/cancelled` или EOF вызывает один DELETE до
  освобождения заблокированного GET. Проверены независимая сессия,
  освобождение слота, неизвестный ID и повтор уведомления, HTTP 500/307
  без утечки текста/URL, запрет DELETE на другом origin, отсутствие DELETE
  без известного адреса и сохранение последней валидной страницы при
  неполном HTTP 200.
- **CANCEL-live** — [отчёт](evidence/statement-cancellation-trino-484.json) и
  [harness](../scripts/trino_mcp_cancellation_smoke.py), одноразовый Trino 484
  с HTTPS Basic. Три отмены уведомлением (managed/stateless execute и legacy
  query) и два EOF (managed/stateless execute). Каждый bounded SELECT
  отправлен один раз и перешёл из RUNNING в FAILED/USER_CANCELED до таймаута;
  соседняя managed сессия отвечала до и после. Для OAuth2, Kerberos и
  GSSAPI живая отмена с внешним провайдером не проверена.
- **ERROR-contract** — [сценарии MCP через stdio](../tests/test_mcp_execution_errors.py)
  с официальным драйвером и имитацией координатора. Проверяют прежнюю
  структуру ошибки и `isError`, нативное имя/код/ID, безопасный HTTP-статус,
  отказ подключения до отправки
  SQL, потерю ответа после возможной отправки и неполный результат. При
  возможной записи, изменении состояния или активной транзакции потеря
  ответа даёт `outcome_unknown`; SQL не отправляется повторно. Ошибка
  страницы с чужим ID и ошибка служебного DEALLOCATE не подтверждают
  исход исходного оператора.
- **WRITE-FAULT-contract** — [MCP stdio](../tests/test_mcp_write_ambiguity.py)
  и [отказ отмены при таймауте](../tests/test_mcp_statement_deadlines.py).
  Стенд с состоянием проверяет видимые изменения после потери ответа,
  отказа DELETE и поздней нативной ошибки после промежуточного update count.
  Нет второго POST или обещания rollback. После таймаута неуспешный DELETE
  даёт безопасное предупреждение, исходный timeout и query ID сохранены.
  [Проверка сессии](../tests/test_mcp_session_cleanup.py) подтверждает, что
  лимит результата при незавершённом запросе в транзакции закрывает handle.
- **WRITE-FAULT-live** — [отчёт](evidence/ambiguous-write-trino-484.json) и
  [harness](../scripts/trino_mcp_ambiguous_write_smoke.py), одноразовый
  Trino 484, HTTPS Basic, Hive с локальным файловым metastore. Реальные
  терминальные ответы двух успешных операций скрыты от MCP в HTTP-адаптере
  тестового процесса. Отдельное подключение увидело один autocommit INSERT;
  вторая строка появилась только после COMMIT. Для обеих операций ровно
  один submission, известный ID, isError и outcome_unknown. Отказ DELETE
  и поздняя ошибка выше воспроизведены контрактно; Hive live не подтверждает
  остальные коннекторы.
- **L-contract** — 7 [literal regression cases](../tests/test_read_literal_precision.py)
  и policy corpus: AST allowlist сохранён, coordinator получает исходный проверенный
  token span; DECIMAL literal не теряет scale при SQLGlot generation.
- **Inspection** — чтение исходников приложения и установленного драйвера 0.341.0.
  Это доказательство наличия/отсутствия пути кода, не его успешного выполнения.
- **План** в таблицах — acceptance case для реализации. Будущие тесты должны
  ссылаться на соответствующий ID; план не считается существующим test artifact.

## Факты, влияющие на тестовую среду

[Memory connector](https://trino.io/docs/current/connector/memory.html) хранит
данные в RAM и теряет их при перезапуске; документация показывает CREATE,
INSERT, SELECT и DROP и перечисляет поддерживаемые DDL. Возможности UPDATE,
DELETE, MERGE и транзакций нельзя выводить из самого наличия writable catalog:
F-live уже зафиксировал `NOT_SUPPORTED` (13) для UPDATE/DELETE/MERGE с неизменными
seed rows и `AUTOCOMMIT_WRITE_CONFLICT` (25) для записи Memory в многооператорной
транзакции. Неподдержка именно этой конфигурации connector не означает запрет
соответствующей команды MCP-сервером или другим connector.

### Результаты foundation fixture, только прямой driver

| Проверка F-live | Наблюдаемый результат | Граница доказательства |
| --- | --- | --- |
| Версия и catalog inventory | 484; memory, tpch, system; TLS verification включена | Не проверяет новый MCP capabilities API. |
| CREATE SCHEMA/TABLE и DROP TABLE | Успех, пустые rows/columns, update_type и nullable count; отсутствие удалённой таблицы подтверждено | Доказывает coordinator/driver response shape, не MCP result model. |
| INSERT/SELECT | INSERT update_count=2; SELECT возвращает `[1,"one"]`, `[2,"two"]`, bigint/varchar | Два affected rows отличаются от одной строки driver update-result. |
| UPDATE/DELETE/MERGE | Для каждой операции NOT_SUPPORTED, code 13; seed rows не изменены | `not-available` в этой Memory fixture, не эмулированный успех. |
| CALL с bound parameters | kill_query собственного активного запроса; target RUNNING → FAILED, CALL update_type, count=null | Controlled procedure/driver binding; не MCP CALL support и не MCP cancellation. |
| Read transaction COMMIT/ROLLBACK | Driver start_transaction, чтение Memory, подтверждённое завершение и очищенный transaction ID в обоих случаях | Не проверяет manual transaction SQL через будущий execute/session API. |
| Memory transaction write | AUTOCOMMIT_WRITE_CONFLICT, code 25; ROLLBACK подтверждён, seed rows неизменны | Не является доказательством rollback ранее успешной transactional записи. |
| Cleanup | Удалены 5 таблиц и тестовая schema; отсутствие schema подтверждено | Это cleanup SQL namespace; проверку down/restart/container safety учитывают отдельно. |

В [REST-протоколе 484](https://trino.io/docs/current/develop/client-protocol.html)
capability `PARAMETRIC_INTERVAL` включает qualifier/precision и полную дробь
интервала; без неё day-time значения округляются coordinator до миллисекунд,
включая вложенные значения. Installed `trino/constants.py` 0.341.0 рекламирует
только `NUMBER`, `PARAMETRIC_DATETIME`, `SESSION_AUTHORIZATION`: отсутствуют
`PATH`, `PARAMETRIC_INTERVAL`, `VARIANT`, `VARIANT_BINARY`. Production ResultSession
теперь добавляет PARAMETRIC_INTERVAL и VARIANT_BINARY: P/O-contract проверяют
negotiation, точные raw значения и scoped origin/redirect boundaries. Stock driver
по-прежнему не сохраняет SQL path и Original-Roles. В 4.3 ResultSession восполняет
эти заголовки только для managed full соединения. PATH подтверждён live и wire;
перенос и очистка Original-Roles при смене SQL user — только wire. В 4.4 тот же
adapter после подтверждённого DEALLOCATE удаляет устаревший prepared header из
HTTP defaults. В 4.5 adapter переносит подтверждённый transaction ID между
курсорами этого же managed full подключения, см. protocol inventory. В 4.6
подтверждённый ID позволяет отправить одну попытку ROLLBACK до закрытия
соединения; ошибка или отсутствие terminal CLEAR не подтверждают откат.
Raw mode сохраняет полученное значение, но не восстанавливает уже округлённые
coordinator цифры. Нельзя добавлять capability без доказанной поддержки формата.

Документация [драйвера 0.341.0](https://pypi.org/project/trino/0.341.0/) описывает
JWT/OAuth2/certificate, Kerberos/GSSAPI extras и spooled encodings `json`,
`json+lz4`, `json+zstd`. База 0.1.1 поддерживала только none/Basic,
проверяемый TLS и CA bundle. Версия 0.2.0 расширяет аутентификацию в 5.2, а в 5.3
добавляет OAuth2 с интерактивным входом через coordinator; 5.4 добавляет
optional Kerberos/GSSAPI, 5.5 добавляет явный выбор spooled encoding. Внешний OAuth
provider или realm для контрактных тестов не требуется; успешный внешний
вход нельзя объявлять без live-доказательства.

## 1. SQL execution

Контракт: [sql-execution](../openspec/changes/enable-full-trino-compatibility/specs/sql-execution/spec.md).
Семейства команд сверяются с [SQL Trino 484](https://trino.io/docs/current/sql.html).
Все изменяющие live-cases используют только одноразовые объекты локальной fixture.

| ID / требование | Статус базы и evidence | Acceptance check и ожидаемый результат | Tasks |
| --- | --- | --- | --- |
| SQL-01 Передача исходного SQL | `verified-contract` L/N/X-contract: исходные литералы чтения, exact full SQL и driver binding через публичный execute. `verified-live` N-live: UDF/CRLF/semicolons через внутренний сервис; X-live: native SQL и bound CALL через stdio. | В full `execute` отправляет исходный SQL драйверу; сравнить текст POST без parameters для SQL UDF с внутренним `;`, комментариями и CALL named args. Parameters передаются отдельно драйверу; их transport SQL может быть его собственным binding-протоколом. | 3.2–3.3 |
| SQL-02 Один оператор проверяется coordinator | `verified-contract` N/X-contract и `verified-live` N-live: целый batch отвергнут до первого эффекта, UDF semicolons сохранены; pre-wire empty/configured-size errors. Тот же слой подключён к MCP execute. | POST целого `CREATE ...; DROP ...` получает SYNTAX_ERROR без создания первого объекта; `;` в строке/теле функции не разрезается; пустой/слишком большой ввод отклоняется до сети. | 3.2 |
| SQL-03 Семейства SQL и границы connector | `verified-live` X-live: публичный SELECT/SHOW/DESCRIBE/EXPLAIN, Memory CREATE/INSERT/CTAS/ADD COLUMN/TRUNCATE/DROP и CALL над собственным запросом. Memory UPDATE/DELETE/MERGE дают `not-available` NOT_SUPPORTED (13) без изменений; другие connector ACL/операции проверяются отдельно. | Прямым driver, затем MCP: CREATE/INSERT/SELECT/DROP в Memory; доступные ALTER/TRUNCATE/views/UDF; UPDATE/DELETE/MERGE сохраняют реальный результат или native-ошибку. CALL — fixture-процедура или `system.runtime.kill_query` только собственного тестового запроса. | 1.4, 3.4 |
| SQL-04 Результаты записи и команд без строк | `verified-live` X-live/E-live: INSERT count=0/2 при row_count=1, CTAS count=2, DDL empty rows/columns/count=null, CALL metric columns/rows=[]/count=null. `verified-contract` E/X-contract: null/zero, schema и completion. | Wire/live SELECT, INSERT0/N, DDL без columns/data и CALL с metric columns/пустыми rows: affected count отдельно, unknown=null, known zero=0. | 2.5, 3.4 |
| SQL-05 Подтверждённое завершение и ошибки | `verified-contract` E/X-contract: terminal proof, late error и pending truncation как outcome_unknown с ID и DELETE. ERROR-contract различает нативную ошибку, HTTP-отказ, потерю ответа и неподтверждённый результат. `verified-live` X-live: completed statements и native code/ID; DEADLINE/CANCEL проверяют таймауты и отмену. WRITE-FAULT-contract/live: поздняя ошибка и потеря ответа после реальных INSERT/COMMIT. LIMIT-contract: превышение размера метаданных сохраняет query ID и отделяет подтверждённое завершение от неизвестного исхода. | Fake coordinator возвращает intermediate update count + nextUri, затем пустую terminal page либо error; успех только после terminal, error сохраняет query ID/code. | 2.5, 6.1–6.5 |

`system.runtime.kill_query` является документированной процедурой
[System connector](https://trino.io/docs/current/connector/system.html#runtime-kill-query).
Её наличие в документации ещё не доказывает права тестового пользователя или
успех CALL в нашем MCP: это проверяется отдельно и только на принадлежащем fixture запросе.

## 2. Execution policy

Контракт: [execution-policy](../openspec/changes/enable-full-trino-compatibility/specs/execution-policy/spec.md).

| ID / требование | Статус базы и evidence | Acceptance check и ожидаемый результат | Tasks |
| --- | --- | --- | --- |
| POL-01 Явный режим выполнения | `verified-contract` A/N/X-contract: startup default/invalid/frozen policy, strict arguments и lazy mode capabilities. `verified-live` X-live: явный full и default read-only через два stdio subprocess. | Отсутствующий setting оставляет read-only; invalid mode — startup error; только валидный TRINO_ACCESS_MODE=full разрешает новый путь. Аргументы SQL/tools не меняют режим. | 3.1 |
| POL-02 Консервативная проверка чтения | `verified-contract` B/A/N/X-contract: fail-closed legacy read guards в обоих режимах и pre-wire политика execute. `verified-live` X-live: управляемый режим применяется к default execute и legacy query в full. | Corpus неизвестного SQL, DML, CALL, passthrough и EXPLAIN ANALYZE получает pre-wire отказ; поддерживаемые чтения и explain не регрессируют. | 3.1, 3.5 |
| POL-03 Политика команд состояния | `verified-contract` N/X/SES-state/SES-prepared/SES-tx-contract и `verified-live` SES-state/SES-prepared/SES-tx-live: команды контекста, именованной подготовки и явного управления транзакцией требуют managed full ID. PREPARE FROM не обходит защиту `query_max_run_time` или правила прямых команд транзакции. | В read-only пользовательские state commands отвергаются; в full USE/SET/PREPARE/COMMIT без session_id отвергаются до сети. Самостоятельный EXECUTE IMMEDIATE и служебный binding разрешённого запроса не ошибочно блокируются. | 3.3, 4.1, 4.3–4.5 |
| POL-04 Аннотации не подменяют разрешения | `verified-contract` X/SES-contract и `verified-live` X-live: исходные read hints, execute потенциально destructive/non-idempotent и отдельный runtime guard. Открытие и закрытие сессии не объявлены read-only/idempotent. SES-state-live сохраняет native `PERMISSION_DENIED` (4) с query ID; identity не меняется. | execute/session-mutating tools не read-only/idempotent; runtime снова проверяет policy; native отказ Trino сохраняется без смены user/role. | 3.5, 4.1, 4.3 |
| POL-05 Неопределённый исход не повторяется | `verified-contract` max_attempts=1 baseline, N-contract single mutation POST при disconnect/503 и ERROR-contract для отказов сети после возможной отправки записи. WRITE-FAULT-live: по одному FINISHED INSERT/COMMIT в Hive, видимость данных проверена отдельно. WRITE-FAULT-contract: отказ отмены и поздняя ошибка не заменяются обещанием rollback. | Потерять ответ после принятия INSERT/COMMIT: ровно один submission, outcome_unknown, доступный query_id; отсутствие ответа на отмену не выдаётся за rollback. | 6.3–6.4 |

## 3. Trino sessions

Контракт: [trino-sessions](../openspec/changes/enable-full-trino-compatibility/specs/trino-sessions/spec.md).
Вызов без `session_id` создаёт новое подключение. Сессии в 4.1 позволяют
использовать одно DBAPI-соединение для нескольких вызовов `execute`. Наличие
транзакций в [драйвере](https://pypi.org/project/trino/0.341.0/) не означает,
что транзакционные команды уже поддерживает MCP-сессия.

| ID / требование | Статус базы и evidence | Acceptance check и ожидаемый результат | Tasks |
| --- | --- | --- | --- |
| SES-01 Владение управляемой сессией | `verified-contract` SES-contract: непрозрачный ID принадлежит MCP-подключению; тот же ID сохраняет DBAPI-состояние; неизвестный/чужой/закрытый ID отклоняется без SQL и нового подключения. SES-limits-contract: истёкший ID отклоняется как неизвестный. `verified-live` SES-live: повторное использование и отсутствие SQL для закрытого/неизвестного ID. | open_session выдаёт непрозрачный owner-scoped ID; повторные execute используют тот же connection; неизвестный/чужой/закрытый/истёкший ID отклоняется до SQL без замены. | 4.1–4.2 |
| SES-02 Контекст и headers | `verified-contract` SES-contract: начальный контекст. SES-state-contract: подтверждённые catalog/schema/timezone/path/properties/role/authorization headers и reset Original-*; поздний отказ не меняет сессию. `verified-live` SES-state-live: USE, SET/RESET, TIME ZONE LOCAL, PATH replacement и изоляция. System ROLE NONE/ALL проходит без выданных ролей; Memory role `NOT_SUPPORTED` (13), impersonation `PERMISSION_DENIED` (4). Успешная смена identity только wire. | Wire и live: следующий запрос использует подтверждённое состояние своего ID, reset удаляет настройки. PATH adapter включён только в managed full; denied coordinator не меняет текущего пользователя. | 1.2, 4.1, 4.3 |
| SES-03 Prepared statements | `verified-contract` SES-prepared-contract и `verified-live` SES-prepared-live: нативные команды сохраняют и удаляют оператор только в своём ID; удалённое имя даёт NOT_FOUND (5). Используйте SQL USING для параметров именованного оператора; вложенная привязка текущим драйвером отклоняется Trino (80). | PREPARE → EXECUTE/USING → DESCRIBE INPUT/OUTPUT → DEALLOCATE одним ID; два ID с одинаковыми именами не делятся prepared SQL. | 4.4 |
| SES-04 Настоящая транзакция | `verified-contract` SES-tx-contract и `verified-live` SES-tx-live: два активных ID, нативные COMMIT/ROLLBACK, отказ из-за аборта и очистка. Memory INSERT даёт AUTOCOMMIT_WRITE_CONFLICT (25); после ROLLBACK исходные данные сохранены. CORPUS-live: в Hive независимое соединение увидело запись после COMMIT, а строки двух других транзакций отсутствуют после SQL ROLLBACK и close_session. [CODEX-PYPI-HIVE-live](evidence/codex-pypi-020-hive-trino-484.json): явные COMMIT и ROLLBACK через Codex с пакетом 0.2.0 из PyPI. | Wire START → started ID → statement → COMMIT/ROLLBACK → clear ID; connector rejection остаётся ошибкой. Live rollback данных заявляется только после фактического подтверждения на поддерживающем connector. | 4.5, 7.1 |
| SES-05 Конкурентность и срок жизни | `verified-contract` SES-limits-contract: квота MCP-сервера и клиента, немедленный отказ занятой сессии, независимые операции и истечение сессий. DEADLINE-contract: worker wait и сетевая операция ограничены, занятой handle не мешает другому. LOAD-contract: одновременно выполняются независимые вызовы, переполнение и дедлайн общей очереди не создают новую сессию. | Одновременно выполняется не более одной операции на ID; занятой ID отклоняет новые операции после получения рабочего слота, другой ID независим в пределах общей квоты. Квоты, абсолютный срок и idle TTL ограничены; истечение не прерывает исполнение активного SQL. | 4.2, 6.1, 6.6 |
| SES-06 Освобождение без implicit COMMIT | `verified-contract` SES-cleanup-contract: закрытие, истечение, EOF и broken connection выводят handle из обращения; DELETE активного курсора предшествует попытке ROLLBACK; неопределённый исход не выдаётся за успех. `verified-live` SES-cleanup-live: close, idle expiry и idle stdio EOF подтверждены coordinator; ноль COMMIT в этом сценарии. CORPUS-live: close_session с записью в Hive отправил один ROLLBACK, независимый SELECT подтвердил отсутствие новой строки. [CODEX-PYPI-HIVE-CLOSE-live](evidence/codex-pypi-020-hive-close-trino-484.json): откат Hive при `close_session` через Codex с пакетом 0.2.0 из PyPI. [CODEX-PYPI-HIVE-EOF-live](evidence/codex-pypi-020-hive-eof-trino-484.json): откат записи в Hive после EOF без `close_session`. LOAD-contract: несколько активных и простаивающих транзакций завершают cleanup при одном stdin EOF. | close/expiry/disconnect/broken connection: cancel, попытка ROLLBACK известной открытой транзакции, invalidation; потеря ответа не выдаётся за подтверждённый rollback. | 4.1–4.2, 4.6, 6.4, 6.6, 7.1 |

## 4. Result encoding

Контракт: [result-encoding](../openspec/changes/enable-full-trino-compatibility/specs/result-encoding/spec.md).
Список семейств и параметры проверяются по [каталогу типов Trino 484](https://trino.io/docs/current/language/types.html).
Plugin/connector availability и wire representation фиксируются фактическими probes.

| ID / требование | Статус базы и evidence | Acceptance check и ожидаемый результат | Tasks |
| --- | --- | --- | --- |
| ENC-01 Каталог представлений | `verified-live` scoped inventory S/R/M/O-live покрывает все 15 listed families на fixture 484; codec/raw/limit описаны отдельно. M/O-contract подтверждают negotiation и representation errors. Это coverage данного corpus/config, без семантических opaque decoders, всех сочетаний типов или сторонних модулей. | Для каждой строки каталога ниже записать declared type, raw wire, итоговый JSON, версию/capabilities и статус decoder/raw/limit. Отсутствие типа требует реальной причины. | 1.1, 2.1–2.4 |
| ENC-02 Точные числовые значения | `verified-live` S-live: min/max целых, BIGINT >2^53, REAL/DOUBLE finite/±0/NaN/±Infinity; DECIMAL p=1/18/19/38, s=0/4/8/38, ± и NULL. L-contract сохраняет исходный DECIMAL literal; JSON numbers не обещают точность стороннего JavaScript parser. | Min/max всех целых, ±0/NaN/Infinity, отрицательные DECIMAL и разные scales сохраняют значение; DECIMAL строка, BIGINT точен в JSON-тексте. Потребитель JavaScript сам отвечает за собственный parser. | 2.1 |
| ENC-03 Диапазон и точность времени | `verified-live` S-live: TIME/TIMESTAMP с/без timezone, каждый P=0..12; negative/year0/+10000 DATE и TIMESTAMP, upper timestamp(12), UTC/offset/region samples. R-live/R-contract подтверждают nested typed conversion; это проверенные границы, не все даты Trino. | Прогнать все P=0..12, даты вне 1..9999, ±years, UTC/offset/region, nested NULL; сохранить digits/zone и T только у typed timestamp, не у похожего VARCHAR. | 2.1–2.2 |
| ENC-04 Точные интервалы | `verified-live` S-live: 13 qualifiers, leading precision, отрицательные значения/NULL и 12 цифр, включая -1 ps; legacy stock-driver reference показывает округление. `verified-contract` P-contract: negotiation off/on и nested interval12. Production ResultSession интегрирован; неподдерживаемый interval CAST syntax в read-only остаётся fail-closed. | Negotiation-off/on wire/live pair с отрицательным YEAR TO MONTH и DAY TO SECOND(12), qualifiers и nested intervals. Проверить metadata и фактически доставленные 12 цифр, не только готовность Python-конвертера их принять. | 1.2, 2.1, 5.5 |
| ENC-05 Текст, binary, UUID/IPADDRESS | `verified-live` S-live: Unicode/empty/padded CHAR, JSON object/string/null как текст, UUID, IPv4/IPv6, empty/nonempty VARBINARY и SQL NULL. Похожие на timestamp/base64 VARCHAR не преобразуются; это конкретный scalar corpus. | Сравнить пустой/NULL/Unicode, CHAR spaces, JSON text, bytes 00ff→{base64:AP8=}, UUID, IPv4/IPv6; строка AP8= не становится binary по эвристике. | 2.1 |
| ENC-06 ARRAY и ROW | `verified-live` R-live: 5 cases / 31 checks, ARRAY/ROW recursion, duplicate/quoted/unnamed fields, NULL/empty/order и точные typed children. `verified-contract` R-contract; не все возможные сочетания типов. | Рекурсивные комбинации, пустые/NULL, duplicate field names, quotes и типы выше; позиции и точные дочерние значения сохраняются. | 2.2 |
| ENC-07 Ключи MAP | `verified-live` M-live: 35 value cases × 2 settings profiles, scalar/opaque/composite/nested/NULL keys. `protocol-limited`: ARRAY/ROW/MAP/VARIANT имеют actual Java-to-string collisions; raw keys tagged type/encoding, duplicate JSON names дают explicit error до driver parse. M-contract проверяет 14 MAP columns и first/late nested collisions. CORPUS-live: native full CAST возвращает P4; P4 MAP key получает нативный FUNCTION_NOT_FOUND. Read-only guard fail-closed. | Проверить объявленный тип ключа, entries, bool false, precision collisions. ARRAY/ROW/иные допустимые composite keys — только фактический wire probe; reversible keys сохраняют структуру, необратимые явно tagged raw/type/encoding. | 2.3 |
| ENC-08 Opaque и неизвестные дети | `verified-live` O-live: 12 sketch/spatial/plugin вариантов, base64/WKT/JSON/color и typed NULL, точное существующее raw значение рядом с column.type. R/O-live и contract checks сохраняют известные siblings. CORPUS-live: нативные P4/KdbTree constructors работают через full execute. Семантические decoders не заявляются; unknown connector leaf проверен synthetic contract, внешние модули `available-unverified`. | Получить доступные sketch/spatial/plugin значения; сохранить documented raw без угадывания. Неизвестный ребёнок не отключает VARBINARY/timestamp соседей. Недоступное точное представление — явная ошибка, не подставленное значение. | 2.2, 2.4 |
| ENC-09 NUMBER и VARIANT | `verified-live` O-live: NUMBER50/200 digits, 201-digit HALF_UP coordinator rounding, unit exponents 1e16384/1e-16383 и native bounds errors, ±Infinity/NaN/NULL; VARIANT_BINARY с exact parquet-variant bytes, binary/string distinction, typed/nested/null. `protocol-limited`: temporal CAST в VARIANT может потерять precision до wire. JSON fallback не используется; wrapper не semantic decoder. | NUMBER с 50 цифрами, границей precision target engine и exponent/nonfinite; VARIANT typed nested/null/binary cases при наличии. Сравнить actual raw с coordinator/VARCHAR reference; не объявлять неизвестный binary обычным JSON. | 1.2, 2.4, 5.5 |
| ENC-10 Целостность ограниченной выдачи | `verified-live` baseline row10/oversized ARRAY и `verified-contract` E-contract: полный StatementResult budget с update/warnings/completion, late UTF-8 warning growth, целые rows либо metadata error. LIMIT-contract: точная граница UTF-8, поздние изменения метаданных, целые VARBINARY и составные ключи MAP, oversized first row возвращает пустой префикс. | Повторить budgets с новыми update/warnings/completion fields, VARBINARY и composite keys: только целые строки/значения, точный UTF-8 размер, ошибка слишком больших metadata. | 6.5 |

### Каталог конкретных type-cases

ID ниже уточняют ENC-01; каждый должен получить отдельное доказательство, а не
наследовать успех соседнего семейства. Каталог основан на документации типов;
конкретные codecs и доступность дополнительного типа устанавливаются probes.
Spatial и дополнительные cases сверяются также с документацией
[geospatial](https://trino.io/docs/current/functions/geospatial.html),
[color](https://trino.io/docs/current/functions/color.html),
[QDigest](https://trino.io/docs/current/functions/qdigest.html) и
[SetDigest](https://trino.io/docs/current/functions/setdigest.html).

| Case | Типы | Минимальный набор проверяемых значений | База |
| --- | --- | --- | --- |
| T-01 | BOOLEAN; TINYINT/SMALLINT/INTEGER/BIGINT | true/false/NULL; min/max каждого размера; 9007199254740993 | S-live: true/false, min/max всех четырёх целых, BIGINT 2^53+1 и typed NULL; S-contract сохраняет wire numbers. |
| T-02 | REAL/DOUBLE | finite, ±0, NaN, ±Infinity, NULL, map keys | S-live: REAL/DOUBLE finite, ±0, NaN, ±Infinity и typed NULL. M-live отдельно проверяет real/double keys и special values. |
| T-03 | DECIMAL | p=1/18/19/38, s=0 и высокая scale, ±, NULL | S-live: p=1/18/19/38, s=0/4/8/38, ±, ноль/NULL и точный scale. L-contract исключает SQLGlot rounding исходного literal. |
| T-04 | NUMBER | 50 decimal digits, граница precision engine, exponent, special values, NULL | O-live: exact coordinator strings для 50/200 digits, 201st digit HALF_UP до 200; normalized scale [-16384,16383], unit-coefficient boundaries/errors, +Infinity/-Infinity/NaN/NULL и trailing-zero normalization. Это precision типа Trino, не произвольная точность. |
| T-05 | VARCHAR/CHAR/JSON | Unicode, spaces, empty, NULL, date-like text, escaped/large/nested JSON | S-live: Unicode/empty/padded CHAR, date/base64-like VARCHAR, JSON object/string/null как текст и SQL NULL. Large/escaped JSON corpus отдельно не сертифицирован. |
| T-06 | VARBINARY/UUID/IPADDRESS | empty, 00ff, NULL; UUID; IPv4/IPv6 | S-live: empty/nonempty VARBINARY, UUID, IPv4/IPv6 и typed NULL; binary JSON wrapper и текстовый control различаются. |
| T-07 | DATE | negative year, year 0, >9999, NULL | S-live: -2001, year0, leap date и +10000, typed NULL. Это samples за диапазоном Python, не все крайние даты engine. |
| T-08 | TIME(P), TIME(P) WITH TIME ZONE | P=0..12, midnight/boundary, offset, NULL | S-live: оба семейства, каждый P=0..12 с независимым CAST rounding reference; midnight/upper time, UTC/+05:30 и typed NULL samples. |
| T-09 | TIMESTAMP(P), WITH TIME ZONE | P=0..12, upper/negative year, UTC/offset/IANA, NULL | S-live: оба семейства, каждый P=0..12; P12 negative/upper/+10000, year0, UTC/+05:30/Europe/Paris и typed NULL samples. |
| T-10 | INTERVAL YEAR TO MONTH / DAY TO SECOND | ±, qualifiers/leading precision, 12 fractional digits, nested/NULL | S-live: все 13 qualifiers, leading precision, 12 цифр, отрицательный year-month/-1 ps и typed NULL. P-contract: nested interval12, negotiation off/on; неизвестный синтаксис в read-only закрывается guard, а full передаёт SQL без переписывания. |
| T-11 | ARRAY/ROW | empty/NULL, unnamed/named/duplicate/quoted fields, arbitrary nesting | R-live: 5 cases / 31 checks с точными recursive values; R-contract: 2 driver/MCP tests. Весь product типов не заявлен. |
| T-12 | MAP | scalar и допустимые composite keys; nested maps, NULL values, non-colliding exact keys | M-live: 92 MCP calls / 14 raw probes, точные scalar/typed keys и nested MAP; composite/opaque raw tags. Четыре actual key collisions отклоняются до json.loads; structural decode необратимого key текста не заявляется. |
| T-13 | HyperLogLog/P4HyperLogLog, QDigest/TDigest, SetDigest | Реальные sketch values и NULL, opaque sibling controls | O-live: все 7 перечисленных sketch вариантов и NULL как exact base64, сопоставленный с native binary reference (P4 через HyperLogLog). R/O-live сохраняют opaque-adjacent typed children; semantic decoder отсутствует. |
| T-14 | Geometry/SphericalGeography, BingTile/KdbTree/Color и plugin-типы при наличии | Safe constant/aggregate probes, declared type, wire bytes/text/JSON, NULL | O-live: Geometry/SphericalGeography WKT POINT, BingTile/KdbTree JSON и color text с NULL; точное raw сохранение. Другие plugin modules не сертифицированы; KdbTree constructor подтверждён через full execute независимо от seed для read-only. |
| T-15 | VARIANT | Scalars, objects/arrays, typed numbers/temporal values, NULL и бинарный вариант при negotiation | O-live/O-contract: production VARIANT_BINARY и exact parquet-variant wrapper, typed/binary/nested/null distinctions. SQL temporal CAST precision loss до wire отмечен protocol-limited; semantic decoder не заявлен. |

В [release notes 484](https://trino.io/docs/current/release/release-484.html)
есть изменения interval precision и JSON semantics. Старые fixtures сами по себе
не удостоверяют новое wire-поведение. ARRAY/MAP/ROW и новые scalar cases следует
проверять через настоящий драйвер и затем доступный live coordinator.

## 5. Trino connections

Контракт: [trino-connections](../openspec/changes/enable-full-trino-compatibility/specs/trino-connections/spec.md).

| ID / требование | Статус базы и evidence | Acceptance check и ожидаемый результат | Tasks |
| --- | --- | --- | --- |
| CON-01 Явная конфигурация | `verified-contract` host/port/user/catalog/schema/CA/timeouts и native SQL input cap; SES-contract: начальные overrides и наследование для управляемой сессии; SES-limits-contract: квоты и сроки задаются при запуске и не становятся свойствами Trino. `verified-live` tiny/UTC; CON-config-contract/live: source, roles, tags и свойства переданы в stateless и managed запросах; catalog/schema/timezone подтверждены SQL. Поведение ограничения и отклонения проверено контрактом. | Current-context query плюс recorded headers; invalid/mutually exclusive settings отвергаются до SQL. | 4.1–4.2, 5.1 |
| CON-02 None и Basic | `verified-live` CON-auth-live: explicit none по loopback HTTP, explicit и legacy Basic через HTTPS/CA, неверные password/login и отсутствие Basic отвергнуты. `verified-contract` CON-auth-contract: строгий выбор метода, учёт .netrc исключён. | Local no-auth и trusted-CA Basic profiles, valid/invalid credentials; режим не подхватывает секреты другого auth mode. | 1.3, 5.2 |
| CON-03 JWT/OAuth2/certificate | `verified-contract` CON-auth-contract и CON-oauth-contract: проверка параметров, разрешение браузера и обновление OAuth2-токена. `verified-live` [CODEX-PYPI-AUTH-live](evidence/codex-pypi-020-auth-trino-484.json): локальный Keycloak, один вход на два запроса в одной сессии и отказ с выключенным браузером. `verified-live` [CODEX-PYPI-JWT-MTLS-live](evidence/codex-pypi-020-jwt-mtls-trino-484.json): локальный JWT RS256 и mTLS, успешное чтение и отказы. `available-unverified`: внешний OAuth2-провайдер, JWT issuer/JWKS и внешняя PKI. | JWT: проверить действительный токен, отсутствие токена и отказы по issuer, audience и сроку действия. mTLS: проверить доверенный, отсутствующий и недоверенный сертификаты. OAuth2: проверить вход, повторное чтение в сессии и отказ без браузера. | 5.2–5.3 |
| CON-04 Kerberos/GSSAPI extras | `verified-contract` CON-negotiate-contract: отдельные extras, нативные зависимости, настройки адаптеров, TLS challenge и отказ без смены метода. `verified-live` [CODEX-PYPI-AUTH-live](evidence/codex-pypi-020-auth-trino-484.json): чтение обоими адаптерами с билетом локального MIT KDC, отказ с пустым кешем. `available-unverified`: внешний realm. | Проверить оба адаптера по HTTPS с действующим билетом и пустым кешем; базовая установка не требует Kerberos/GSSAPI. | 5.4 |
| CON-05 TLS / insecure opt-in | `verified-live` CON-auth-live: private CA принят, недоверенный CA отвергнут. `verified-contract` CA path, HTTPS для всех методов с секретами, валидная клиентская пара, нет credentials на чужом origin. В локальном TLS/MCP тесте тот же доверенный CA принят при совпадении имени, несовпадение отклонено до HTTP. Отключение проверки TLS и HTTP с секретами не поддерживаются. | Invalid hostname/CA, missing cert/key, no silent verify=false; HTTP с секретами отклоняется; настройки для отключения TLS-проверки нет. | 5.1–5.2 |
| CON-06 Identity и headers | `verified-contract` SES-contract: аргументы сессии не меняют адрес, авторизацию или режим; SES-state-contract: SQL user/roles и Original-* обновляются и сбрасываются в одном ID. `verified-live` SES-state-live: Basic fixture сохраняет native отказ impersonation. CON-config-contract: отдельные Basic и extra credentials в TLS, без заголовков авторизации на другом origin. CON-config-live: catalog role NONE принята coordinator. CON-auth-contract: TRINO_AUTH_USER и TRINO_USER раздельны, без изменения пользователя после отказа; CON-auth-live: неверный Basic principal не подменяется TRINO_USER. CON-negotiate-contract: Kerberos principal не меняет SQL user. Connector с extra credentials и вход через внешнего provider не проверялись. | principal vs user, roles/extra credentials, protected headers и server ACCESS_DENIED; два connections не делятся credentials/context. | 4.1, 4.3, 5.1–5.4 |
| CON-07 Response state updates | SES-state/SES-prepared/SES-tx-contract и live: terminal context/prepare updates, PATH, и STARTED/CLEAR для ручного SQL; успешная смена identity только wire. Валидный terminal error с CLEAR отдельно проверен wire. SES-cleanup-contract/live: terminal CLEAR и результат ROLLBACK учитываются при закрытии сессии, активный broken connection проверен wire. CON-spool-contract/live: сохраняются заголовки SET SESSION и зона при negotiated spooling. | Audit set/clear catalog/schema/session/role/auth/prepared/transaction/path headers и следующий запрос. Проверены изменения контекста, подготовки и transaction ID через scoped HTTP adapter. | 1.2, 4.1, 4.3–4.6, 5.5 |
| CON-08 Direct/spooled encodings | `verified-contract` CON-spool-contract: direct/fallback, json/json+lz4/json+zstd inline и scoped TLS storage, точные MAP/temporal/binary, session updates, ошибочная negotiation без повторного DDL. `verified-live` CON-spool-live: все четыре режима, inline и настоящие сегменты через COORDINATOR_PROXY. CORPUS-live: равные значения и нативный TABLE_NOT_FOUND (46), один POST на формат. Внешний storage, SSE-C и worker redirect — `available-unverified` live. | Сравнить значения, типы, лимиты и response headers; отказ на неверном encoding/segment/redirect без повторной отправки SQL. | 5.5, 7.1 |
| CON-09 Timeouts и ambiguous outcome | `verified-contract` DEADLINE-contract проверяет HTTP/SQL бюджеты и bounded cleanup, CANCEL-contract — безопасную диагностику отказа отмены. ERROR-contract различает отказ подключения до отправки, потерю ответа и HTTP-ошибку при чтении страницы после отправки записи. `verified-live` DEADLINE-live: ожидающие read-only запросы отменены на Trino 484 по обоим бюджетам. WRITE-FAULT-contract/live: отказ DELETE, поздняя ошибка после update count и фактически применённые INSERT/COMMIT с потерей ответа. | Проверить таймауты запроса/страницы, очередь, отказ сетевого cleanup, корректный outcome и единственную отправку SQL. | 6.1–6.4 |
| CON-10 Redaction и воспроизводимость | `verified-contract` baseline CLI и X-contract: configured password не попадает в text/structured error, argument validation не выводит raw input. CON-config-contract: extra credentials и представления URL encoding удаляются из ошибок MCP, warnings и stderr; проверка TLS заголовка не равна live connector auth. CON-auth-contract: JWT, raw/Base64 Basic не выдаются в диагностике; пути PEM не отражаются в ошибке старта. Отчёты обезличены. CON-oauth-contract: динамические OAuth2-токены скрыты в ответах MCP; callback URL и provider error не появляются в stderr и MCP. CON-negotiate-contract: нативные ошибки, principal и тестовые токены скрыты. | Sentinels для password/JWT/OAuth/private key/extra headers в nested exceptions, stdout/stderr/JSON/report; сохраняются категории/query IDs, секреты отсутствуют. | 5.1–5.4, 6.3, 7.4 |

## 6. MCP interface

Контракт: [mcp-interface](../openspec/changes/enable-full-trino-compatibility/specs/mcp-interface/spec.md).

| ID / требование | Статус базы и evidence | Acceptance check и ожидаемый результат | Tasks |
| --- | --- | --- | --- |
| MCP-01 Tools и capabilities | `verified-contract` X-contract и `verified-live` X-live: 8 tools на `73e8d3e`, совместимые шесть read contracts, execute и lazy get_capabilities. SES-contract: открытие/закрытие сессии в tools/list и calls, владение и `supports_managed_sessions: true`. SES-limits-contract: фактические квоты и сроки жизни в capabilities. SES-prepared/SES-tx-live: семейства `prepared_statements` и `transactions` публикуются для full. LOAD-contract: capabilities публикует общие лимиты и отвечает при насыщении SQL-пула. | Actual stdio tools/list и calls; existing arguments/output schemas остаются совместимыми; capabilities не обещает незапущенный full mode и не раскрывает secrets. | 3.5, 4.1–4.5, 6.6 |
| MCP-02 Truthful annotations | `verified-contract` X/SES-contract и `verified-live` X-live: read/execute/capabilities hints и независимый runtime отказ. Сессионные tools не read-only и не idempotent. | Проверить read-only/idempotent/destructive hints для каждого tool плюс независимый runtime policy отказ. | 3.5, 4.1 |
| MCP-03 Structured results/errors | `verified-live` X-live: statement schema, native error code/ID и isError. `verified-contract` E/X-contract: late error, nullable counts и outcome_unknown при pending result truncation. ERROR-contract: прежние пять полей, нативные имя/код/ID, безопасный статус в локальной HTTP-ошибке и outcome по подтверждённости запроса. | Success output schema; native errors code/query ID; nullable update count; outcome_unknown и isError=true при неподтверждённой мутации. | 2.5, 3.5, 6.3 |
| MCP-04 Limits и completion | `verified-live` baseline truncation и X-live reported cap10. `verified-contract` X-contract min(100,cap), overcap pre-wire и pending truncation не выдан за успех; E/LIMIT-contract: UTF-8 бюджет со всеми метаданными, точная граница и безопасная ошибка при metadata overflow. | Explicit max_rows >cap отвергается; omitted default=min(100,cap), включая cap10; bytes включают новые metadata; truncation не выдумывает terminal success. | 3.5, 6.5 |
| MCP-05 Cancellation и независимость | `verified-contract` и `verified-live`: CANCEL — отмена уведомлением и EOF на Trino 484, исполнявшийся запрос получает DELETE, независимая сессия отвечает. DEADLINE — независимые таймауты SQL/HTTP, очистка при таймауте. SES-cleanup — worker закрывает свой курсор. LOAD-contract: stdio остаётся доступен при заполнении слотов, EOF очищает очереди и принадлежащие клиенту сессии. | MCP cancel/deadline/disconnect достигает worker/cursor; reachable coordinator получает DELETE; failure отражён; другая session отвечает в пределах quotas. | 4.2, 4.6, 6.1–6.2, 6.6 |
| MCP-06 Stdout/privacy/lazy connect | `verified-contract` X-contract: lazy tools/list/capabilities, strict raw validation без input echo, configured password redaction в тексте и diagnostics; actual stdio auto/legacy. SES-contract: первый SQL начинает сетевой обмен; ошибки не повторяют отклонённый контекст. CON-oauth-contract: discovery и открытие сессии без логина, браузер только по opt-in, callback URL и токены не попадают в MCP/stdout/stderr. CON-negotiate-contract: до открытия сессии или SQL нет проверки native runtime и билета; при отказе stdout/stderr не содержат нативную диагностику. LOAD-contract: stdin EOF, структурированный отказ и ошибки валидации не выводят введённые секреты или аргументы. | tools/list без Trino network/login, stdout только MCP; selected auth запускается по необходимости, failure не раскрывает tokens/SQL/parameters. | 3.5, 4.1, 5.3–5.4, 6.6 |

## 7. Compatibility verification

Контракт: [compatibility-verification](../openspec/changes/enable-full-trino-compatibility/specs/compatibility-verification/spec.md).

| ID / требование | Статус базы и evidence | Acceptance check и ожидаемый результат | Tasks |
| --- | --- | --- | --- |
| VER-01 Версионированная матрица | `verified-live` CORPUS-live для исполнимого корпуса Trino 484, остальные границы классифицированы отдельно. | У каждой из 52 requirement rows есть ID, статус/граница, test plan и task; после реализации добавить actual command/version/evidence без автоматического наследования статуса. | 1.1, 7.1 |
| VER-02 Локальные fixtures | F-live startup/stop и F-contract safety tests; N/X-live и SES-state/SES-prepared/SES-tx-live используют одноразовые Memory/TPCH/TLS/Basic fixtures. Подтверждена очистка принадлежащих сценарию ресурсов и runtime без смены Docker context. CORPUS-live повторил работу на отдельных принадлежащих прогону профилях и подтвердил их удаление. | Clean startup/stop TPCH+Memory+TLS/Basic, unique owner namespace, selective cleanup и отчёт leftovers; без внешней БД/смены глобального Docker context/secrets в git. | 1.3–1.4 |
| VER-03 SQL corpus | `verified-live` B/S/R/M/O-live read corpus, N-live UDF/batch/binding, X-live (29 случаев, 278 проверок) SELECT/metadata/DML/DDL/CALL и ошибки; SES-state 114/114, SES-prepared 45/45, SES-tx 55/55 через stdio. CORPUS-live повторил эти сценарии на текущей реализации и добавил Hive rollback записанных данных. | SQL-01..05 и native connector errors; успешные count/no-data cases, UDF/batch, controlled CALL. | 3.2–3.4, 4.3–4.5, 7.1 |
| VER-04 Полный каталог типов | `verified-live` S/R/M/O-live: 30 scalar MCP calls/300 values, 5 recursive cases/31 checks, 92 MAP calls/14 raw probes, 20 opaque/NUMBER/VARIANT cases/156 checks. Все 15 listed families имеют scoped evidence; необратимые MAP keys и coordinator CAST limits отмечены явно. CON-spool-contract/live подтверждает отдельные representative typed cases; эквивалентность каждой комбинации тип × формат отдельно не проверялась. | ENC-01..10/T-01..15 с actual values и negotiation metadata; не пропускать недоступный тип без причины. | 2.1–2.4 |
| VER-05 Stateful/transaction proof | SES-state/SES-prepared/SES-tx contract/live: контекст, подготовка, транзакции, изоляция и pre-wire/native отказы; смена user только wire. F-live/SES-tx-live: подтверждённый read COMMIT/ROLLBACK и Memory write conflict с неизменными данными. SES-cleanup-contract/live: ROLLBACK при освобождении сессий; CANCEL-live подтвердил DELETE на активном EOF; отказ транспорта при очистке отдельно проверен по wire. CORPUS-live: отдельные транзакции Hive подтверждают COMMIT, явный ROLLBACK и ROLLBACK при close_session по наблюдаемым данным. | SES-01..06 через real-driver wire fixtures; live cases где доступны; mock rollback не считается live изменением данных. | 4.1–4.6, 7.1 |
| VER-06 Connections/protocol proof | CON-auth-live: 40/40 для none и Basic, включая прежнюю конфигурацию и отказы. Контрактные тесты охватывают аутентификацию на уровне протокола; `verified-live` CODEX-PYPI-AUTH-live и CODEX-PYPI-JWT-MTLS-live подтверждают локальные OAuth2, Kerberos/GSSAPI, JWT и mTLS через Codex и пакет из PyPI. CON-config-contract/live: начальные настройки и защита extra credentials на wire; 72/72 на Trino 484 подтверждают несекретные свойства. CON-spool-live подтверждает direct и все три формата через COORDINATOR_PROXY; внешние способы получения сегментов описаны в CON-08. | Локальные auth profiles и отказы, optional adapter tests, direct/spooled equivalence; внешние провайдеры имеют отдельный статус. | 5.1–5.5 |
| VER-07 Timeout/cancel/write ambiguity | `verified-contract` и `verified-live` DEADLINE/CANCEL: два лимита, единственная отправка, отложенные и выполняющиеся запросы отменяются по таймауту, MCP notification или EOF. `verified-contract` ERROR-contract: категории ошибок до и после возможной отправки SQL; WRITE-FAULT-contract: отказ DELETE и поздняя нативная ошибка. `verified-live` WRITE-FAULT-live: один INSERT и один COMMIT действительно завершились; MCP не подтвердил неизвестный ему исход. `verified-contract` LOAD-contract: насыщенный stdio EOF подтверждает отмену каждой активной операции и очистку транзакций. | Controlled coordinator failures, accepted write with lost response, lost rollback/cancel; bounded cleanup, единственный submission, truthful outcome_unknown. | 6.1–6.4, 6.6 |
| VER-08 Limits/concurrency | LIMIT-contract проверяет точные лимиты строк и байтов и целостность результата; SES-contract подтверждает изоляцию двух MCP-подключений. SES-limits-contract охватывает квоты сессий, истечение срока и параллельные операции на разных подключениях к Trino. `verified-contract` LOAD-contract: предел активных/ожидающих операций, перегрузка, дедлайн очереди, изоляция managed/stateless/legacy и штатный EOF. | Boundary bytes/metadata/rows плюс bounded parallel workload, quotas, same-ID serialization, shutdown; ни одной утечки состояния. | 4.2, 6.5–6.6 |
| VER-09 MCP/Python/packaging | `verified-contract` X-contract и `verified-live` X-live совместимых read tools и нового execute через stdio. PY-contract: матрица Python 3.11–3.14 для checkout. `verified-contract` PKG-contract: чистые установки wheel и sdist 0.2.0 на всех четырёх версиях, без auth extras. `verified-live` PKG-live: оба установленных пакета на CPython 3.13.14 и Trino 484 HTTPS Basic. [CODEX-PYPI-live](evidence/codex-pypi-020-trino-484.json): пакет из PyPI через Codex App Server, `INSERT`, DDL и `CALL` на отдельном Trino 484. | Existing read-tools и new execute по MCP; Python table ниже, wheel+sdist clean install и representative read/full call из установленного пакета. | 7.3, 7.5 |
| VER-10 Сравнение и завершение | `verified-live` B-live — исторический baseline; AKKO-live — отдельный повтор на `408fac7` с Akko 0.10.2: 19 общих read-вызовов на сервер; 105 и 106 проверок соответственно. Совпадающие значения, различия форматов и сигнализация ошибок описаны в [сравнении](comparison.md#current-checkout-comparison). | Одинаковые данные, права и запросы; различия формата и сигнализации ошибок отражены отдельно. Отчёт различает вызовы MCP и проверки; производительность не сравнивается. Итоговая сверка задач и доказательств — в [журнале 7.6](../openspec/changes/enable-full-trino-compatibility/progress.md#2026-12-18--76-итоговая-сверка). | 7.1–7.2, 7.6 |

## Python и поставка

| CPython | Checkout: macOS arm64 и Ubuntu 24.04 x86_64 | Чистые установки wheel и sdist 0.2.0 |
| --- | --- | --- |
| 3.11.15 | `verified-contract`: 727 тестов на каждой ОС, Ruff и mypy прошли. | `verified-contract`: оба артефакта на обеих ОС, MCP stdio read/full. |
| 3.12.13 | `verified-contract`: 727 тестов на каждой ОС, Ruff и mypy прошли. | `verified-contract`: оба артефакта на обеих ОС, MCP stdio read/full. |
| 3.13.14 | `verified-contract`: 727 тестов на каждой ОС, Ruff и mypy прошли. | `verified-contract`: оба артефакта на обеих ОС; `verified-live`: оба на macOS, Trino 484 HTTPS Basic. |
| 3.14.6 | `verified-contract`: 727 тестов на каждой ОС, Ruff и mypy прошли. | `verified-contract`: оба артефакта на обеих ОС, MCP stdio read/full. |

[Workflow](../.github/workflows/ci.yml) повторяет checkout и package smoke на
Ubuntu 24.04 x86_64; [прогон 0.2.0](https://github.com/wa-pis/just-another-mcp-trino/actions/runs/50247853805).
Установка использует `uv 0.11.23` и базовые зависимости с хешами из `uv.lock`,
без auth extras и dev-зависимостей в чистых окружениях артефактов. MCP stdio
запускается отдельным процессом с временным HOME и локальным fixture.
Подробности checkout — в [журнале 7.3](../openspec/changes/enable-full-trino-compatibility/progress.md#2026-12-18--73-матрица-python-311314),
поставки — в [журнале 7.5](../openspec/changes/enable-full-trino-compatibility/progress.md#2026-12-18--75-дистрибутивы-020).
Проверки не охватывают free-threaded Python, Windows или внешний вход.

Базовая установка не должна требовать Kerberos/GSSAPI native prerequisites.
Optional auth extras проверяются отдельно; отсутствие внешнего realm/provider
не блокирует unit/contract suite и не превращается в фиктивный live success.
Публичная публикация пакета и hosted HTTP MCP не являются критерием этого change.

## Границы итогового прогона

Стенды подтверждают Trino 484 и указанные в матрице каталоги. Memory не
выполняет UPDATE/DELETE/MERGE и не подтверждает откат записи; видимый эффект
COMMIT и ROLLBACK проверен отдельно на Hive. Для составных ключей MAP
используется tagged raw с ограниченной обратимостью. Округление VARIANT или
других значений на стороне coordinator нельзя исправить после получения raw.

Живые подключения проверены без авторизации, с HTTPS Basic, JWT RS256 и
mTLS, через OAuth2 с локальным Keycloak и через Kerberos/GSSAPI с локальным
MIT KDC. Внешние OAuth2-провайдеры, JWT issuer/JWKS, внешняя PKI, внешние
KDC/AD, делегирование, обязательная взаимная аутентификация Kerberos и внешняя
авторизация коннекторов остаются `available-unverified`. Тест OAuth2
использовал браузерный помощник; обычный браузер и обновление токена с реальным
провайдером в этом прогоне не проверялись.

Для spooling на Trino проверен COORDINATOR_PROXY; внешний storage, worker redirect
и SSE-C отдельно остаются `available-unverified`. Проверки закрытия относятся
к штатному MCP EOF и обработанным ошибкам транспорта. В CODEX-PYPI-HIVE-EOF-live
EOF подан на `stdin` работающего MCP-процесса; закрытие приложения Codex
и принудительное завершение процесса этим прогоном не проверялись.

## Как обновлять evidence

Для каждого нового результата записываются ID case, commit пакета, Python/driver/
Trino versions, connector/profile, безопасная команда, expected/actual, статус
и путь к отчёту без секретов. Credentials, `.env`, private certificates и runtime
payload dumps не коммитятся. Падение проверки получает `failed`; невозможность
проверить не переименовывается в успех. Tagged raw допустим только с точным
описанием типа/кодирования и подтверждёнными границами обратимости.

Рекомендуемый порядок сверки — tasks 1.2–1.4, затем ENC/SQL/SES/CON/MCP,
после них VER и Python/package matrix. Эта карта не отмечает checkboxes и не
меняет статус задач OpenSpec автоматически.
