# Container Control Panel

The control panel is a browser-based supervisor for running Schwab MCP in a
container. It starts and stops the managed MCP process, displays MCP logs,
handles Schwab OAuth reauthentication, and can stop the server at the
configured end of the trading day.

## Prerequisites

- Docker Desktop or Podman
- A Schwab developer application key and secret
- This callback URL registered exactly in the Schwab developer portal:

```text
https://127.0.0.1:8443/callback
```

The callback listener uses a locally generated self-signed certificate. The
browser certificate warning is expected; verify the displayed address is
`127.0.0.1` before continuing.

## Quick start

Set the Schwab application credentials:

```bash
export SCHWAB_CLIENT_ID="..."
export SCHWAB_CLIENT_SECRET="..."
```

On macOS, build and run:

```bash
./scripts/run-container.sh --build
```

On Windows PowerShell, build and run:

```powershell
$env:SCHWAB_CLIENT_ID = "..."
$env:SCHWAB_CLIENT_SECRET = "..."
.\scripts\run-container.ps1 -Build
```

Then open:

```text
http://localhost:8080
```

After the first build, omit `--build` or `-Build`.

Set `SCHWAB_MCP_IMAGE` to run a published image instead of building
`schwab-mcp:local`.

## Startup page workflow

1. Open `http://localhost:8080`.
2. Enter and save the Schwab client credentials if they were not supplied as
   environment variables.
3. Confirm the OAuth callback URL and MCP port.
4. Click **Start MCP server**.
5. If authentication is required, the page opens a Schwab authorization tab.
6. Accept the local callback certificate warning.
7. After successful authorization, the token is saved and MCP starts
   automatically.
8. The MCP logs appear in the **MCP logs** panel.
9. Use **Stop MCP server** to stop the managed process manually.

## Ports

| Port | Purpose |
|---|---|
| `8080` | Startup page and control API |
| `8000` | Managed streamable-HTTP MCP endpoint (`/mcp`) |
| `8443` | Schwab HTTPS OAuth callback |

## Configuration

The startup page can change the MCP host/port, OAuth callback URL, auto-stop
setting, close time, timezone, and saved Schwab credentials.

Environment variables:

| Variable | Description | Default |
|---|---|---|
| `SCHWAB_MCP_IMAGE` | Container image used by launcher scripts | `schwab-mcp:local` |
| `SCHWAB_MCP_CONTAINER_NAME` | Container name | `schwab-mcp-control-panel` |
| `SCHWAB_MCP_UI_PORT` | Host port published for the UI | `8080` |
| `SCHWAB_MCP_SERVER_PORT` | Host port published for MCP | `8000` |
| `SCHWAB_MCP_CALLBACK_PORT` | Host port published for OAuth callback | `8443` |
| `SCHWAB_MCP_UI_HOST` | Control-panel bind host | `127.0.0.1` |
| `SCHWAB_MCP_SERVER_HOST` | Managed MCP bind host | `127.0.0.1` |
| `SCHWAB_CALLBACK_URL` | OAuth callback URL | `https://127.0.0.1:8443/callback` |
| `SCHWAB_MCP_AUTO_STOP` | Enable weekday close-time auto-stop | `true` |
| `SCHWAB_MCP_AUTO_STOP_TIME` | Auto-stop time | `16:00` |
| `SCHWAB_MCP_AUTO_STOP_TIMEZONE` | IANA timezone | `America/New_York` |
| `SCHWAB_MCP_DATA_DIR` | Persistent host data directory | Platform default |

The container command overrides the UI and MCP bind hosts to `0.0.0.0` because
both services must be reachable through published container ports.

## Manual container command

```bash
docker run --rm -it \
  -p 8080:8080 \
  -p 8000:8000 \
  -p 8443:8443 \
  -e SCHWAB_CLIENT_ID="..." \
  -e SCHWAB_CLIENT_SECRET="..." \
  -e SCHWAB_CALLBACK_URL="https://127.0.0.1:8443/callback" \
  -v "$HOME/.local/share/schwab-mcp:/root/.local/share/schwab-mcp" \
  ghcr.io/dhirup/schwab-mcp:latest
```

## OAuth troubleshooting

If clicking **Start MCP server** shows that token age exceeds the allowed
maximum:

1. Confirm Client ID and Client Secret are saved.
2. Allow popups for `http://localhost:8080`.
3. Confirm `https://127.0.0.1:8443/callback` is configured in the Schwab
   developer application.
4. Ensure port `8443` is not used by another process.
5. Complete the Schwab authorization in the newly opened tab.
6. Check the startup-page log panel for callback exchange errors.

Tokens and generated callback certificates are stored in the mounted data
directory. Preserve that directory across container restarts.
