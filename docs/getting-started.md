# Install the server and run your first Trino query

[Documentation index](README.md)

This guide covers version 0.2.1. Connect the local MCP server to Trino over
HTTPS with a username and password, verify read access, and enable writes
in a separate profile if needed. You need
[uv](https://docs.astral.sh/uv/getting-started/installation/) and
CPython 3.11–3.14. The commands work on macOS and Linux.

## Install the server

### From PyPI

Install the [PyPI package](https://pypi.org/project/just-another-mcp-trino/0.2.1/)
in an isolated environment with [uv tool](https://docs.astral.sh/uv/guides/tools/):

```sh
uv tool install --python 3.13 'just-another-mcp-trino==0.2.1'
server="$(uv tool dir --bin)/just-another-mcp-trino"
"$server" --version
```

`server` holds the absolute path to the executable you will give to your
MCP client. If you already have an active virtual environment, you can install
the package into it with
`python -m pip install 'just-another-mcp-trino==0.2.1'`.

When upgrading, check the executable path in your MCP client's profile.
Install into that same environment and restart the client so it starts a
new server process. If the profile already points to the upgraded
executable, keep its existing arguments and environment settings.

### From a GitHub release

Download the wheel from the
[v0.2.1 release](https://github.com/wa-pis/just-another-mcp-trino/releases/tag/v0.2.1).
Run the following commands in the directory containing the download:

```sh
trino_venv="$HOME/.local/share/just-another-mcp-trino/venv"
uv venv --python 3.13 "$trino_venv"
uv pip install --python "$trino_venv/bin/python" ./just_another_mcp_trino-0.2.1-py3-none-any.whl
"$trino_venv/bin/just-another-mcp-trino" --version
```

You can download the source distribution (`just_another_mcp_trino-0.2.1.tar.gz`)
from the same release and pass it in place of the wheel. Use the absolute path
to the executable in the new environment when configuring your MCP client.
You do not need to clone the repository.

### From source on GitHub

Clone the public
[GitHub repository](https://github.com/wa-pis/just-another-mcp-trino) over HTTPS:

```sh
git clone --branch v0.2.1 https://github.com/wa-pis/just-another-mcp-trino.git
cd just-another-mcp-trino
uv sync --locked --no-default-groups
.venv/bin/just-another-mcp-trino --version
```

The `v0.2.1` tag pins the source version, and `uv.lock` pins the dependencies.
The last command prints the MCP server version without contacting Trino. Use
the absolute path to `.venv/bin/just-another-mcp-trino` in your MCP client.

## Save your Trino settings

Create a settings file outside the repository. This command leaves an existing
file untouched:

```sh
trino_config="$HOME/.config/just-another-mcp-trino"
(
  umask 077
  mkdir -p "$trino_config"
  if [ ! -e "$trino_config/trino.env" ]; then
    cat > "$trino_config/trino.env" <<'ENV'
TRINO_HOST=trino.example.com
TRINO_USER=your_username
TRINO_PASSWORD=replace_with_password
TRINO_ACCESS_MODE=read-only
ENV
  fi
)
```

Open `~/.config/just-another-mcp-trino/trino.env` and replace the host,
username, and password. Keep this file out of Git.

Set `TRINO_HOST` to the hostname without `https://`, a port, or a path.
HTTPS on port 443 is the default. Use `TRINO_PORT` for a different port and
set `TRINO_CA_BUNDLE` to the absolute path to a PEM bundle if a private CA
signed the coordinator certificate. If the Basic login differs from the SQL
username, set `TRINO_AUTH_USER` separately. Process environment variables
override this file. See the [configuration reference](configuration.md) for
other settings and authentication methods.

## Connect your MCP client

In both examples, replace `command` with the absolute path to your installed
executable and the second argument with the absolute path to `trino.env`.
The server loads the file only when you pass `--env-file`. Each argument is
passed separately, so paths with spaces require no additional escaping.

For [Codex](https://developers.openai.com/codex/mcp/), add this to
`~/.codex/config.toml`:

```toml
[mcp_servers.trino]
command = "/absolute/path/to/just-another-mcp-trino"
args = ["--env-file", "/absolute/path/to/trino.env"]
```

For [Claude Desktop](https://py.sdk.modelcontextprotocol.io/get-started/real-host/#claude-desktop),
add the `trino` entry under `mcpServers` in `claude_desktop_config.json`,
then restart the client:

```json
{
  "mcpServers": {
    "trino": {
      "command": "/absolute/path/to/just-another-mcp-trino",
      "args": ["--env-file", "/absolute/path/to/trino.env"]
    }
  }
}
```

The server communicates with the client over stdio. When started manually
without `--version`, it waits for messages on stdin. The MCP client does
not connect to a separate HTTP endpoint.

## Verify the access mode and connection

1. In a fresh MCP session, call `get_capabilities` with `{}`. Expect
   `structuredContent.server_version` to be `0.2.1` and `access_mode` to
   be `read-only`. Restart the client after upgrading if an earlier server
   process is still running. Neither this call nor `tools/list` needs a
   connection to Trino. Run `SELECT version()` to identify your coordinator;
   `tested_trino_version` reports the version used for testing.
2. Call `execute` with the following arguments. A successful response
   confirms that the MCP server can reach Trino and authenticate.
   `current_catalog` and `current_schema` may be `null` if you did not set
   an initial context.

```json
{"sql":"SELECT current_user, current_catalog, current_schema","max_rows":1}
```

Use `list_catalogs`, `list_schemas`, and `list_tables` to find available
objects. Trino checks read permissions for each table independently. See the
[Codex read-only smoke test](compatibility-matrix.md#existing-evidence) for
the installed 0.2.1 package on local Trino 484.

## Tools and results

See the [MCP tool reference](mcp-tools.md) for all ten tools, their input
arguments, and when they require `full` mode or a managed session.

`structuredContent.columns` contains Trino column names and types. Each
entry in `rows` contains the corresponding positional values. For example,
this `query` call checks `timestamp(12)` precision:

```json
{"sql": "SELECT TIMESTAMP '2024-01-02 03:04:05.123456789012' AS precise"}
```

The response contains `rows = [["2024-01-02T03:04:05.123456789012"]]`.
If `truncated` is `true`, the result contains only some of the rows. See
[types and JSON representations](result-codecs.md) and
[`execute` fields and errors](mcp-execution.md).

## Enable writes

Set `TRINO_ACCESS_MODE=full` in a test profile, restart the MCP client, and
check `access_mode` with `get_capabilities`. Use `execute` for writes, DDL,
`CALL`, and transaction commands. `query` and `explain` still apply the
read policy. Trino enforces the user's permissions, and the connector
determines which operations are available. For transactions, pass the same
`session_id` from `START TRANSACTION` through `COMMIT` or `ROLLBACK`.

Try your first write on a [disposable local Trino instance](local-trino.md).
See the [Codex guide](codex.md) to set up a separate profile and run your
first write, and the [managed session reference](mcp-sessions.md).

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| The server does not appear in the client | Check the absolute paths in `command` and `args`. Run the same executable with `--version`. Look for startup and configuration errors in the client log. |
| The tools appear, but the first SQL call returns `TRINO_CONNECTION_ERROR` | Check the host, port, access to the Trino network, and VPN. `get_capabilities` does not connect to Trino. |
| `TRINO_TLS_ERROR` | Check that the certificate matches `TRINO_HOST` and set `TRINO_CA_BUNDLE` if you need a private CA. |
| `TRINO_AUTHENTICATION_ERROR` or HTTP 401 | Check the Basic username, password, and any environment overrides. If you set `TRINO_AUTH_USER`, the password must match that account. |
| Authentication succeeds, but Trino rejects the query | Check the user's permissions on the catalog, schema, table, or procedure. Look at the native error name and `query_id` in the `execute` response. |
| `outcome: "outcome_unknown"` after a write or COMMIT | Check Trino using the `query_id`, if available, and verify independently with a read. Repeating the request before you know the outcome could duplicate the change. |

See [`execute` results and errors](mcp-execution.md),
[upgrading from 0.1.1](migration.md), and
[tested versions and limitations](compatibility-matrix.md).
