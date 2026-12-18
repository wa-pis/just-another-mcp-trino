# Trino in Codex: authentication, writes, and transactions

Install the server and set up a read connection with the
[quickstart](getting-started.md). The authentication profiles below use
`read-only` mode. For writes, set up a separate
[`full` connection](#connect-in-full-mode).

<a name="подключите-jwt-или-mtls"></a>

## Connect with JWT or mTLS

For JWT, use a Trino HTTPS coordinator configured for
[JWT validation](https://trino.io/docs/current/security/jwt.html).
Create `trino-jwt.env` outside the repository and enter a valid token
issued for that coordinator. Paste the token without the `Bearer` prefix.
Set `TRINO_USER` to the username after Trino's user mapping.

```dotenv
TRINO_HOST=trino-jwt.example.com
TRINO_PORT=443
TRINO_HTTP_SCHEME=https
TRINO_USER=analyst
TRINO_AUTH_MODE=jwt
TRINO_JWT_TOKEN=replace_with_access_token
TRINO_ACCESS_MODE=read-only
# TRINO_CA_BUNDLE=/absolute/path/to/trino-server-ca.pem
```

For mTLS, use a Trino HTTPS coordinator configured for
[client certificate authentication](https://trino.io/docs/current/security/certificate.html).
Create `trino-mtls.env` and specify separate PEM files for the client certificate
and its unencrypted key. The coordinator must trust the client certificate's CA
and map the certificate to the specified `TRINO_USER`.

```dotenv
TRINO_HOST=trino-mtls.example.com
TRINO_PORT=443
TRINO_HTTP_SCHEME=https
TRINO_USER=analyst
TRINO_AUTH_MODE=certificate
TRINO_CLIENT_CERT=/absolute/path/to/client-cert.pem
TRINO_CLIENT_KEY=/absolute/path/to/client-key.pem
TRINO_ACCESS_MODE=read-only
# TRINO_CA_BUNDLE=/absolute/path/to/trino-server-ca.pem
```

In either profile, set `TRINO_CA_BUNDLE` if the default CA bundle doesn't
trust the **coordinator's** certificate. The coordinator's trust in the
client certificate is configured separately. Store the JWT and private key
in files accessible only to your user.

Add one or both profiles to the
[Codex configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=cli#configure-with-configtoml)
at `~/.codex/config.toml`. Substitute absolute paths to the installed server
and profile files.

```toml
[mcp_servers.trino-jwt]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-jwt.env"]

[mcp_servers.trino-mtls]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-mtls.env"]
```

Restart Codex and call `query` on the profile you set up:

```json
{"sql":"SELECT current_user, version()"}
```

Check that `current_user` matches the expected Trino user. `get_capabilities`
checks that the MCP server starts without making a Trino connection.
To replace an expired JWT, obtain a new token, update the file, and restart
Codex. The JWT profile reads the token from the process configuration.
See the [Trino 484 test results](evidence/codex-pypi-020-jwt-mtls-trino-484.json).

<a name="подключите-oauth2"></a>

## Connect with OAuth2

Use a Trino HTTPS coordinator configured for the
[OAuth2 authorization code flow](https://trino.io/docs/current/security/oauth2.html).
Create `trino-oauth.env` outside the repository. Set the host, port, and Trino
username after mapping the identity provider's account. Set `TRINO_CA_BUNDLE`
if the coordinator's CA is outside the default set of trusted CAs.

```dotenv
TRINO_HOST=trino.example.com
TRINO_PORT=443
TRINO_USER=analyst
TRINO_HTTP_SCHEME=https
TRINO_AUTH_MODE=oauth2
TRINO_OAUTH2_OPEN_BROWSER=true
TRINO_ACCESS_MODE=read-only
# TRINO_CA_BUNDLE=/absolute/path/to/ca-bundle.pem
```

Add the profile to the
[Codex configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=cli#configure-with-configtoml)
at `~/.codex/config.toml`. Substitute absolute paths to
`just-another-mcp-trino` and the profile file.

```toml
[mcp_servers.trino-oauth]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-oauth.env"]
tool_timeout_sec = 150
```

Restart Codex. The first SQL request that requires authentication opens a
browser on the same machine. This is a Trino login, so this profile doesn't
need `codex mcp login`. If you need more time to sign in, increase
`TRINO_REQUEST_TIMEOUT_SECONDS` and `TRINO_QUERY_TIMEOUT_SECONDS` in the
profile. Set `tool_timeout_sec` in Codex higher than both values.

### Run two queries with one login

1. Call `open_session` on `trino-oauth` with
   `{"catalog":"system","schema":"runtime"}`. Save the `session_id`.
2. Call `execute` with the arguments below. Substitute the session ID,
   sign in in the browser, and wait for the result. `current_user` should
   match the Trino username.

   ```json
   {"sql":"SELECT current_user, version()","session_id":"<session_id>"}
   ```

3. Call `execute` again with the same ID. As long as the token remains
   valid, the second query in the session uses the same login.

   ```json
   {"sql":"SELECT current_user, current_schema","session_id":"<session_id>"}
   ```

4. Call `close_session` with `{"session_id":"<session_id>"}`.
   Expect `{"closed":true}`.

Pass the ID to `execute`. The `query` tool doesn't accept `session_id`.
In the [local run](evidence/codex-pypi-020-auth-trino-484.json), two separate
`query` calls prompted twice, while two reads in one managed session required
one login. If you remove `TRINO_OAUTH2_OPEN_BROWSER=true`, a fresh profile
without a token returns a message saying that login is required.

## Connect with Kerberos or GSSAPI

Use a Trino HTTPS coordinator configured for
[Kerberos](https://trino.io/docs/current/security/kerberos.html), and install
a native Kerberos/GSSAPI library on the machine running Codex. Install
the 0.2.1 extras in a separate environment so your other profiles can keep
using the regular installation:

```sh
auth_venv="$HOME/.local/share/just-another-mcp-trino/codex-negotiate-0.2.1"
mkdir -p "$(dirname "$auth_venv")"
uv venv --python 3.13 "$auth_venv"
uv pip install --python "$auth_venv/bin/python" \
  'just-another-mcp-trino[kerberos,gssapi]==0.2.1'
printf '%s\n' "$auth_venv/bin/just-another-mcp-trino"
```

Set the path to your realm configuration and obtain a ticket in a separate
`FILE` cache the Codex process can access. Substitute your absolute paths
and principal:

```sh
umask 077
export KRB5_CONFIG=/absolute/path/to/krb5.conf
export KRB5CCNAME=FILE:/absolute/path/to/krb5-cache
kinit analyst@EXAMPLE.COM
klist
```

Create `trino-kerberos.env`. Set the coordinator DNS name to match its TLS
certificate and Kerberos service principal (usually
`HTTP/<hostname>@<REALM>`). Set `TRINO_USER` to the mapped Trino username and
`TRINO_KERBEROS_PRINCIPAL` to the principal in the ticket.

```dotenv
TRINO_HOST=trino.example.com
TRINO_PORT=443
TRINO_USER=analyst
TRINO_HTTP_SCHEME=https
TRINO_AUTH_MODE=kerberos
TRINO_KERBEROS_PRINCIPAL=analyst@EXAMPLE.COM
TRINO_ACCESS_MODE=read-only
# TRINO_CA_BUNDLE=/absolute/path/to/ca-bundle.pem
```

For GSSAPI, copy the file to `trino-gssapi.env` and replace
`TRINO_AUTH_MODE=kerberos` with `TRINO_AUTH_MODE=gssapi`. Add one or both
profiles in Codex. Use the executable from the separate environment, and
set the same paths in `env` that you used with `kinit`.

```toml
[mcp_servers.trino-kerberos]
command = "/absolute/path/to/codex-negotiate-0.2.1/bin/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-kerberos.env"]
env = { KRB5_CONFIG = "/absolute/path/to/krb5.conf", KRB5CCNAME = "FILE:/absolute/path/to/krb5-cache" }

[mcp_servers.trino-gssapi]
command = "/absolute/path/to/codex-negotiate-0.2.1/bin/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-gssapi.env"]
env = { KRB5_CONFIG = "/absolute/path/to/krb5.conf", KRB5CCNAME = "FILE:/absolute/path/to/krb5-cache" }
```

Restart Codex and call `query` with
`{"sql":"SELECT current_user, version()"}` on the chosen profile.
`get_capabilities` checks that the server starts, but you need a SQL request
to verify the ticket. If the cache is empty or the ticket expired, run
`kinit` again with the same `KRB5CCNAME`. See the
[other Kerberos settings](configuration.md#authentication-and-tls-trust).

## Compare direct and spooled results

Create two read-only Codex profiles for the same Trino coordinator. Reuse an
existing read-only environment file for that coordinator and override only
`TRINO_RESULT_ENCODING` in each profile:

```toml
[mcp_servers.trino-direct]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-read.env"]
env = { TRINO_RESULT_ENCODING = "direct" }

[mcp_servers.trino-spooled]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-read.env"]
env = { TRINO_RESULT_ENCODING = "json+zstd" }
```

You can also use `json` or `json+lz4` for the spooled profile. To compare the
results, run the same read query with a deterministic `ORDER BY` in both
profiles. Results can match even when Trino falls back to direct delivery.
To prove spooling, use a fixture that produces stored segments and check
the storage operations.

The [local Codex run](evidence/codex-pypi-020-spooling-minio-trino-484.json) used
package 0.2.0 from PyPI, Trino 484, and MinIO. All three spooled encodings
matched the direct result of 72 rows and seven columns, including
`TIMESTAMP(12)`. Every spooled query stored, read, and deleted six segments
through `COORDINATOR_PROXY`. The direct query didn't touch MinIO. This run
didn't test direct client access to MinIO or SSE-C.

## Use a separate connection for writes

`query` and `explain` enforce the read-only policy in `full` mode too.
Use `execute` to make changes. The connector determines which operations
it can support, and Trino checks the user's permissions. Grant only the
permissions the connection needs.

## Start a disposable Hive fixture

These examples need a local Docker daemon and the `trinodb/trino:484` image.
Run the commands from the root of the checkout. For Colima, use the socket
of your local profile as shown in the [fixture guide](local-trino.md).

```sh
uv sync --locked
mkdir -p .local
run_dir="$(mktemp -d "$PWD/.local/trino-hive-codex.XXXXXXXX")"
runtime="$run_dir/hive"
docker_host=unix:///var/run/docker.sock
.venv/bin/python scripts/trino_mcp_ambiguous_write_smoke.py \
  --runtime-dir "$runtime" --docker-host "$docker_host" up
.venv/bin/python scripts/codex_hive_fixture.py --runtime-dir "$runtime" env
```

The last command prints the absolute path to `$runtime/trino-full.env`.
It copies `host`, `port`, `user`, `password`, and `ca_bundle` from the private
`state.json` into `TRINO_HOST`, `TRINO_PORT`, `TRINO_USER`, `TRINO_PASSWORD`,
and `TRINO_CA_BUNDLE`, respectively, and selects HTTPS, Basic, and `full`.
The command creates the file with mode `0600` and prints none of the values.
Pass this path to `--env-file`. `TRINO_*` environment variables override the
file, so clear unrelated overrides before using the test connection.

<a name="подключение-full-в-codex"></a>

## Connect in full mode

Add a separate MCP server to the
[Codex configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=cli#configure-with-configtoml)
at `~/.codex/config.toml`:

```toml
[mcp_servers.trino-full]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino-full.env"]

[mcp_servers.trino-full.env]
TRINO_ACCESS_MODE = "full"
```

If you installed the package with `uv tool install`, run `uv tool dir --bin` to
find the directory containing the executable. Use the `trino-full.env` file
created above or enter the [settings for another test Trino](configuration.md).
You can keep your existing read connection unchanged. Restart Codex and call
`get_capabilities` on `trino-full`: `access_mode` should be `full`.
Use `execute` for writes, DDL, and `CALL`.

## Make your first write on local Trino

In the `memory` catalog, replace `docs_example` with the name of a new test
schema. Run each line in a separate `execute` call without a `session_id`:

```sql
CREATE SCHEMA memory.docs_example
CREATE TABLE memory.docs_example.mcp_demo (value bigint)
INSERT INTO memory.docs_example.mcp_demo VALUES (42)
SELECT value FROM memory.docs_example.mcp_demo
DROP TABLE memory.docs_example.mcp_demo
DROP SCHEMA memory.docs_example
```

In this example, `INSERT` reports `update_count: 1` and `SELECT`
returns `[[42]]`.

<a name="запись-в-транзакции-через-codex"></a>

## Write in a transaction through Codex

To try a session first, start with the
[read transaction on TPCH](migration.md#when-to-use-session_id).

For writes, use `trino-full` on the running Hive fixture. This profile
allows writes in transactions with multiple statements because it sets
`hive.single-statement-writes=false`. Replace `docs_tx_example` with the name of
a new test schema, then run two separate `execute` calls without a `session_id`:

```sql
CREATE SCHEMA hive.docs_tx_example
CREATE TABLE hive.docs_tx_example.events (id bigint)
```

Call `open_session` with `{"catalog": "hive", "schema": "docs_tx_example"}`.
Pass the returned `session_id` to each separate `execute` call:

```sql
START TRANSACTION
INSERT INTO hive.docs_tx_example.events VALUES (1)
COMMIT
```

Close the session with `close_session`. To check rollback, open a new session
with the same arguments and make three `execute` calls with its ID:

```sql
START TRANSACTION
INSERT INTO hive.docs_tx_example.events VALUES (2)
ROLLBACK
```

In each scenario, check whether the row is visible before and after the
final statement. Call `query` without a `session_id`:

```json
{"sql": "SELECT id FROM hive.docs_tx_example.events ORDER BY id"}
```

The read returns `[]` before `COMMIT` and `[[1]]` afterward.
Before and after `ROLLBACK`, the result stays `[[1]]`: row `2` was not
persisted. Close the second session.

### Roll back when closing a session

Open a third session with the same arguments. Use its `session_id` for two
separate `execute` calls:

```sql
START TRANSACTION
INSERT INTO hive.docs_tx_example.events VALUES (3)
```

Leave the transaction open and call `close_session` with the third session's
ID:

```json
{"session_id": "<ID from open_session>"}
```

Once rollback is confirmed, the response is `{"closed": true}`. Repeat
`query` without a `session_id`. It still returns `[[1]]`, without row `3`.
The server no longer accepts the closed session's ID. See
[Closing and cleanup](mcp-sessions.md#closing-and-cleanup) for details.

### Roll back when the MCP connection closes

Add a **second** test MCP server to `~/.codex/config.toml`.
For `command`, use the absolute path to `.venv/bin/python` in your checkout.
For the arguments, use absolute paths to the script, `$runtime`, and the same
PyPI-installed `just-another-mcp-trino` executable used by `trino-full`.

```toml
[mcp_servers.trino-hive-eof]
command = "/absolute/path/to/checkout/.venv/bin/python"
args = [
  "/absolute/path/to/checkout/scripts/codex_hive_fixture.py",
  "--runtime-dir", "/absolute/path/to/hive-runtime",
  "relay", "--server", "/absolute/path/to/just-another-mcp-trino",
]
```

Restart Codex and call `get_capabilities` on `trino-hive-eof`. Expect
`access_mode: full` and a `server_version` matching the installed package. The wrapper forwards MCP
messages to the installed package and reads connection settings only from
the Hive fixture state. Keep `trino-full` available for independent reads.

On `trino-hive-eof`, open a session with the same arguments and run each
statement in a separate `execute` call with its `session_id`:

```sql
START TRANSACTION
INSERT INTO hive.docs_tx_example.events VALUES (4)
```

Wait for `update_count: 1`. Don't send `close_session`, `COMMIT`, or
`ROLLBACK`. While the transaction is open, run the following in a terminal
with the same `$runtime`:

```sh
.venv/bin/python scripts/codex_hive_fixture.py --runtime-dir "$runtime" eof
```

The command closes `stdin` on the running MCP process and waits for it to
exit. Expect the JSON to contain `stdin_eof: true`, `mcp_exit_code: 0`,
and `close_session_calls: 0`. The test can only run once per fixture.
Create a new fixture to repeat it.

On `trino-full`, repeat `query` without a `session_id`. A result of `[[1]]`
confirms that row `4` was not persisted. To check the coordinator, substitute
`trino_source` from the JSON and run this query on `trino-full`:

```sql
SELECT query, state
FROM system.runtime.queries
WHERE source = '<trino_source>' AND query IN ('COMMIT', 'ROLLBACK')
```

Expect one row: `['ROLLBACK', 'FINISHED']`. In the
[Hive run](evidence/codex-pypi-020-hive-eof-trino-484.json), EOF triggered the
rollback. This scenario did not test a normal Codex app exit or termination
by signal.

## Remove test resources

On `trino-full`, remove the objects in separate `execute` calls without a
`session_id`:

```sql
DROP TABLE hive.docs_tx_example.events
DROP SCHEMA hive.docs_tx_example
```

Then stop the fixture. The `down` command removes its private runtime files.
Remove the temporary `trino-full` and `trino-hive-eof` profiles from Codex.

```sh
.venv/bin/python scripts/trino_mcp_ambiguous_write_smoke.py --runtime-dir "$runtime" down
rmdir "$run_dir"
```
