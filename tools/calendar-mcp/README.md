# Dive Analyzer Calendar MCP

Zero-dependency Python 3 stdio MCP server for reading and updating Dive Analyzer
calendar events (titles, dates, venues, descriptions, itineraries, and verified
resources) via the scoped calendar API — no SSH or PRs needed for routine event
updates.

## 1. One-time server setup (on `deb-serv`)

Apply the additive token table migration (idempotent):

```bash
docker exec -i dive-analyser-postgres-1 psql -U dive -d dive_analyzer \
  < backend/migrations/add_calendar_api_tokens.sql
```

Mint a scoped token for your account (one per client — e.g. one for your laptop,
one for Hermes on `deb-serv`):

```bash
docker exec dive-analyser-backend-1 python scripts/manage_calendar_tokens.py create \
  --email maxime.cauchy93@gmail.com \
  --name "macbook-mcp" \
  --scope calendar:write \
  --stdout
```

Save the printed `dcal_...` token into a `0600` file on the machine running the
MCP:

```bash
mkdir -p ~/.config/diveanalyzer
umask 077
cat > ~/.config/diveanalyzer/calendar-mcp.token <<'EOF'
dcal_...
EOF
```

Verify connectivity:

```bash
DIVE_CALENDAR_URL="https://<your-dive-host>" \
DIVE_CALENDAR_TOKEN_FILE="$HOME/.config/diveanalyzer/calendar-mcp.token" \
python3 tools/calendar-mcp/server.py --check
```

## 2. Connect from T3 / Claude / Antigravity (laptop)

Register an MCP stdio server pointing at `tools/calendar-mcp/server.py`:

```json
{
  "mcpServers": {
    "dive-calendar": {
      "command": "python3",
      "args": ["/path/to/dive-analyser/tools/calendar-mcp/server.py"],
      "env": {
        "DIVE_CALENDAR_URL": "https://<your-dive-host>",
        "DIVE_CALENDAR_TOKEN_FILE": "/Users/<you>/.config/diveanalyzer/calendar-mcp.token"
      }
    }
  }
}
```

## 3. Connect from Hermes (Signal bot on `deb-serv`)

Mint a separate token (`--name "hermes-signal"`) stored at
`~/.config/diveanalyzer/calendar-hermes.token` (`0600`) and point
`DIVE_CALENDAR_URL` at the local nginx loopback (`http://127.0.0.1:6090`).

## Revoking a token

```bash
docker exec dive-analyser-backend-1 python scripts/manage_calendar_tokens.py list
docker exec dive-analyser-backend-1 python scripts/manage_calendar_tokens.py revoke --id <ID>
```

Tokens are restricted strictly to `/api/v1/calendar/*` (never admin or
non-calendar routes) and inherit your account's live club permissions.
