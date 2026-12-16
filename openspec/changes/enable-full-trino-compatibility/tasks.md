## 1. База проверки и локальная среда

- [x] 1.1 Зафиксировать матрицу возможностей Trino 484, драйвера и Python 3.11–3.14 со ссылками на источники, ожидаемыми результатами и статусами доказательств; проверить, что каждое семейство семи specs имеет строку матрицы и тестовый план.
- [x] 1.2 Подготовить wire fixtures и MCP test client для результатов, headers и ошибок, сопоставить headers Trino 484 с драйвером, включая SQL path gap; проверить исходные 152 теста и регрессии 0.1.1 и выбрать проверяемое обновление драйвера либо изолированный публичный HTTP-session adapter для недостающих headers.
- [x] 1.3 Добавить воспроизводимый disposable Trino profile с TPCH и writable Memory, HTTPS/Basic, уникальным namespace и cleanup; проверить запуск/остановку без смены пользовательского Docker context и без tracked secrets.
- [x] 1.4 Подтвердить возможности fixture прямым драйвером: CREATE/INSERT/SELECT/DROP и фактические ограничения DML/CALL/транзакций; сохранить evidence и проверить, что тест не обращается к внешней БД.

## 2. Полнота представления результатов

- [x] 2.1 Завершить scalar codecs для всех числовых, временных, interval, textual, JSON, UUID/IPADDRESS и binary семейств; wire/live тестами проверить границы, NULL, пустые значения, Unicode, NaN/Infinity и все 12 цифр.
- [x] 2.2 Проверить рекурсивные ARRAY/ROW, quoted/duplicate/unnamed fields и opaque siblings; тестами подтвердить порядок, NULL и сохранение известных дочерних представлений при неизвестном типе.
- [x] 2.3 Реализовать MAP со всеми доступными скалярными и составными ключами, включая tagged raw при необратимом wire format; проверить отсутствие коллизий, уплощения ключей и потери временной/числовой точности.
- [x] 2.4 Проверить доступные opaque, spatial, sketch, NUMBER и VARIANT representations; для каждого зафиксировать decoder/raw/ограничение с фактическим probe, не считать отсутствие модуля успешным декодированием.
- [x] 2.5 Расширить модель результата nullable update_type/update_count, warnings и completion metadata; тестами проверить SELECT, DML с нулём/ненулевым affected count, DDL/CALL без строк и позднюю ошибку после первой страницы.

## 3. Native SQL и режим выполнения

- [x] 3.1 Добавить валидируемый TRINO_ACCESS_MODE=read-only|full с read-only default; тестами проверить прежнюю конфигурацию, отклонение неверного режима и pre-wire отказ на пользовательские мутации в read-only.
- [x] 3.2 Реализовать full-mode execute исходного SQL без SQLGlot round-trip и разбиения по semicolon; wire/live тестами проверить byte-for-byte SQL, SQL UDF с внутренними semicolon и отказ coordinator на batch до побочных эффектов.
- [x] 3.3 Поддержать parameter binding официального драйвера и stateless EXECUTE IMMEDIATE; тестами проверить числа, даты, строки с кавычками, NULL и отсутствие ручной SQL-интерполяции или повтора изменяющего statement.
- [ ] 3.4 Проверить end-to-end SELECT/SHOW/DESCRIBE/EXPLAIN, поддерживаемые DML/DDL и CALL; подтвердить rows/update counts и прозрачную ошибку Trino для неподдерживаемой connector операции.
- [ ] 3.5 Добавить execute/get_capabilities и совместимые MCP schemas/annotations; tools/list и actual stdio tests должны подтверждать прежние read-tools, truthful annotations, runtime policy и isError=true на ошибках.

## 4. Сессии, prepared statements и транзакции

- [ ] 4.1 Реализовать open_session/close_session, непрогнозируемые owner-scoped handles и валидируемый начальный контекст; тестами проверить недоступность чужого/неизвестного handle и отсутствие секретов в результате.
- [ ] 4.2 Добавить session quotas, idle TTL, lifetime и последовательность одного connection; параллельными тестами подтвердить независимость разных сессий, предсказуемый отказ/ожидание и отсутствие утечек.
- [ ] 4.3 Поддержать USE/SET/RESET/roles/SQL path и response header updates в full-mode session с решением header gaps из 1.2; проверить сохранение и сброс состояния, изоляцию и явный pre-wire отказ без session_id.
- [ ] 4.4 Поддержать PREPARE/EXECUTE/DEALLOCATE и DESCRIBE INPUT/OUTPUT внутри managed session; live/wire тестами проверить повторное использование, удаление prepared statement и независимость одноимённых statements разных сессий.
- [ ] 4.5 Реализовать START TRANSACTION/COMMIT/ROLLBACK через фактический driver/header lifecycle; wire tests должны проверить transaction identifiers, errors/clear, а live matrix — реальный результат либо точную connector limitation.
- [ ] 4.6 Обработать close/expiry/disconnect/broken connection: cancel cursors, rollback незавершённой транзакции и invalidation handle; тестами подтвердить отсутствие implicit commit и незаметной подмены новой сессией.

