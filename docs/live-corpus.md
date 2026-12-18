# Rerun the Trino 484 compatibility corpus

The [corpus report](evidence/live-corpus-trino-484.json) records the checks for
task 7.1 against the current implementation. It counts assertions, scenarios,
and MCP calls separately. Do not add these up as coordinator requests. The
[compatibility matrix](compatibility-matrix.md) distinguishes live behavior,
contract tests, and limits imposed by the coordinator, connector, or protocol.

The corpus needs a [disposable local fixture](local-trino.md), a prepared
Python environment, the `trinodb/trino:484` image, and a pinned SeaweedFS image
for spooling. Set `DOCKER_SOCKET` to an explicit socket for a running local
Docker daemon. The scripts use unique schemas and verify resource ownership.
They do not use the global Docker context, `.env`, or an external database.
Run profiles sequentially if the daemon has limited memory.

From the checkout root:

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

The remaining profiles also run only on the local daemon. The Hive scenario
uses its own catalog with a file metastore on `tmpfs`, in the same container
as the lost-response scenario. Run `down` for every `up`, even if `verify` fails.
The runtime directory lets the scripts verify ownership and clean up safely.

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

`core-start.json`, `foundation.json`, and other local results may contain
endpoints, instance names, or query IDs. Commit only a summary of verified
counts and statuses. Keep runtime files, certificates, addresses, and test
resource IDs out of Git. These checks do not cover successful JWT, mTLS,
OAuth2, or Kerberos/GSSAPI sign-in on an external Trino deployment. Spooling
results cover `COORDINATOR_PROXY` on private local storage. Direct client
access to external storage, worker redirects, and SSE-C are outside the
scope. The Akko comparison and clean installations across Python versions
are tested separately. The [Codex run with MinIO](evidence/codex-pypi-020-spooling-minio-trino-484.json)
is separate from this corpus and does not change these reproduction commands.
