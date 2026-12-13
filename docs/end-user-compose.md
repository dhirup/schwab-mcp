# Schwab MCP: End-User Docker Compose Guide

Use this guide to run the published Schwab MCP container without cloning or
building the project source.

You only need these files:

- [`compose.yaml`](../compose.yaml)
- [`.env.example`](../.env.example)
- [`ngrok-policy.yml`](../ngrok-policy.yml) (required only for the optional
  `claude` profile)

The Compose configuration pulls the published images:

- `ghcr.io/dhirup/schwab-mcp:latest`
- `ghcr.io/openai/tunnel-client:latest` when ChatGPT tunneling is enabled

## Prerequisites

- Docker Desktop, Docker Engine with Docker Compose, or Podman Compose
- A Schwab developer application key and secret
- This OAuth callback URL registered exactly in the Schwab developer portal:

```text
https://127.0.0.1:8443/callback
```

## 1. Create a folder

Create a folder for the deployment files and persistent application data:

```bash
mkdir schwab-mcp
cd schwab-mcp
```

Download `compose.yaml` and `.env.example` from the repository and place them
in this folder. If you will use the optional `claude` profile, also download
`ngrok-policy.yml`.

## 2. Create `.env`

macOS/Linux:

```bash
cp .env.example .env
```

Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and set the Schwab developer credentials:

```env
SCHWAB_CLIENT_ID=your-client-id
SCHWAB_CLIENT_SECRET=your-client-secret
```

If the MCP endpoint will be exposed through the Claude or OpenAI tunnel,
generate and set a strong bearer token:

```bash
openssl rand -hex 32
```

```env
SCHWAB_MCP_AUTH_TOKEN=generated-64-character-value
```

The server refuses configured bearer tokens shorter than 32 characters.

Keep `.env` private. It contains credentials and should not be shared or
committed to version control.

## 3. Start Schwab MCP

Pull the latest image and start the service:

```bash
docker compose pull
docker compose --profile local up -d
```

Use the `local` profile when you want a host-local MCP endpoint on
`http://localhost:8000/mcp`. For tunnel-only usage (no host `8000` publish),
start without `local`:

```bash
docker compose up -d
```

Open:

```text
http://localhost:8888
```

The control panel lets you:

- Start or stop the MCP process
- Complete Schwab authentication
- Configure the MCP port and OAuth callback
- Configure optional daily auto-start/auto-stop windows and weekend scheduling
- View MCP logs
- Authenticate with Schwab from the page when token refresh/login is needed

When you save settings in the control panel UI, those values are persisted to
`.schwab-mcp-data/control-panel-settings.json` and loaded automatically on the
next startup.

By default, the control panel runs MCP continuously and starts it on launch.
If you disable continuous mode in the UI, daily auto-start and auto-stop
scheduling controls (including weekend behavior) become active. If Schwab
authentication is required, use the **Authenticate with Schwab** button in the
control panel. Accept the local self-signed certificate warning only after
confirming the callback address is:

```text
https://127.0.0.1:8443/callback
```

The MCP endpoint inside the Compose network is always:

```text
http://schwab-mcp:8000/mcp
```

With `--profile local`, the same endpoint is also published to:

```text
http://localhost:8000/mcp
```

Without `local`, host port `8000` is not published. This reduces local attack
surface while still allowing tunnel sidecars to reach MCP over the private
Compose network.

## Persistent files

Compose stores persistent data in:

```text
./.schwab-mcp-data/
```

It contains the Schwab token, saved credentials, and OAuth callback
certificate, plus saved control-panel runtime configuration:

```text
.schwab-mcp-data/token.yaml
.schwab-mcp-data/credentials.yaml
.schwab-mcp-data/control-panel-settings.json
.schwab-mcp-data/ssl/callback-cert.pem
.schwab-mcp-data/ssl/callback-key.pem
```

Keep `.schwab-mcp-data` when stopping or updating the container. Delete it only
if you intentionally want to remove saved authentication data.

## Optional: connect ChatGPT with OpenAI Secure MCP Tunnel

The OpenAI tunnel sidecar is disabled by default.

In OpenAI Platform:

1. Create a tunnel in organization tunnel settings.
2. Create a runtime API key with Tunnels **Read** and **Use** permissions.
3. Copy the runtime key and tunnel ID.

Add them to `.env`:

```env
OPENAI_TUNNEL_API_KEY=...
OPENAI_TUNNEL_ID=tunnel_...
```

Start with the optional ChatGPT profile:

```bash
docker compose --profile chatgpt pull
docker compose --profile chatgpt up -d
```

The tunnel forwards requests privately to the MCP container. No public MCP URL
or inbound internet port is required.

After Compose starts, use the control panel to click **Start MCP server**. The
tunnel sidecar waits for MCP to begin listening on port `8000` before starting
OpenAI discovery and polling. If ChatGPT was already connected and MCP was
fully restarted, restart the sidecar:

```bash
docker compose --profile chatgpt restart chatgpt-tunnel
```

In ChatGPT Plugins:

1. Select **Add custom MCP server**.
2. Choose **Tunnel**.
3. Select or enter the same `OPENAI_TUNNEL_ID`.
4. Create the connection and refresh the available tools.

## Optional: connect Claude Desktop and iPhone through ngrok

The `claude` Compose profile publishes no MCP port publicly by itself. It runs
ngrok, which provides a free account-assigned HTTPS domain for a personal
Claude connector.

