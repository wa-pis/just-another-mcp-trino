# Opaque, NUMBER и VARIANT в Trino 484

Проверка задачи 2.4 использует настоящий MCP stdio, официальный driver 0.341.0,
CPython 3.13.14 и одноразовый Trino 484 с проверяемым TLS и Basic.
[Зафиксированный отчёт](evidence/opaque-trino-484.json): **20/20 MCP-вызовов**,
156/156 проверок, включая 17 результатов со значениями и 3 ожидаемые ошибки.
Каждый case отдельно проверен прямым raw driver; есть ещё один stock-driver
reference для legacy VARIANT. Это проверка конкретной конфигурации и версии,
не сертификат всех плагинов или будущих Trino.

## Воспроизведение

После запуска [локальной fixture](local-trino.md):

```console
.venv/bin/python scripts/trino_opaque_smoke.py
.venv/bin/python -m pytest -q tests/test_opaque_results.py
```

Скрипт читает только созданный fixture state, без пользовательского `.env`.
По умолчанию он создаёт новый приватный JSON-отчёт внутри runtime;
`--output PATH` выбирает другое, ещё не существующее имя. Для P4HyperLogLog
и KdbTree прямой fixture driver создаёт одну уникальную Memory schema и одну
seed table. MCP выполняет только SELECT; finally удаляет ровно эти объекты.
В финальном прогоне подтверждены создание и удаление обоих объектов.
Лимиты: 10 rows / 8192 bytes, query/request timeout 20/5 s; все value cases
вернули одну строку без усечения. Длительности не используются как benchmark.

## Проверенные сырые представления

Обычные opaque values сохраняют контракт 0.1.1: точное raw JSON-значение,
объявленный тип — в columns и структуре родительского типа. Кодировка указана
ниже и в [opaque_encoding](../src/just_another_mcp_trino/opaque.py).
Сервер не угадывает её по содержимому похожей строки и не добавляет оболочку
к прежним sketch/spatial values. Semantic decoder этих типов не заявлен.

| Trino type | Raw JSON value / кодировка | Live-проверка |
| --- | --- | --- |
| HyperLogLog, P4HyperLogLog | Base64 сериализованных sketch bytes | Непустой raw совпадает с VARBINARY reference; typed NULL сохранён |
| qdigest(bigint), qdigest(real), qdigest(double) | Base64 сериализованных digest bytes | Все три subtype, binary reference и typed NULL |
| tdigest, SetDigest | Base64 сериализованных digest bytes | Binary reference и typed NULL |
| Geometry, SphericalGeography | WKT coordinator, строка | POINT (1 2), typed NULL |
| BingTile | JSON object с x/y/zoom | Точные координаты и zoom, typed NULL |
| KdbTree | JSON object с root/extents/leaf fields | Точный однолистовой объект, typed NULL |
| color | Имя цвета либо #rrggbb, строка | #ff007f и typed NULL; именованный цвет отдельно не проверялся |

P4HyperLogLog не имеет прямого CAST в VARBINARY в этой конфигурации: reference
получен поддерживаемым P4HyperLogLog → HyperLogLog → VARBINARY. Нативный MAP
с P4-ключом отдельно даёт FUNCTION_NOT_FOUND, code 6, и MCP сохраняет ошибку.
Это ограничение сравнимости ключа, а не недоступность P4 value.

Constructor CAST для P4HyperLogLog и KdbTree намеренно остаётся за пределами
консервативного read-only guard. Чтение колонок через MCP проверено после
прямого fixture setup. На том же Trino 484
[full execute](../scripts/trino_mcp_opaque_native_smoke.py) передал оба
выражения нативно: значения и typed NULL совпали с прямым драйвером.
Оба read-only пути и legacy query в режиме full отклонили constructor SQL
до отправки. Политика чтения не означает недоступность типа в Trino.

Geometry WKT не обещает восстановление исходных внутренних geometry bytes,
SRID или дополнительных измерений. BingTile не выдаётся за его backing long;
KdbTree сохраняется без сужения в придуманную схему полей. Дополнительные
модули вне этой fixture не проверялись; все перечисленные семейства здесь доступны.

## NUMBER

NUMBER возвращается точной строкой без дополнительного float-преобразования.
Capability NUMBER сохраняет declared type; значение в Trino 484 остаётся
строкой и с capability, и без неё. Live corpus проверил 50 значащих цифр,
отрицательное значение, 200 цифр, coordinator rounding на 201-й цифре,
trailing-zero normalization, ноль, +Infinity, -Infinity, NaN и SQL NULL.

