# Передача native SQL и параметров

`StatementExecutor(settings).execute(sql, parameters=None, session_id=None,
max_rows=None)` — внутренний сервис, проверенный в задачах 3.2–3.3.
Публичный [MCP-инструмент execute](mcp-execution.md) использует этот сервис;
прежние инструменты чтения сохраняют свой контракт.

Передача произвольного native SQL требует явного `TRINO_ACCESS_MODE=full`. Исходный SQL передаётся
официальному драйверу без SQLGlot round-trip, разбиения по точкам с запятой и
самостоятельного связывания параметров. Грамматику и права проверяет Trino.
Один вызов не превращается в последовательность SQL-команд.

[Живой сценарий](../scripts/trino_native_smoke.py) использует только настройки
созданного локального стенда после проверки его ownership, HTTPS, CA, Basic Auth
и версии Trino 484. Он создаёт свежую схему Memory, отказывается использовать
существующую и удаляет собственные объекты после проверки.

На Trino 484, драйвере 0.341.0 и Python 3.13.14 прошли **107 из 107 проверок
в 12 случаях**. Восемь успешных ответов имеют `completion: "completed"`,
`truncated: false` и пустой список предупреждений. Три проверки политики
не отправили ни одного SQL POST. Неверный batch был передан одним неизменённым
POST и отклонён координатором с `SYNTAX_ERROR`, кодом 1 и доступным query ID;
первая таблица не появилась. После DROP отсутствие собственной схемы проверено.

| Проверка | Наблюдаемое поведение |
| --- | --- |
| Native SQL UDF | Тело `BEGIN ...; ...; END`, кириллица в комментарии и CRLF доходят без изменения; функция возвращает 42. |
| Точные литералы | `timestamp(12)` сохраняет 12 знаков; `DECIMAL(38,18)` сохраняет исходное значение. |
| Несколько верхнеуровневых команд | Координатор отвечает `SYNTAX_ERROR`; первая CREATE не создаёт таблицу. |
| Параметры драйвера | BIGINT выше точного диапазона JavaScript, DOUBLE, DECIMAL, отрицательная и верхняя даты через CAST, Python date, кавычки и NULL возвращаются точно. |
| Изменение с параметрами | INSERT сохраняет SQL-подобный текст как данные; целевая таблица существует и содержит ровно вставленную строку. |
| Stateless EXECUTE IMMEDIATE | Прямой `EXECUTE IMMEDIATE 'SELECT ? AS answer' USING 42` работает без сессии. |
| Read-only | CREATE и изменяющий EXECUTE IMMEDIATE отклоняются до отправки SQL; таблица отсутствует. |
| Stateful SQL без сессии | `USE` отклоняется до отправки SQL. |

Передача без параметров наблюдается прозрачной обёрткой публичного
`requests.adapters.HTTPAdapter.send`. Она сравнивает тело POST с исходным
`sql.encode("utf-8")` и считает отправки. Сам запрос передаётся прежнему адаптеру
без изменения. В отчёт попадают только результаты сравнения и счётчики;
заголовки, адреса и тела с генерируемыми идентификаторами не сохраняются.

Фактические точные значения: `2024-01-02T03:04:05.123456789012` и
`12345678901234567890.123456789012345678`. Связанные параметры сохранили
`9007199254740993`, `1.25`, даты `-2001-08-22`, `9999-12-31` и
`2024-02-29`, строку с кавычкой и SQL-подобным текстом, а также `NULL`.

При внешнем `parameters` официальный драйвер создаёт
`EXECUTE IMMEDIATE ... USING ...`. Сценарий проверяет одну отправку прикладного
оператора и допускает отдельный служебный probe драйвера
`EXECUTE IMMEDIATE 'SELECT 1'`. INSERT дополнительно проверяется независимым
чтением Memory. В обоих связанных вызовах наблюдалась ровно одна прикладная
отправка; дополнительных probe не было, поскольку проверочные запросы стенда
уже заполнили кеш возможностей драйвера. Проверка не подменяет методы драйвера
и не интерполирует
параметры в исполняемый SQL.

Прямой EXECUTE IMMEDIATE и обычный SELECT с внешними параметрами — независимые
пути. Вложенная обёртка EXECUTE IMMEDIATE при передаче внешнего `parameters`
уже такому SQL здесь не заявляется. Изменяющие контекст команды требуют
[управляемой сессии](mcp-sessions.md); этот сценарий проверял только отказ
для одноразового вызова.

Для повторения подготовьте [локальный стенд](local-trino.md), затем выполните:

```sh
.venv/bin/python scripts/trino_native_smoke.py
```

