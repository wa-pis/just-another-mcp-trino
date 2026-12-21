# Connect Trino to Codex

[Documentation index](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/README.md)

For a Trino server that you sign in to with a username and password. You need
Codex and Python 3.11 or newer on macOS or Linux.

## 1. Install

```sh
trino_dir="$HOME/.trino-mcp"
python3 -m venv "$trino_dir/venv"
"$trino_dir/venv/bin/python" -m pip install just-another-mcp-trino
```

## 2. Add Trino to Codex

Create `~/.trino-mcp/trino.env` and replace these three values with yours:

```dotenv
TRINO_HOST=trino.example.com
TRINO_USER=your_username
TRINO_PASSWORD=replace_with_password
```

In the same terminal, run:

```sh
chmod 600 "$trino_dir/trino.env"
codex mcp add trino -- "$trino_dir/venv/bin/just-another-mcp-trino" --env-file "$trino_dir/trino.env"
```

## 3. Run your first query

Start a new Codex session and ask:

> Use the trino MCP server to run SELECT 1 AS ok.

You should get `ok = 1`. The server allows only reads by default.

See [connection settings](https://github.com/wa-pis/just-another-mcp-trino/blob/main/docs/configuration.md)
if you use another sign-in method, a custom port, or another MCP client.