1. Create a free ngrok account.
2. Copy the ngrok auth token.
3. Add it to `.env`:

```env
NGROK_AUTHTOKEN=...
SCHWAB_MCP_AUTH_TOKEN=generated-strong-token
```

4. Start MCP and the tunnel:

```bash
docker compose --profile claude up -d
```

The `claude-tunnel` service exits rather than publishing the endpoint when
`SCHWAB_MCP_AUTH_TOKEN` is empty.

The `claude` profile uses [`ngrok-policy.yml`](../ngrok-policy.yml), mounted as
an ngrok traffic policy file at container startup. Update that file locally and
restart `claude-tunnel` to apply changes.

5. In the ngrok dashboard, open **Gateway → Endpoints** and copy the public
   HTTPS URL for the active endpoint:

```text
https://dashboard.ngrok.com/endpoints
```

6. Append `/mcp` to that URL (required):

```text
https://your-assigned-name.ngrok-free.dev/mcp
```

7. In Claude, open **Settings → Connectors**, choose **Add custom connector**,
   and add that URL.
8. Select **API key** as the sign-in method, use `Authorization: Bearer`, and
   enter the value of `SCHWAB_MCP_AUTH_TOKEN`.

Claude connects to the remote endpoint from Anthropic's cloud, so the connector
is available to the same Claude account on supported desktop and mobile apps.
Claude Free currently permits one custom remote connector.

ngrok's free account-assigned development domain remains stable across agent
restarts. Do not share it publicly and keep the bearer token private.

You can inspect Claude connector requests in ngrok at:

```text
https://dashboard.ngrok.com/traffic-inspector
```

## Common commands

Check container status:

```bash
docker compose ps
```

View Schwab MCP and control-panel logs:

```bash
docker compose logs -f schwab-mcp
```

View OpenAI tunnel logs:

```bash
docker compose logs -f chatgpt-tunnel
```

View ngrok logs:

```bash
docker compose logs -f claude-tunnel
```

Stop services while retaining tokens and credentials:

```bash
docker compose --profile chatgpt down
```

Update to the newest images:

```bash
docker compose --profile chatgpt pull
docker compose --profile chatgpt up -d
```

Start only the OpenAI tunnel sidecar:

```bash
docker compose --profile chatgpt up -d chatgpt-tunnel
```

Stop only the OpenAI tunnel sidecar:

```bash
docker compose --profile chatgpt stop chatgpt-tunnel
```

Start or stop only the Claude/ngrok sidecar:

```bash
docker compose --profile claude up -d claude-tunnel
docker compose --profile claude stop claude-tunnel
```

## Ports

| Port | Purpose |
|---|---|
| `8888` | Control panel |
| `8000` | MCP streamable-HTTP endpoint (published on host only with `--profile local`) |
| `8443` | Schwab OAuth callback |
| `8081` | Optional OpenAI tunnel-client admin UI |
| `4040` | Optional ngrok local API/UI port (may be unavailable on ngrok v3 image defaults) |

All published ports are bound to host loopback (`127.0.0.1`) by default. The
MCP service listens on `0.0.0.0` inside the private Compose network so tunnel
sidecars can reach it. Port `8000` is exposed on host interfaces only when the
`local` profile is enabled.

Ports can be changed in `.env`. If `SCHWAB_MCP_CALLBACK_PORT` changes, update
`SCHWAB_CALLBACK_URL` and the callback URL registered in the Schwab developer
portal to the exact same value.

## Troubleshooting

### Schwab login does not open

- Allow popups for `http://localhost:8888`.
- Confirm Client ID and Client Secret are present in `.env` or saved from the
  control panel.
- Confirm the callback is registered as
  `https://127.0.0.1:8443/callback`.
- Check:

```bash
docker compose logs -f schwab-mcp
```

### A port is already in use

Change the host port in `.env`. For example:

```env
SCHWAB_MCP_UI_PORT=9080
```

Then restart:

```bash
docker compose up -d
```

### ChatGPT cannot find or use the tunnel

- Confirm `OPENAI_TUNNEL_ID` matches the ChatGPT connector configuration.
- Confirm the runtime key has Tunnels **Read** and **Use** permissions.
- Confirm the tunnel is associated with the target ChatGPT workspace.
- Check `http://localhost:8081/readyz`.
- Inspect tunnel logs:

```bash
docker compose logs -f chatgpt-tunnel
```

### Claude cannot connect through ngrok

- Confirm MCP is started in the control panel (`http://localhost:8888`) before
  connecting from Claude.
- Confirm Claude connector URL includes `/mcp`:
  `https://<your-ngrok-domain>/mcp`.
- If ngrok shows error `8012`, upstream is unreachable (usually MCP not
  started yet).
- If Schwab MCP logs show `POST / ... 404`, Claude is hitting `/` instead of
  `/mcp`.
- Check:

```bash
docker compose ps
docker compose logs -f schwab-mcp claude-tunnel
```

## Security

- Keep `.env` and `.schwab-mcp-data` private.
- Set `SCHWAB_MCP_AUTH_TOKEN` before enabling the `chatgpt` or `claude`
  profile.
- Do not commit them to Git or share them with support.
- Keep Discord or Signal trading approvals enabled for write operations.
- Never enable `--jesus-take-the-wheel` when the MCP server can be reached by
  ChatGPT or another remote client.
