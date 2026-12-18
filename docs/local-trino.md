# Disposable Trino for integration tests

`scripts/local_trino.py` starts a separate Trino 484 instance with TPCH and
writable Memory. It generates its own Basic credentials, self-signed CA,
container name, and `mcp_compat_<random>` namespace. SQL is available only
over HTTPS on a randomly assigned loopback port. TLS verification is on.
SQL requests with no password or the wrong password receive HTTP 401.
The script doesn't read `.env` or external database settings.

You need Docker with a local Unix socket, the project's Python environment
(`uv sync`), `openssl`, and `htpasswd` with bcrypt support (`apache2-utils` on
Debian or Ubuntu). You don't need Compose. The script doesn't switch Docker
contexts. Before the first run, pull the pinned image into the target daemon:

```sh
docker --host unix:///var/run/docker.sock pull trinodb/trino:484
uv run python scripts/local_trino.py --docker-host unix:///var/run/docker.sock up
uv run python scripts/local_trino.py check
uv run python scripts/local_trino.py smoke
uv run python scripts/local_trino.py down
```

With Colima, use the socket of your separate profile, for example
`unix://$HOME/.colima/mcp-trino-compare/docker.sock`, instead of
`/var/run/docker.sock`. Use a profile that is already running. The script
uses its own empty Docker client config. It doesn't change your global
settings or need a credential helper to start an already downloaded public
image. Docker starts the image with `--pull=never`, and the coordinator
must report version `484`.

The default runtime directory is `.local/compatibility-trino/` relative to
the checkout. `.gitignore` already excludes it. For a second instance, pass
`--runtime-dir` before the command. `up --port 18444` sets a fixed local
port, while `0` selects a free port. The runtime has mode 0700 and the state
file containing the password has mode 0600. Keep the runtime, certificate
private key, and `state.json` private. The `smoke-*.json` report and stdout
contain only synthetic results, query IDs, and error codes. If startup fails,
the script keeps the state file so you can fix the cause or run `down`.

`smoke` checks CREATE, INSERT, SELECT, and DROP. It also checks UPDATE,
DELETE, and MERGE separately, `CALL system.runtime.kill_query` against its
own active TPCH query, reads in a transaction with commit and rollback,
and how Memory behaves when a transaction attempts to write. An unsupported
connector operation is recorded as `not-available` with its original code.
An unexpected error exits nonzero. This run checks the driver and fixture;
it doesn't establish support for new MCP tools.

Each smoke run creates a fresh schema, removes its tables and schema, and
checks that the schema is gone. It rolls back any open transaction without
an implicit commit. `down` checks the container label and loopback port
binding, then removes only its own container and runtime. A subsequent
`up` generates new credentials and a new namespace. The container memory
limit is 1536 MiB and the JVM heap is 768 MiB. Memory data does not survive
container removal. The script leaves other containers, volumes, and Docker
contexts untouched.
