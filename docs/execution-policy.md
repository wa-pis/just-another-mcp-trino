# Режим доступа

`TRINO_ACCESS_MODE` проверяется при запуске. Допустимы только точные значения
`read-only` и `full`; при отсутствии настройки используется `read-only`.
Неизвестное значение останавливает запуск до создания MCP-сервера и подключения
к Trino. Настройка загружается из окружения либо явно указанного `--env-file`;
окружение имеет приоритет. Файл `.env` автоматически не читается.

```dotenv
TRINO_ACCESS_MODE=read-only
```

Режим фиксируется после валидации. Это локальная политика MCP, которая не передаётся
драйверу как параметр подключения или session property Trino. SQL, комментарии,
значения ячеек и аргументы инструментов не выбирают режим выполнения.

## Текущее состояние feature branch

Checkpoint 3.1 добавил проверку настройки, 3.2–3.3 — внутренний
[StatementExecutor](native-execution.md) с native SQL и параметрами драйвера.
Публичный MCP `execute`, описание режима в `get_capabilities` и managed sessions
ещё не реализованы: они относятся к задачам 3.5 и 4.x. Поэтому даже `TRINO_ACCESS_MODE=full` пока предоставляет
только прежние шесть инструментов чтения. Настройка не является заявлением
о готовности полного режима.

`query` и `explain` сохраняют свой guard в обоих режимах. Распознанный SELECT,
CTE, set operation или VALUES проходит прежнюю проверку, а мутации, DDL, CALL,
stateful команды, batch, неизвестная грамматика, EXPLAIN ANALYZE и известные
connector passthrough functions отклоняются до подключения. Discovery строит
SQL из quoted identifiers и bound parameters; имена и комментарии не становятся
инструкциями. Контракты результатов, лимиты и read-only annotations не меняются.
Права Trino и ограничения connector остаются отдельным уровнем проверки.

Внутренние методы `TrinoClient` остаются адаптером официального драйвера;
граница проверки пользовательского SQL — существующие MCP tool handlers и
новый mode-aware StatementExecutor для будущего execute route. Прямые локальные
statement probes не доказывают наличия публичного full-mode инструмента.

## Проверка

[Тесты конфигурации](../tests/test_config.py) проверяют default, оба режима,
ошибочные значения без coercion, неизменяемость поля и независимость driver kwargs,
а также явный dotenv и приоритет окружения.
[Тесты CLI](../tests/test_cli.py) проверяют передачу режима на запуск и отказ
до сервера/подключения без вывода секретного неверного значения или stdout.
[Тесты политики](../tests/test_access_policy.py) подтверждают pre-wire отказ в обоих
режимах и чтение через настоящий MCP/официальный драйвер с fake coordinator.
Для нового внутреннего сервиса [N-contract/N-live](native-execution.md)
проверяют сохранение full SQL, single-statement parser coordinator, binding и
stateful prefixes. Публичный live MCP full-mode API этим этапом не заявлен.

Полная область будущей политики описана в
[execution-policy spec](../openspec/changes/enable-full-trino-compatibility/specs/execution-policy/spec.md),
фактические статусы — в [матрице](compatibility-matrix.md).
