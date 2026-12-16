# Представление результатов Trino

Контракт ветки `enable-full-trino-compatibility` проверяется на Trino 484 и
официальном driver 0.341.0. Колонки сохраняют объявленный Trino-тип; строки —
позиционные массивы. Преобразование определяется типом колонки, а не содержимым
похожей на дату, число или base64 строки. Статусы и границы доказательств — в
[матрице](compatibility-matrix.md).

| Семейство | JSON-представление |
| --- | --- |
| BOOLEAN | `true` / `false` |
| TINYINT, SMALLINT, INTEGER, BIGINT | Точное целое JSON-число, включая `9007199254740993` |
| REAL, DOUBLE | Конечное JSON-число; специальные значения — строки `NaN`, `Infinity`, `-Infinity` |
| DECIMAL, NUMBER | Точная строка coordinator, без преобразования через float; NUMBER ограничен precision/scale самого Trino |
| VARCHAR, CHAR | Текст coordinator, включая пустую строку, Unicode и padding CHAR |
| JSON | Текст JSON coordinator; сервер не превращает его во вложенный объект |
| UUID, IPADDRESS | Текст coordinator; нормализация адреса самим Trino сохраняется |
| VARBINARY | Объект `{"base64":"..."}`; пустые bytes — `{"base64":""}` |
| DATE, TIME(P), TIME(P) WITH TIME ZONE | Точная строка протокола, без Python date/time |
| TIMESTAMP(P), TIMESTAMP(P) WITH TIME ZONE | Строка протокола с `T` вместо первого разделителя даты и времени |
| INTERVAL | Точная строка протокола со знаком и переданными дробными цифрами; qualifier сохраняется в типе колонки |
| NULL любого типа | JSON `null`, отдельно от пустого текста, JSON-текста `null` и пустого binary |
| ARRAY, ROW | Позиционные массивы с рекурсивным преобразованием детей; имена полей не объединяются |
| MAP(CHAR/VARCHAR, T) | JSON-объект со строковыми ключами и преобразованными значениями |
| MAP с другими ключами | `{"entries":[[key,value],...]}`; scalar keys типизированы, composite/opaque keys явно tagged raw |
| Sketch/spatial/plugin leaf | Точное существующее raw JSON/text/base64; тип хранится в column.type, encoding описан отдельно |
| VARIANT | `{"trino_type":"variant","encoding":"parquet-variant","value":{"metadata":"...","value":"..."}}` с двумя base64-последовательностями |

Точность JSON-числа BIGINT сохраняется в переданном JSON-тексте. Потребитель,
который разбирает его как JavaScript `Number`, может самостоятельно потерять цифры
после 2^53: для таких значений нужен parser с поддержкой больших целых.

Временные значения не проходят через Python datetime/timedelta. Даты до года 1
и после 9999, ведущий `+` у расширенного положительного года, все 12 дробных цифр
и timezone suffix сохраняются. Например,
`9999-12-31 23:59:59.999999999999` становится
`9999-12-31T23:59:59.999999999999`. ` UTC`, ` Europe/Paris` и ` +01:00` не
пересчитываются в другую зону. VARCHAR с таким же текстом остаётся прежним.

Для интервалов нужен не только raw mode: без `PARAMETRIC_INTERVAL` Trino 484
может округлить дробь до миллисекунд и убрать qualifier из metadata до передачи
клиенту. Каждое подключение использует отдельный `ResultSession` через публичный
`http_session` driver и объявляет этот capability на statement endpoints своего
coordinator. Затем raw driver и типизированный слой сохраняют уже полную строку.
Adapter не переписывает SQL и не повторяет submission;
настройка TLS verification явно передаётся самому HTTP session.

Read-only проверка сохраняет литералы исходного распознанного SQL: генерация
SQL из AST может превратить `DECIMAL '1.23'` в `CAST('1.23' AS DECIMAL)` и потерять
scale до получения результата. При этом прежние AST-запреты записи, batch и
passthrough сохраняются. Неизвестный guard синтаксис остаётся отклонённым: например,
некоторые явные CAST к новым parametric interval types пока не распознаются.
Nullable interval проверяется через `IF(false, INTERVAL '1.123456789012' SECOND, NULL)`.
Это ограничение разбора read-only SQL, отдельно от точности возвращаемого типа;
native full execution остаётся последующей задачей 3.2.

MAP с числовыми/BOOLEAN ключами восстанавливает JSON number/bool, DECIMAL,
NUMBER и temporal keys сохраняет точными строками, VARBINARY — base64 wrapper.
Timestamp(12) ключи, отличающиеся на 1 ps, остаются различными. Вложенные MAP
рекурсивно преобразуют значения и сохраняют порядок entries.

В direct JSON Trino 484 составные ключи кодируются Java `Object.toString()`.
Например, ARRAY из одной строки `a, b` и ARRAY из двух строк `a`, `b` оба дают
поле `[a, b]`. Восстанавливать ARRAY/ROW/MAP из этого текста неоднозначно.
Такие ключи, включая opaque/plugin keys, возвращаются явно:

```json
{"entries":[[{"trino_type":"array(varchar)","encoding":"trino-object-value-to-string","value":"[a, b]"},1]]}
```

Если разные ключи уже столкнулись в одном wire JSON object, response hook
отклоняет результат до разбора driver, сохраняя query ID/тип при наличии.
Вместо успешного объекта с потерянной записью MCP возвращает representation error.
Сам raw tag обозначает доступный непрозрачный текст, а не восстановленную структуру.
До проверки segment decoders в 5.5 используется только direct JSON:
spooled/compressed encodings не объявляются, неожиданные segment envelopes
отклоняются до декодирования. Это предотвращает обход guard через base64 storage data.
[MAP corpus](evidence/map-trino-484.json) содержит actual raw collision proofs.

Для обычных opaque leaves сохранён контракт 0.1.1: base64 sketches, WKT spatial
и JSON plugin values остаются исходными значениями рядом с declared column.type.
[Реестр encodings и live probes](opaque-compatibility.md) отдельно указывает,
что семантический sketch/spatial decoder не выполняется. Unknown connector leaf
сохраняет raw JSON; известные temporal/binary siblings всё равно преобразуются.

VARIANT требует capability `VARIANT_BINARY`, который production ResultSession
теперь объявляет вместе с `PARAMETRIC_INTERVAL`. Wrapper сохраняет точные
Parquet Variant metadata/value bytes; SQL NULL остаётся `null`, variant-null —
непустым wrapper. VARIANT внутри ARRAY/ROW использует тот же codec. JSON fallback
может потерять разницу binary/string и типизированных значений; для declared
VARIANT неожиданный формат даёт явную ошибку. Это raw preservation, а не
семантический Variant decoder. Ограничения coordinator при CAST temporal value
в VARIANT отмечены отдельно: клиент не восстанавливает отброшенную до wire точность.

Результат остаётся ограниченным целыми строками и значениями. Лимит байтов не
обрезает base64, Unicode или сложное значение посередине; проверяйте `truncated`.

Источники: [типы Trino 484](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/language/types.md),
[протокол и capabilities](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/develop/client-protocol.md),
[coordinator interval serialization](https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestJsonEncodingUtils.java).
