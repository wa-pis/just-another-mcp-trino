# Повторный прогон совместимости с Trino 484

[Итоговый отчёт](evidence/live-corpus-trino-484.json) связывает проверки задачи
7.1 с текущей реализацией. В отчёте отдельно считаются проверки, сценарии и
вызовы MCP; их нельзя складывать в число запросов к координатору. Матрица
[совместимости](compatibility-matrix.md) различает поведение на живом стенде,
контрактные тесты и ограничения координатора, коннектора и протокола.

Для прогона нужен [одноразовый локальный стенд](local-trino.md), подготовленное
окружение Python, образ `trinodb/trino:484` и закреплённый образ SeaweedFS для
спулинга. `DOCKER_SOCKET` ниже — явный адрес сокета уже работающего локального
daemon. Скрипты используют уникальные схемы и проверяют принадлежность ресурсов.
Глобальный Docker context, `.env` и внешняя БД не используются. Выполняйте
профили последовательно, если память локального daemon ограничена.

В корне checkout:

```sh
export DOCKER_SOCKET=unix:///var/run/docker.sock
export NO_PROXY=127.0.0.1,localhost
mkdir -p .local
umask 077
run_dir=$(mktemp -d .local/trino-live-corpus.XXXXXXXX)
evidence="$run_dir/evidence"
mkdir "$evidence"
py=.venv/bin/python

"$py" scripts/local_trino.py --docker-host "$DOCKER_SOCKET" \
  --runtime-dir "$run_dir/core" up > "$evidence/core-start.json"
"$py" scripts/local_trino.py --runtime-dir "$run_dir/core" smoke > "$evidence/foundation.json"
for probe in trino_scalar trino_recursive trino_map trino_opaque \
  trino_mcp_opaque_native trino_statement trino_native trino_mcp_execute \
  trino_mcp_configuration trino_mcp_session_state trino_mcp_prepared \
  trino_mcp_transactions trino_mcp_session_cleanup; do
  "$py" "scripts/${probe}_smoke.py" --runtime-dir "$run_dir/core" \
    --output "$evidence/$probe.json" || break
done
"$py" scripts/local_trino.py --runtime-dir "$run_dir/core" down > "$evidence/core-stop.json"
```

Остальные профили тоже запускаются только на локальном daemon. Сценарий Hive
использует собственный каталог с файловым metastore на `tmpfs` и тот же
принадлежащий прогону контейнер, что и проверка потери ответа. Для каждой
команды `up` выполните `down` даже в случае ошибки `verify`; сохранившийся
runtime нужен для проверки принадлежности ресурсов и безопасной очистки.

```sh
"$py" scripts/trino_mcp_auth_profiles_smoke.py --docker-host "$DOCKER_SOCKET" \
  --runtime-dir "$run_dir/auth" --output "$evidence/auth.json"

for probe in spooling deadline cancellation ambiguous_write; do
  smoke="scripts/trino_mcp_${probe}_smoke.py"
  "$py" "$smoke" --runtime-dir "$run_dir/$probe" --docker-host "$DOCKER_SOCKET" up
  "$py" "$smoke" --runtime-dir "$run_dir/$probe" --output "$evidence/$probe.json" verify
  if [ "$probe" = ambiguous_write ]; then
    "$py" scripts/trino_mcp_hive_rollback_smoke.py --runtime-dir "$run_dir/$probe" \
      --output "$evidence/hive-rollback.json"
  fi
  "$py" "$smoke" --runtime-dir "$run_dir/$probe" down
done
```

`core-start.json`, `foundation.json` и локальные результаты могут содержать
endpoint, имена экземпляров или query ID. В Git публикуется сводка из проверенных
счётчиков и статусов, без runtime, сертификатов, адресов и идентификаторов
тестовых ресурсов. Успешные JWT, mTLS, OAuth2 и Kerberos/GSSAPI логины на внешнем
Trino не проверялись. Результаты спулинга относятся к `COORDINATOR_PROXY` на
частном локальном хранилище; они не подтверждают внешнее хранилище, worker
redirect или SSE-C. Сравнение с Akko и чистые установки на других версиях
Python проверяются отдельно.
