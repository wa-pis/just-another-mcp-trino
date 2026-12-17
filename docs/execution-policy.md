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

`execute` и `get_capabilities` доступны через MCP в обоих режимах. При явном
`TRINO_ACCESS_MODE=full` execute принимает исходный SQL для чтения, DML, DDL,
CALL и административных команд в пределах прав Trino. `get_capabilities`
показывает активный режим и лимиты без подключения. `execute` без ID использует
одноразовое подключение. [Управляемая сессия](mcp-sessions.md) позволяет задать
начальный контекст, сохраняя исходный режим доступа. В full при действительном
ID доступны USE, SET/RESET SESSION, TIME ZONE, PATH, ROLE, SESSION AUTHORIZATION
и именованные подготовленные запросы, а также `START TRANSACTION`, `COMMIT`
и `ROLLBACK`. В read-only и без ID эти команды отклоняются до SQL.
Сервер проверяет тело `PREPARE ... FROM`: команды изменения
`query_max_run_time` и транзакционные команды нельзя сохранить под именем.
Для управления транзакцией передавайте исходный SQL без отдельного массива
`parameters`. См. [публичный контракт](mcp-execution.md).

`query` и `explain` сохраняют свой guard в обоих режимах. Распознанный SELECT,
CTE, set operation или VALUES проходит прежнюю проверку, а мутации, DDL, CALL,
stateful команды, batch, неизвестная грамматика, EXPLAIN ANALYZE и известные
connector passthrough functions отклоняются до подключения. Discovery строит
SQL из quoted identifiers и bound parameters; имена и комментарии не становятся
инструкциями. Контракты результатов, лимиты и read-only annotations не меняются.
Права Trino и ограничения connector остаются отдельным уровнем проверки.

Внутренние методы `TrinoClient` остаются адаптером официального драйвера;
граница проверки пользовательского SQL — существующие MCP tool handlers и
mode-aware [StatementExecutor](native-execution.md) для MCP execute. Настройка
режима проверяется при каждом вызове execute через этот слой.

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
stateful prefixes. Публичный путь отдельно проверен на [Trino 484](mcp-execution.md)
и в [stdio/wire тестах](../tests/test_mcp_execute.py).

Полная область будущей политики описана в
[execution-policy spec](../openspec/changes/enable-full-trino-compatibility/specs/execution-policy/spec.md),
фактические статусы — в [матрице](compatibility-matrix.md).