## 5. Подключения, авторизация и протокол

- [ ] 5.1 Расширить configuration для source, roles, tags, session properties и context; тестами проверить применённые headers, противоречивые параметры, валидируемые limits и redaction extra credentials.
- [ ] 5.2 Реализовать единый auth adapter для none/Basic/JWT/certificate с совместимостью 0.1.1; контрактными тестами проверить все конфигурации, live none/Basic и ранние ошибки отсутствующих сертификатов/токенов.
- [ ] 5.3 Подключить OAuth2 через официальный driver flow с lazy initialization; тестами проверить отсутствие browser/login на tools/list, корректный challenge/refresh и безопасную ошибку без внешнего provider.
- [ ] 5.4 Добавить optional Kerberos/GSSAPI extras и проверку их prerequisites; тестами проверить адаптеры и объяснимые ранние ошибки без fallback/утечек, пометить внешнюю live-интеграцию отдельно.
- [ ] 5.5 Проверить direct и поддерживаемые spooled/compressed result encodings, response session headers и negotiated errors; одинаковые fixtures должны сохранять values/types и не вызывать повтор submission ради смены формата.

## 6. Завершение, отмена и ошибки

- [ ] 6.1 Применить request/query deadlines к новым операциям с учётом queue/planning; bounded tests должны подтверждать timeout, освобождение ресурсов и отсутствие зависшего ожидания сессии.
- [ ] 6.2 Связать MCP cancellation с исполняющим Trino cursor/query; проверить живой ограниченный долгий запрос, disconnect клиента и сохранение отзывчивости другой сессии, а не только отмену await wrapper.
- [ ] 6.3 Ввести последовательную классификацию execution errors и outcome_unknown; wire tests должны сохранять доступные code/query ID, MCP isError и различать потерю ответа, отказ coordinator и неподтверждённое завершение.
- [ ] 6.4 Проверить потерю ответа после записи и COMMIT, отказ DELETE cancellation и поздний terminal error; assertions должны доказывать единственный submission и отсутствие ложной гарантии rollback/отсутствия изменений.
- [ ] 6.5 Перепроверить row/UTF-8 byte budget с update/warnings/completion metadata; тесты должны покрывать точную границу, рост metadata, oversized first row, binary и composite keys без частичного повреждения значения.
- [ ] 6.6 Проверить общую concurrency policy и shutdown всех сессий/операций; stress fixture малого размера должен подтвердить ограниченные ресурсы, изоляцию, cleanup и отсутствие секретов в stdout/stderr/errors.

## 7. Итоговая проверка, документация и поставка

- [ ] 7.1 Запустить полный read-only/full live corpus на disposable Trino и заполнить фактическую матрицу; каждый обязательный known-gap/failed должен быть устранён, недоступные внешние интеграции и protocol limitations — явно перечислены.
- [ ] 7.2 Повторить сопоставимую проверку с Akko на эквивалентных поддерживаемых сценариях; сохранить обезличенный отчёт, различить ошибки/форматы/контекст и не делать вывод о скорости по нескольким SELECT 1.
- [ ] 7.3 Прогнать pytest, ruff check, ruff format --check и mypy, добавить воспроизводимую CI matrix Python 3.11–3.14; убедиться, что базовые tests не требуют внешних credentials и optional auth extras.
- [ ] 7.4 Обновить README, конфигурационные примеры, описание JSON codecs, full mode, session/transaction semantics, migration и compatibility matrix; проверить примеры запуска и отсутствие действующих secrets/runtime files в git.
- [ ] 7.5 Обновить версию после стабилизации контракта, собрать wheel/sdist и проверить чистые установки на matrix Python; smoke tests должны запускать stdio MCP и representative read/full calls из установленного пакета.
- [ ] 7.6 Выполнить strict OpenSpec validation и финальную сверку specs/tasks/evidence, запушить проверенную ветку codex/full-trino-compatibility, открыть или обновить draft PR; убедиться в чистом checkpoint и приостановить автоматизацию после завершения всех задач.
