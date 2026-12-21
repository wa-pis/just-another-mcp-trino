# Connect Trino to Codex

[All documentation](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/README.md)

Sign in to Trino with a username and password. You need Codex and Python
3.11 or newer on macOS or Linux.

## 1. Install

```sh
python3 -m venv ~/.trino-mcp/venv
~/.trino-mcp/venv/bin/python -m pip install just-another-mcp-trino
```

## 2. Add Trino to Codex

Create `~/.trino-mcp/trino.env` with your connection settings:

```dotenv
TRINO_HOST=trino.example.com
TRINO_PORT=443
TRINO_USER=your_username
TRINO_PASSWORD=replace_with_password
```

Use only the hostname in `TRINO_HOST`. This example uses HTTPS on port 443.
Change `TRINO_PORT` if your Trino listens on a different HTTPS port.

```sh
chmod 600 ~/.trino-mcp/trino.env
codex mcp add trino -- ~/.trino-mcp/venv/bin/just-another-mcp-trino \
  --env-file ~/.trino-mcp/trino.env
```

## 3. Run your first query

Start a new Codex session and ask:

> Use the trino MCP server to run SELECT 1 AS ok.

You should get `ok = 1`. The server allows only reads by default.

See [connection settings](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/configuration.md)
for local HTTP, other sign-in methods, private CAs, and other clients.
