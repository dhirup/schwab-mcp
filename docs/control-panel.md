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

On macOS, run the published image:

```bash
./scripts/run-container.sh
```

On Windows PowerShell, run the published image:

```powershell
$env:SCHWAB_CLIENT_ID = "..."
$env:SCHWAB_CLIENT_SECRET = "..."
.\scripts\run-container.ps1
```

Then open:

```text
http://localhost:8888
```

The launch scripts always use `ghcr.io/dhirup/schwab-mcp:latest` by default.
Developers can set `SCHWAB_MCP_IMAGE` to test a different already-built image.
The scripts pull the selected pre-built image before every run and never build
images from source.

## Docker Compose

Docker Compose keeps the control panel in the normal service and makes the
ChatGPT tunnel an optional sidecar:

```bash
cp .env.example .env
docker compose pull
docker compose up -d
```

Open `http://localhost:8888`. The startup page continues to control the managed
MCP process, OAuth flow, and logs.

To add an OpenAI Secure MCP Tunnel for ChatGPT:

1. Create a tunnel in [OpenAI Platform tunnel settings](https://platform.openai.com/settings/organization/tunnels).
2. Create a runtime API key with Tunnels **Read** and **Use** permissions.
3. Set `OPENAI_TUNNEL_API_KEY` and `OPENAI_TUNNEL_ID` in `.env`.
4. Start Compose with the optional `chatgpt` profile:

```bash
docker compose --profile chatgpt up -d
```

The tunnel sidecar forwards OpenAI tunnel requests to the private Compose
endpoint `http://schwab-mcp:8000/mcp`. No public hostname or inbound tunnel
port is required. In ChatGPT Plugins, choose **Tunnel** and select or enter the
same `OPENAI_TUNNEL_ID`.

The sidecar waits for the control panel to start the MCP child on port `8000`
before launching `tunnel-client`. This avoids an initial connection-refused
race during Compose startup. After changing or stopping MCP, keep the sidecar
running; if OpenAI connectivity needs to be reset, restart only that service:

```bash
docker compose --profile chatgpt restart chatgpt-tunnel
```

The tunnel client exposes its local admin UI and health endpoints at:

```text
http://localhost:8081/ui
http://localhost:8081/readyz
```

The tunnel is not part of the default `docker compose up` command. Start or
stop it independently:

```bash
docker compose --profile chatgpt up -d chatgpt-tunnel
docker compose --profile chatgpt stop chatgpt-tunnel
```

View tunnel output:

```bash
docker compose logs -f chatgpt-tunnel
```

The startup page remains responsible for starting and stopping MCP. It does not
start or stop Docker containers, because doing so would require exposing the
host Docker socket to the application container.

The OpenAI sidecar requires outbound HTTPS to `api.openai.com:443` and
private Compose-network access to `schwab-mcp:8000`; it does not publish the
MCP server through a public URL.

Secure MCP Tunnel keeps the MCP server private and creates outbound-only HTTPS
connections to OpenAI. Keep trading approvals enabled and never expose the
dangerous `--jesus-take-the-wheel` mode through ChatGPT.

To use the MCP server from Claude Desktop and Claude mobile, enable the `claude`
profile. It runs ngrok with the account's stable free development domain:

```bash
docker compose --profile claude up -d
```

Set `NGROK_AUTHTOKEN` and a strong `SCHWAB_MCP_AUTH_TOKEN` in `.env` before
starting the profile. The ngrok admin UI is available at
`http://localhost:4040`; add the reported HTTPS URL plus `/mcp` as one custom
Claude connector and send the same `SCHWAB_MCP_AUTH_TOKEN` as
`Authorization: Bearer`. Claude's Free plan supports one custom remote
connector, and that connector can be used from supported desktop, web, and
mobile clients.

The `claude-tunnel` service refuses to start when
`SCHWAB_MCP_AUTH_TOKEN` is empty, preventing an unauthenticated public MCP
endpoint.

Generate the bearer token with:

```bash
openssl rand -hex 32
```

## Startup page workflow

1. Open `http://localhost:8888`.
2. Enter and save the Schwab client credentials if they were not supplied as
   environment variables.
3. Confirm the OAuth callback URL and MCP port.
4. MCP start is attempted automatically on control-panel launch by default.
5. Use **Start MCP server** or **Stop MCP server** as manual overrides.
6. If authentication is required, use **Authenticate with Schwab**.
7. Accept the local callback certificate warning.
8. After successful authorization, the token is saved and MCP starts
   automatically.
9. The MCP logs appear in the **MCP logs** panel.

## Ports

| Port | Purpose |
|---|---|
| `8888` | Startup page and control API |
| `8000` | Managed streamable-HTTP MCP endpoint (`/mcp`) |
| `8443` | Schwab HTTPS OAuth callback |

## Configuration

The startup page can change the MCP host/port, OAuth callback URL, continuous
run mode, optional daily auto-start and auto-stop schedules, and saved Schwab
credentials.

Environment variables:

| Variable | Description | Default |
|---|---|---|
| `SCHWAB_MCP_IMAGE` | Container image used by launcher scripts | `ghcr.io/dhirup/schwab-mcp:latest` |
| `SCHWAB_MCP_CONTAINER_NAME` | Container name | `schwab-mcp-control-panel` |
| `SCHWAB_MCP_UI_PORT` | Host port published for the UI | `8888` |
| `SCHWAB_MCP_SERVER_PORT` | Host port published for MCP | `8000` |
| `SCHWAB_MCP_CALLBACK_PORT` | Host port published for OAuth callback | `8443` |
| `SCHWAB_MCP_UI_HOST` | Control-panel bind host | `127.0.0.1` |
| `SCHWAB_MCP_SERVER_HOST` | Managed MCP bind host | `127.0.0.1` |
| `SCHWAB_CALLBACK_URL` | OAuth callback URL | `https://127.0.0.1:8443/callback` |
| `SCHWAB_MCP_ALWAYS_ON` | Run MCP continuously (ignore schedule) | `true` |
| `SCHWAB_MCP_AUTO_START` | Enable daily start-time auto-start | `false` |
| `SCHWAB_MCP_AUTO_START_TIME` | Auto-start time | `09:30` |
| `SCHWAB_MCP_AUTO_START_TIMEZONE` | IANA timezone | `America/New_York` |
| `SCHWAB_MCP_AUTO_STOP` | Enable daily close-time auto-stop | `true` |
| `SCHWAB_MCP_AUTO_STOP_TIME` | Auto-stop time | `16:00` |
| `SCHWAB_MCP_AUTO_STOP_TIMEZONE` | IANA timezone | `America/New_York` |
| `SCHWAB_MCP_DATA_DIR` | Persistent host data directory | Platform default |
| `SCHWAB_MCP_AUTH_TOKEN` | Static streamable-HTTP bearer token, 32+ characters | None |
| `OPENAI_TUNNEL_API_KEY` | Runtime key for Secure MCP Tunnel | None |
| `OPENAI_TUNNEL_ID` | OpenAI tunnel identifier | None |
| `OPENAI_TUNNEL_CLIENT_IMAGE` | Tunnel-client container image | `ghcr.io/openai/tunnel-client:latest` |
| `OPENAI_TUNNEL_ADMIN_PORT` | Local tunnel-client admin/health port | `8081` |
| `NGROK_AUTHTOKEN` | ngrok account token for the Claude profile | None |
| `NGROK_ADMIN_PORT` | Local ngrok inspection/admin port | `4040` |

The container command overrides the UI and MCP bind hosts to `0.0.0.0` because
services must be reachable from other Compose containers. Host port mappings
are bound to `127.0.0.1`, so the control panel, MCP endpoint, OAuth callback,
and tunnel admin UI are not exposed on the host's LAN or public interfaces.

## Manual container command

```bash
docker run --rm -it \
  -p 127.0.0.1:8888:8888 \
  -p 127.0.0.1:8000:8000 \
  -p 127.0.0.1:8443:8443 \
  -e SCHWAB_CLIENT_ID="..." \
  -e SCHWAB_CLIENT_SECRET="..." \
  -e SCHWAB_CALLBACK_URL="https://127.0.0.1:8443/callback" \
  -v "$HOME/.local/share/schwab-mcp:/root/.local/share/schwab-mcp" \
  ghcr.io/dhirup/schwab-mcp:latest
```

## OAuth troubleshooting

If startup authentication is required or token age exceeds the allowed maximum:

1. Confirm Client ID and Client Secret are saved.
2. Click **Authenticate with Schwab** in the control panel.
3. Confirm `https://127.0.0.1:8443/callback` is configured in the Schwab
   developer application.
4. Ensure port `8443` is not used by another process.
5. Complete the Schwab authorization in the newly opened tab.
6. Check the startup-page log panel for callback exchange errors.

Tokens and generated callback certificates are stored in the mounted data
directory. Preserve that directory across container restarts.