Обезличенный результат сохраняется в
[`evidence/native-trino-484.json`](evidence/native-trino-484.json).
Он относится к внутреннему сервису, проверенным типам параметров, Memory и
Trino 484. Публичный MCP-доступ к записи, все коннекторы, сетевые повторы,
транзакции и производительность этим сценарием не подтверждаются.


## Входная политика и сессия

Сервис ограничивает исходный SQL через `TRINO_MAX_SQL_LENGTH`: по умолчанию
100000 символов, допустимо 1–100000. Пустой текст и текст только из whitespace
или завершённых комментариев отклоняются до подключения. В full не удаляются
даже внешние пробелы, комментарии или завершающий semicolon. Trino
[`singleStatement: statement EOF`](https://github.com/trinodb/trino/blob/484/core/trino-grammar/src/main/antlr4/io/trino/grammar/sql/SqlBase.g4#L30-L32)
проверяет весь текст; внутренние semicolons SQL UDF сохраняются.

В `read-only` новый сервис допускает прежние SELECT/CTE/VALUES/set operations,
ограниченные SHOW CATALOGS/SCHEMAS/TABLES/COLUMNS/FUNCTIONS/SESSION и DESCRIBE/DESC,
а также неисполняющий EXPLAIN с известными TYPE/FORMAT options над разрешённым
чтением. Нераспознанные metadata forms и запросы с passthrough отклоняются.
Прежние MCP `query`/`explain` используют свой исходный guard; их API не расширен.

USE, SET/RESET, роли/авторизация, prepared statements и START/COMMIT/ROLLBACK
требуют управляемой сессии. В режиме full действительный ID разрешает
USE/SET/RESET, включая часовой пояс, PATH, роли и авторизацию, и работу с
именованными подготовленными запросами. Значение `query_max_run_time` остаётся
настройкой сервера. Транзакционные команды пока запрещены, в том числе в
`PREPARE ... FROM`. Сервер проверяет префикс тела `PREPARE` до сохранения,
чтобы через именованный `EXECUTE` нельзя было вызвать запрещённую команду
или изменить `query_max_run_time`. Неизвестный, чужой, закрытый или истёкший ID
отклоняется до SQL. Подробнее см. [контракт сессий](mcp-sessions.md).
`DESCRIBE OUTPUT (query)` является самостоятельной native формой, а
`DESCRIBE INPUT/OUTPUT prepared_name` требует сессии.
`EXECUTE IMMEDIATE` с literal SQL классифицируется по его содержимому:
в Trino [QueryPreparer](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/execution/QueryPreparer.java#L61-L89)
разбирает и исполняет внутренний statement, поэтому обёртка вокруг SET/USE/COMMIT
не делает команду stateless. IMMEDIATE без string literal может быть именем
prepared statement и также требует сессии.

Это проверка только префикса, без полного SQL parser. Она использует ASCII
keywords/whitespace, CR/LF boundaries, ненаслоенные block comments и точное
декодирование normal/U& literals с UESCAPE из
[грамматики Trino 484](https://github.com/trinodb/trino/blob/484/core/trino-grammar/src/main/antlr4/io/trino/grammar/sql/SqlBase.g4)
и [AstBuilder](https://github.com/trinodb/trino/blob/484/core/trino-parser/src/main/java/io/trino/sql/parser/AstBuilder.java#L4554-L4632).
Неизвестный full-mode синтаксис остаётся для coordinator; BOM/Unicode whitespace
не переписываются в другой SQL. Вложенные dynamic wrappers не поддерживаются
coordinator 484 и дополнительно ограничены локальным сканированием в 16 уровней.
Для обычного SQL массив `parameters` передаётся через публичный
`cursor.execute(sql, parameters)`. При необходимости сам драйвер выполняет
служебные PREPARE/EXECUTE/DEALLOCATE со своим именем. Для пользовательского
именованного `EXECUTE` передавайте значения через нативный `USING` в SQL.
MCP не подставляет значения вместо `?` и не переписывает prepared statements.
Ошибки локальной проверки не включают исходный SQL или значения.

[Wire tests](../tests/test_native_execution.py) отдельно проверяют новый сервис
с настоящим драйвером: exact forwarding, native errors, stateful pre-wire отказ,
оба режима driver binding и единственную отправку мутации после disconnect/503.
[Граничные проверки](../tests/test_statement_policy.py) подтверждают lexer,
Unicode literals, read-only wrappers и отсутствие вызовов SQLGlot в full.
Полная диагностика outcome_unknown после сетевых ошибок остаётся задачей 6.3;
отсутствие повторной отправки не доказывает отсутствие эффекта записи.