В реализации **484** максимальная precision равна **200**, лишние цифры
округляются coordinator по HALF_UP. Например, `1.` и 199 единиц сохраняются,
а добавленная 201-я цифра 5 округляет последнюю сохранённую единицу до 2.
Это подтверждённое поведение engine, не потеря точности в MCP.
Нормализованный scale лежит в [-16384, 16383]. Для коэффициента 1 проверены
`1e16384` и `1e-16383`; соседние `1e16385` и `1e-16384` дают
INVALID_LITERAL, code 59, через direct driver и MCP. Граница scale не является
одним универсальным диапазоном exponent для любого коэффициента.
Это implementation limits выбранного Trino, их нужно перепроверять при обновлении.

## VARIANT: точные bytes вместо преобразования в JSON

Production ResultSession явно включает только VARIANT_BINARY вместе с
PARAMETRIC_INTERVAL и stock-driver capabilities; VARIANT не требуется.
Без обоих variant flags coordinator понижает metadata до json и возвращает
JSON-текст: `CAST(X'00FF' AS VARIANT)` и `CAST('AP8=' AS VARIANT)` дают одинаковое
текстовое значение. Такой путь теряет различие binary/string.

VARIANT_BINARY сохраняет две последовательности bytes формата Parquet Variant:
metadata и value, каждая в base64. Новый VARIANT value получает явную оболочку:

```json
{"trino_type":"variant","encoding":"parquet-variant","value":{"metadata":"AQAA","value":"PAIAAAAA/w=="}}
```

Проверяются форма объекта и base64; семантика бинарного формата не декодируется.
Некорректное представление вызывает ResultEncodingError с типом и доступным
query_id, без raw cell в сообщении. SQL NULL остаётся null. Вариантное null
сохраняет отдельную оболочку с metadata AQAA и value AA==.

Live-проверки охватывают object/array с nested JSON null, binary/string,
DATE/TIMESTAMP/BIGINT/DECIMAL, SQL NULL и ARRAY/ROW рядом с VARBINARY и
внешним timestamp(12). Эти bytes сохраняют результат coordinator; SQL CAST
к VARIANT сам может сузить temporal precision до отправки. Оболочка не обещает
восстановить исходные picoseconds после такого CAST.

MAP keys имеют другой wire-контракт: capability не меняет Java toString()
для ключа. VARIANT key может передать только имя primitive type без значения;
такой текст не декодируется этой оболочкой. Политика raw keys и отказ при
colliding JSON names описаны в [контракте результатов](result-codecs.md).
Spooling пока отключён: segment decoding должен получить отдельное доказательство
сохранности до повторного включения.

## Контрактные проверки и источники

33 теста в [test_opaque_results.py](../tests/test_opaque_results.py) проверяют
registry, сохранение прежних leaf codecs, точные Variant bytes/NULL, отказ
неверному формату, реальные driver/MCP pages и origin/redirect boundaries.
Вместе с 20 interval cases прошло 53 теста. Это wire proof, отдельно от live.

- [JSON и VARIANT encoder 484](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/protocol/JsonEncodingUtils.java)
- [VARIANT binary/null coordinator tests](https://github.com/trinodb/trino/blob/484/core/trino-main/src/test/java/io/trino/server/protocol/TestJsonEncodingUtils.java)
- [NUMBER metadata negotiation](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/server/protocol/ProtocolUtil.java)
- [NUMBER precision](https://github.com/trinodb/trino/blob/484/core/trino-spi/src/main/java/io/trino/spi/type/NumberType.java)
- [NUMBER normalization/scale](https://github.com/trinodb/trino/blob/484/core/trino-spi/src/main/java/io/trino/spi/type/TrinoNumber.java)
- [Geometry WKT](https://github.com/trinodb/trino/blob/484/plugin/trino-geospatial/src/main/java/io/trino/plugin/geospatial/AbstractGeometryType.java)
- [BingTile object](https://github.com/trinodb/trino/blob/484/plugin/trino-geospatial/src/main/java/io/trino/plugin/geospatial/BingTile.java)
- [KdbTree object](https://github.com/trinodb/trino/blob/484/lib/trino-geospatial-toolkit/src/main/java/io/trino/geospatial/KdbTree.java)
- [VARIANT temporal CAST](https://github.com/trinodb/trino/blob/484/core/trino-main/src/main/java/io/trino/util/variant/PrimitiveVariantEncoder.java)
