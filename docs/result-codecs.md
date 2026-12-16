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
| DECIMAL | Точная строка, без преобразования через float и потери масштаба |
| VARCHAR, CHAR | Текст coordinator, включая пустую строку, Unicode и padding CHAR |
| JSON | Текст JSON coordinator; сервер не превращает его во вложенный объект |
| UUID, IPADDRESS | Текст coordinator; нормализация адреса самим Trino сохраняется |
| VARBINARY | Объект `{"base64":"..."}`; пустые bytes — `{"base64":""}` |
| DATE, TIME(P), TIME(P) WITH TIME ZONE | Точная строка протокола, без Python date/time |
| TIMESTAMP(P), TIMESTAMP(P) WITH TIME ZONE | Строка протокола с `T` вместо первого разделителя даты и времени |
| INTERVAL | Точная строка протокола со знаком и переданными дробными цифрами; qualifier сохраняется в типе колонки |
| NULL любого типа | JSON `null`, отдельно от пустого текста, JSON-текста `null` и пустого binary |
| ARRAY, ROW | Позиционные массивы с рекурсивным преобразованием детей; имена полей не объединяются |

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
Adapter не переписывает SQL, не разбирает значения и не повторяет submission;
настройка TLS verification явно передаётся самому HTTP session.

Read-only проверка сохраняет литералы исходного распознанного SQL: генерация
SQL из AST может превратить `DECIMAL '1.23'` в `CAST('1.23' AS DECIMAL)` и потерять
scale до получения результата. При этом прежние AST-запреты записи, batch и
passthrough сохраняются. Неизвестный guard синтаксис остаётся отклонённым: например,
некоторые явные CAST к новым parametric interval types пока не распознаются.
Nullable interval проверяется через `IF(false, INTERVAL '1.123456789012' SECOND, NULL)`.
Это ограничение разбора read-only SQL, отдельно от точности возвращаемого типа;
native full execution остаётся последующей задачей 3.2.

MAP, opaque-типы и дополнительные NUMBER/VARIANT имеют отдельные требования и
статусы в матрице: scalar/ARRAY/ROW evidence не является доказательством всех
возможных ключей или семантического декодирования sketch/spatial значений.
Известные temporal/binary дети рядом с неизвестным leaf всё равно преобразуются.

Результат остаётся ограниченным целыми строками и значениями. Лимит байтов не
обрезает base64, Unicode или сложное значение посередине; проверяйте `truncated`.

Источники: [типы Trino 484](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/language/types.md),
[протокол и capabilities](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/develop/client-protocol.md),
[coordinator interval serialization](https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestJsonEncodingUtils.java).
