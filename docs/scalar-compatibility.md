# Воспроизводимая проверка скалярных результатов

Проверка task 2.1 проходит через настоящий MCP stdio subprocess пакета,
официальный `trino==0.341.0` и disposable Trino 484 с HTTPS, проверкой локального
CA и Basic. Программа использует только state, созданный
[локальной fixture](local-trino.md); пользовательский `.env` не читается.
Все SQL — SELECT выражений, без изменения таблиц или внешних credentials.

## Воспроизведение

После `scripts/local_trino.py up` из корня checkout:

```console
.venv/bin/python scripts/trino_scalar_smoke.py --runtime-dir .local/compatibility-trino
.venv/bin/pytest -q tests/test_scalar_contract.py
```

Необязательный `--output PATH` выбирает имя приватного JSON-отчёта. Существующий
файл не перезаписывается; по умолчанию используется новое имя внутри runtime.
Отчёт содержит SQL, независимые ожидаемые значения, фактические columns/rows,
результат каждой проверки и версии. Credentials, endpoint и fixture state
не публикуются. Код выхода ненулевой при любой неожиданной ошибке, потере
точности, несовпадении типа или усечении; capability skips не используются.

## Зафиксированное доказательство

[scalar-trino-484.json](evidence/scalar-trino-484.json): CPython 3.13.14,
driver 0.341.0, MCP SDK 2.3.0, source package 0.1.1 во время реализации task 2.1.
Это проверка рабочего source checkout, а не утверждение о выпущенном wheel.
Image ID записан в JSON. Матрица [совместимости](compatibility-matrix.md)
разделяет это доказательство с остальными этапами реализации.

Прошли **30/30 MCP-вызовов**: 15 групп, суммарно 150 скалярных колонок, повторены
в двух профилях, всего 300 значений. Каждая группа возвращает одну строку.
Columns сравниваются точно, values сравниваются как строгий JSON с различением
boolean/integer/string, signed zero, пробелов CHAR и точного BIGINT текста.

| Профиль | Row cap | Byte cap | Query / request timeout |
| --- | --- | --- | --- |
| standard | 100 | 100000 | 30 s / 10 s |
| bounded | 1 | 8192 | 20 s / 5 s |

| Группа | Проверенные значения |
| --- | --- |
| Числа | BOOLEAN true/false; min/max TINYINT/SMALLINT/INTEGER/BIGINT; BIGINT 2^53+1; REAL/DOUBLE finite, +0/-0, NaN, ±Infinity. |
| DECIMAL | Precision 1/18/19/38; scale 0/4/8/38, отрицательные значения, ноль и 38 значащих цифр. |
| Текст и binary | VARCHAR/CHAR, Unicode/emoji, пустая строка и binary, base64 wrapper, padded CHAR; похожий на дату или base64 текст. |
| JSON и identifiers | JSON object/string/null как текст; UUID; IPv4/IPv6. SQL NULL проверен отдельно. |
| Temporal | Отрицательная дата, год 0 и 10000; timestamp у верхней границы Python; TIME/TIMESTAMP с 12 цифрами, UTC/offset/region. |
| Precision sweep | TIME, TIME WITH TIME ZONE, TIMESTAMP, TIMESTAMP WITH TIME ZONE: каждый P=0..12, включая округление CAST по независимому Decimal reference. |
| Интервалы | Все 13 year-month/day-time qualifiers; leading precision; знак и 12 дробных цифр, включая -1 ps. |
| Typed NULL | 21 колонка scalar семейств, включая temporal/interval/binary/JSON. |

Stock raw-driver reference отдельно подтверждает legacy interval округление
до миллисекунд и bare metadata без `PARAMETRIC_INTERVAL`. MCP-путь сохраняет
полную дробь и qualifier metadata. Формат typed interval wire включает поля
всего семейства: SECOND — `0 00:00:01.123456789012`, MONTH — `1-3`.
`CAST(interval AS VARCHAR)` форматирует иначе; эти представления не смешиваются.
Negotiation описан в [REST-документации тега Trino 484](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/develop/client-protocol.md),
а precision — в [документации типов 484](https://github.com/trinodb/trino/blob/484/docs/src/main/sphinx/language/types.md).

Wire contract: **2/2 tests passed**, 38 колонок с реальными JSON wire значениями
и тот же набор typed NULL. Fake coordinator отправляет две страницы; настоящий
driver и MCP subprocess сохраняют public types/values, завершают чтение по
nextUri и рекламируют `PARAMETRIC_INTERVAL`. Это contract proof, отдельно от live.

Контракт представления описан в [result-codecs.md](result-codecs.md).
Не проверены этим corpus ARRAY/MAP/ROW, opaque/plugin types, NUMBER/VARIANT,
spooled storage, изменения данных, управляемые сессии, внешние auth providers
и другие версии Python/Trino. Длительности отдельных вызовов не используются
для сравнительного заявления о производительности.
