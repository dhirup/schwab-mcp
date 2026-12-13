"""Browser control panel and supervisor for containerized Schwab MCP."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import ssl
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, time as dt_time, timedelta
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from schwab import auth as schwab_auth
from schwab.client import AsyncClient

from schwab_mcp import auth as mcp_auth, tokens

logger = logging.getLogger(__name__)

APP_NAME = "schwab-mcp"
DEFAULT_CALLBACK_URL = "https://127.0.0.1:8443/callback"
DEFAULT_AUTO_START_TIME = "09:30"
DEFAULT_AUTO_STOP_TIME = "16:00"
DEFAULT_AUTO_STOP_TIMEZONE = "America/New_York"
_LOG_LIMIT = 500
_TOKEN_CHECK_INTERVAL_SECONDS = 30.0
_SUPERVISOR_INTERVAL_SECONDS = 1.0
_PROCESS_STOP_TIMEOUT_SECONDS = 10.0
_AUTH_LOG_PATTERN = re.compile(
    r"LoginRequiredError|invalid_grant|invalid[_ -]token|refresh token.*(failed|invalid|expired)|"
    r"token.*(invalid|expired).*refresh|401 Unauthorized",
    re.IGNORECASE,
)


@dataclass(slots=True)
class ControlPanelSettings:
    """Configuration for the browser UI, MCP process, and OAuth callback."""

    ui_host: str = "127.0.0.1"
    ui_port: int = 8888
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8000
    callback_url: str = DEFAULT_CALLBACK_URL
    base_url: str = "https://api.schwabapi.com"
    token_path: str = tokens.token_path(APP_NAME)
    no_technical_tools: bool = False
    json_output: bool = False
    always_on: bool = True
    runs_on_weekends: bool = True
    auto_start_time: str = DEFAULT_AUTO_START_TIME
    schedule_timezone: str = DEFAULT_AUTO_STOP_TIMEZONE
    auto_stop_time: str = DEFAULT_AUTO_STOP_TIME


def parse_close_time(value: str) -> dt_time:
    """Parse a 24-hour HH:MM close time."""
    try:
        parsed = datetime.strptime(value, "%H:%M")
    except ValueError as exc:
        raise ValueError("close time must be a valid 24-hour HH:MM value") from exc
    return dt_time(parsed.hour, parsed.minute)


def validate_callback_url(value: str) -> tuple[str, int, str]:
    """Validate a local HTTPS callback URL and return host, port, and path."""
    parsed = urlsplit(value)
    host = parsed.hostname
    if parsed.scheme != "https":
        raise ValueError("callback URL must use https")
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("callback URL host must be 127.0.0.1 or localhost")
    if parsed.username or parsed.password:
        raise ValueError("callback URL cannot contain credentials")
    if not parsed.path.startswith("/"):
        raise ValueError("callback URL path must be absolute")
    if parsed.query or parsed.fragment:
        raise ValueError("callback URL cannot contain a query or fragment")
    port = parsed.port or 443
    return host, port, parsed.path


def next_market_close(
    now: datetime,
    close_time: dt_time,
    timezone_name: str,
    runs_on_weekends: bool = True,
) -> datetime:
    """Return the next daily scheduled time in UTC."""
    local_zone = ZoneInfo(timezone_name)
    local_now = now.astimezone(local_zone)
    close = local_now.replace(
        hour=close_time.hour,
        minute=close_time.minute,
        second=0,
        microsecond=0,
    )
    if close <= local_now:
        close += timedelta(days=1)
    if not runs_on_weekends:
        while close.weekday() >= 5:
            close += timedelta(days=1)
    return close.astimezone(UTC)


def _ensure_ssl_certificate(certificate_path: Path, key_path: Path) -> None:
    if certificate_path.exists() and key_path.exists():
        return

    certificate_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(private_key, hashes.SHA256())
    )

    key_bytes = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    key_path.write_bytes(key_bytes)
    key_path.chmod(0o600)
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    certificate_path.chmod(0o644)


class ControlPanel:
    """Supervise an MCP subprocess and its Schwab authentication state."""

    def __init__(self, settings: ControlPanelSettings) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self._process: subprocess.Popen[str] | None = None
        self._process_output_thread: threading.Thread | None = None
        self._logs: deque[str] = deque(maxlen=_LOG_LIMIT)
        self._last_event = "MCP server is stopped."
        self._last_exit_code: int | None = None
        self._auth_context: Any | None = None
        self._auth_url: str | None = None
        self._auth_reason: str | None = None
        self._restart_after_auth = False
        self._last_token_check = 0.0
        self._last_auto_start_day: str | None = None
        self._last_auto_stop_day: str | None = None
        self._callback_port_change: Any | None = None
        self._callback_error: str | None = None
        self._stop_event = threading.Event()
        self._supervisor = threading.Thread(target=self._supervise, name="mcp-supervisor", daemon=True)
        self._supervisor.start()

    def set_callback_reconfigure(self, callback: Any) -> None:
        """Register the HTTPS listener reconfiguration hook."""
        self._callback_port_change = callback

    def set_callback_error(self, message: str | None) -> None:
        """Record HTTPS callback listener startup errors for the UI."""
        with self._lock:
            self._callback_error = message
            if message:
                self._append_log(f"Callback listener: {message}")

    def close(self) -> None:
        """Stop the supervisor and managed child process."""
        self._stop_event.set()
        self.stop_server("control panel shutdown")
        self._supervisor.join(timeout=2.0)

    def _append_log(self, message: str) -> None:
        timestamp = datetime.now().astimezone().strftime("%H:%M:%S")
        self._logs.append(f"{timestamp} {message}")

    def _credentials(self) -> tokens.Credentials:
        saved = tokens.load_credentials(tokens.credentials_path(APP_NAME))
        return tokens.Credentials(
            client_id=os.getenv("SCHWAB_CLIENT_ID") or saved.client_id,
            client_secret=os.getenv("SCHWAB_CLIENT_SECRET") or saved.client_secret,
        )

    def _prepare_authentication(self, reason: str) -> bool:
        with self._lock:
            if self._auth_context is not None:
                return True
            credentials = self._credentials()
            if not credentials.client_id or not credentials.client_secret:
                self._auth_reason = (
                    f"{reason} Configure SCHWAB_CLIENT_ID and SCHWAB_CLIENT_SECRET, then try starting the server again."
                )
                self._last_event = self._auth_reason
                self._append_log(self._auth_reason)
                return False

            callback_url = self.settings.callback_url
            validate_callback_url(callback_url)
            self._auth_context = schwab_auth.get_auth_context(
                credentials.client_id,
                callback_url,
                base_url=self.settings.base_url,
            )
            self._auth_url = self._auth_context.authorization_url
            self._auth_reason = reason
            self._last_event = reason
            self._append_log(f"{reason} Schwab authentication required.")
            return True

    def _validate_token(self) -> bool:
        credentials = self._credentials()
        if not credentials.client_id or not credentials.client_secret:
            self._prepare_authentication("Schwab application credentials are missing.")
            return False

        token_manager = tokens.Manager(self.settings.token_path)
        try:
            client = mcp_auth.easy_client(
                client_id=credentials.client_id,
                client_secret=credentials.client_secret,
                callback_url=self.settings.callback_url,
                token_manager=token_manager,
                asyncio=True,
                interactive=False,
                enforce_enums=False,
                max_token_age=mcp_auth.DEFAULT_MAX_TOKEN_AGE_SECONDS,
                base_url=self.settings.base_url,
            )
            if not isinstance(client, AsyncClient):
                raise TypeError("Schwab authentication did not return an async client")
            return True
        except mcp_auth.LoginRequiredError as exc:
            self._prepare_authentication(str(exc))
            return False
        except Exception:
            logger.exception("Failed to validate Schwab authentication")
            with self._lock:
                self._last_event = "Schwab token validation failed; inspect MCP logs."
                self._append_log(self._last_event)
            return False

    def start_server(self) -> tuple[bool, str]:
        """Start the managed MCP HTTP process, or request OAuth when required."""
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return True, "MCP server is already running."
            self._restart_after_auth = True

        if not self._validate_token():
            with self._lock:
                message = self._auth_reason or self._last_event
            return False, message

        command = [
            sys.executable,
            "-m",
            "schwab_mcp.cli",
            "server",
            "--http",
            "--host",
            self.settings.mcp_host,
            "--port",
            str(self.settings.mcp_port),
            "--callback-url",
            self.settings.callback_url,
            "--base-url",
            self.settings.base_url,
            "--token-path",
            self.settings.token_path,
        ]
        if self.settings.no_technical_tools:
            command.append("--no-technical-tools")
        if self.settings.json_output:
            command.append("--json")

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["SCHWAB_CALLBACK_URL"] = self.settings.callback_url
        try:
            process = subprocess.Popen(  # noqa: S603 - fixed Python module and controlled arguments
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
        except OSError as exc:
            with self._lock:
                self._last_event = f"Could not start MCP server: {exc}"
                self._append_log(self._last_event)
            return False, self._last_event

        with self._lock:
            self._process = process
            self._last_exit_code = None
            self._restart_after_auth = False
            self._last_auto_stop_day = None
            self._last_event = f"MCP server started on {self.settings.mcp_host}:{self.settings.mcp_port}."
            self._append_log(self._last_event)
        self._process_output_thread = threading.Thread(
            target=self._drain_process_output,
            args=(process,),
            name="mcp-output",
            daemon=True,
        )
        self._process_output_thread.start()
        return True, self._last_event

    def stop_server(self, reason: str) -> tuple[bool, str]:
        """Stop the MCP subprocess."""
        with self._lock:
            process = self._process
            if process is None or process.poll() is not None:
                return False, "MCP server is not running."

        process.terminate()
        try:
            process.wait(timeout=_PROCESS_STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5.0)
        with self._lock:
            if self._process is process:
                self._process = None
            self._last_exit_code = process.returncode
            self._last_event = f"MCP server stopped: {reason}."
            self._append_log(self._last_event)
        return True, self._last_event

    def complete_auth_callback(self, received_url: str) -> tuple[bool, str]:
        """Exchange the OAuth callback for a token and optionally restart MCP."""
        with self._lock:
            context = self._auth_context
            restart = self._restart_after_auth
            credentials = self._credentials()
        if context is None:
            return False, "No OAuth request is pending."
        if not credentials.client_id or not credentials.client_secret:
            return False, "Schwab application credentials are missing."

        try:
            schwab_auth.client_from_received_url(
                credentials.client_id,
                credentials.client_secret,
                context,
                received_url,
                tokens.Manager(self.settings.token_path).write,
                asyncio=True,
                enforce_enums=False,
                base_url=self.settings.base_url,
            )
        except Exception as exc:
            logger.exception("Schwab OAuth callback exchange failed")
            with self._lock:
                self._last_event = f"OAuth callback failed: {exc}"
                self._append_log(self._last_event)
            return False, self._last_event

        with self._lock:
            self._auth_context = None
            self._auth_url = None
            self._auth_reason = None
            self._restart_after_auth = False
            self._last_event = "Schwab authentication completed and token saved."
            self._append_log(self._last_event)

        if restart:
            started, message = self.start_server()
            if not started:
                return False, message
            return True, f"Schwab authentication completed. {message}"
        return True, self._last_event

    def save_settings(self, payload: dict[str, Any]) -> tuple[bool, str]:
        """Apply settings submitted by the startup page."""
        old_callback = self.settings.callback_url
        with self._lock:
            if "mcp_host" in payload:
                host = str(payload["mcp_host"]).strip()
                if not host:
                    raise ValueError("MCP host cannot be empty")
                self.settings.mcp_host = host
            if "mcp_port" in payload:
                self.settings.mcp_port = _port(payload["mcp_port"], "MCP port")
            if "callback_url" in payload:
                callback_url = str(payload["callback_url"]).strip()
                validate_callback_url(callback_url)
                self.settings.callback_url = callback_url
            if "always_on" in payload:
                self.settings.always_on = bool(payload["always_on"])
            if "runs_on_weekends" in payload:
                self.settings.runs_on_weekends = bool(payload["runs_on_weekends"])
            if "auto_start_time" in payload:
                start_time = str(payload["auto_start_time"]).strip()
                parse_close_time(start_time)
                self.settings.auto_start_time = start_time
            if "schedule_timezone" in payload:
                timezone_name = str(payload["schedule_timezone"]).strip()
                ZoneInfo(timezone_name)
                self.settings.schedule_timezone = timezone_name
            if "auto_start_timezone" in payload:
                timezone_name = str(payload["auto_start_timezone"]).strip()
                ZoneInfo(timezone_name)
                self.settings.schedule_timezone = timezone_name
            if "auto_stop_time" in payload:
                close_time = str(payload["auto_stop_time"]).strip()
                parse_close_time(close_time)
                self.settings.auto_stop_time = close_time
            if "auto_stop_timezone" in payload:
                timezone_name = str(payload["auto_stop_timezone"]).strip()
                ZoneInfo(timezone_name)
                self.settings.schedule_timezone = timezone_name
            if any(key in payload for key in ("client_id", "client_secret")):
                client_id = str(payload.get("client_id", "")).strip()
                client_secret = str(payload.get("client_secret", "")).strip()
                if bool(client_id) != bool(client_secret):
                    raise ValueError("client ID and client secret must be provided together")
                if client_id and client_secret:
                    tokens.save_credentials(tokens.credentials_path(APP_NAME), client_id, client_secret)
            self._last_event = "Settings saved. Stop and restart MCP to apply connection changes."
            self._append_log(self._last_event)

        if self.settings.callback_url != old_callback and self._callback_port_change is not None:
            self._callback_port_change()
        return True, self._last_event

    def status(self) -> dict[str, Any]:
        """Return a JSON-safe snapshot for the startup page."""
        with self._lock:
            process = self._process
            running = process is not None and process.poll() is None
            if self.settings.always_on:
                next_start = None
                next_close = None
            else:
                next_start = next_market_close(
                    datetime.now(UTC),
                    parse_close_time(self.settings.auto_start_time),
                    self.settings.schedule_timezone,
                    runs_on_weekends=self.settings.runs_on_weekends,
                ).isoformat()
                next_close = next_market_close(
                    datetime.now(UTC),
                    parse_close_time(self.settings.auto_stop_time),
                    self.settings.schedule_timezone,
                    runs_on_weekends=self.settings.runs_on_weekends,
                ).isoformat()
            return {
                "running": running,
                "pid": process.pid if running and process is not None else None,
                "mcp_host": self.settings.mcp_host,
                "mcp_port": self.settings.mcp_port,
                "callback_url": self.settings.callback_url,
                "always_on": self.settings.always_on,
                "runs_on_weekends": self.settings.runs_on_weekends,
                "auto_start_time": self.settings.auto_start_time,
                "schedule_timezone": self.settings.schedule_timezone,
                "next_auto_start": next_start,
                "auto_stop_time": self.settings.auto_stop_time,
                "next_auto_stop": next_close,
                "auth_required": self._auth_context is not None,
                "auth_url": self._auth_url,
                "auth_reason": self._auth_reason,
                "callback_error": self._callback_error,
                "last_event": self._last_event,
                "last_exit_code": self._last_exit_code,
                "logs": list(self._logs),
            }

    def _drain_process_output(self, process: subprocess.Popen[str]) -> None:
        if process.stdout is None:
            return
        for line in process.stdout:
            message = line.rstrip()
            if not message:
                continue
            with self._lock:
                self._append_log(message)
            if _AUTH_LOG_PATTERN.search(message):
                threading.Thread(
                    target=self._handle_runtime_auth_problem,
                    args=(f"Authentication problem detected: {message[:200]}",),
                    name="runtime-auth-handler",
                    daemon=True,
                ).start()

    def _handle_runtime_auth_problem(self, reason: str) -> None:
        with self._lock:
            was_running = self._process is not None and self._process.poll() is None
            self._restart_after_auth = was_running or self._restart_after_auth
        if was_running:
            self.stop_server("Schwab authentication is required")
        self._prepare_authentication(reason)

    def _supervise(self) -> None:
        while not self._stop_event.is_set():
            self._supervise_once()
            self._stop_event.wait(_SUPERVISOR_INTERVAL_SECONDS)

    def _supervise_once(self) -> None:
        should_auto_start = False
        with self._lock:
            process = self._process
            if process is not None and process.poll() is not None:
                self._last_exit_code = process.returncode
                self._last_event = f"MCP server exited with code {process.returncode}."
                self._append_log(self._last_event)
                self._process = None
                return
            if process is None:
                if self.settings.always_on:
                    return
                local_zone = ZoneInfo(self.settings.schedule_timezone)
                local_now = datetime.now(local_zone)
                if not self.settings.runs_on_weekends and local_now.weekday() >= 5:
                    return
                start_time = parse_close_time(self.settings.auto_start_time)
                start = local_now.replace(
                    hour=start_time.hour,
                    minute=start_time.minute,
                    second=0,
                    microsecond=0,
                )
                today = local_now.date().isoformat()
                if local_now >= start and self._last_auto_start_day != today:
                    self._last_auto_start_day = today
                    should_auto_start = True
                if not should_auto_start:
                    return

            if process is not None and not self.settings.always_on:
                local_zone = ZoneInfo(self.settings.schedule_timezone)
                local_now = datetime.now(local_zone)
                if not self.settings.runs_on_weekends and local_now.weekday() >= 5:
                    return
                close_time = parse_close_time(self.settings.auto_stop_time)
                close = local_now.replace(
                    hour=close_time.hour,
                    minute=close_time.minute,
                    second=0,
                    microsecond=0,
                )
                today = local_now.date().isoformat()
                if local_now >= close and self._last_auto_stop_day != today:
                    self._last_auto_stop_day = today
                    threading.Thread(
                        target=self.stop_server,
                        args=(
                            "automatic scheduled stop "
                            f"({self.settings.auto_stop_time} {self.settings.schedule_timezone})",
                        ),
                        name="auto-stop",
                        daemon=True,
                    ).start()
                    return

            if process is not None:
                now = time.monotonic()
                if now - self._last_token_check < _TOKEN_CHECK_INTERVAL_SECONDS:
                    return
                self._last_token_check = now

        if should_auto_start:
            self.start_server()
            return

        if not self._validate_token():
            self._handle_runtime_auth_problem(self._auth_reason or "Schwab token refresh is required.")


def _port(value: Any, name: str) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if port < 1 or port > 65535:
        raise ValueError(f"{name} must be between 1 and 65535")
    return port


def _start_response_status(ok: bool, payload: dict[str, Any]) -> HTTPStatus:
    if payload.get("auth_url"):
        return HTTPStatus.ACCEPTED
    return HTTPStatus.OK if ok else HTTPStatus.CONFLICT


def _startup_html() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Schwab MCP Control Panel</title>
  <style>
    :root { color-scheme: light dark; font-family: Inter, system-ui, sans-serif; }
    body { margin: 0 auto; max-width: 1100px; padding: 1.5rem; }
    .card { border: 1px solid #64748b55; border-radius: 10px; margin-bottom: 1rem; padding: 1rem; }
    .row { display: flex; flex-wrap: wrap; gap: .75rem; align-items: center; margin: .55rem 0; }
    label { flex: 0 0 220px; font-weight: 650; }
    input { min-width: 280px; padding: .45rem; }
    button { cursor: pointer; padding: .55rem .9rem; border-radius: 6px; }
    #status.running { color: #16a34a; } #status.stopped { color: #dc2626; }
    #logs { background: #0f172a; color: #dbeafe; min-height: 260px; max-height: 480px;
            overflow: auto; padding: 1rem; white-space: pre-wrap; border-radius: 8px; }
    .danger { background: #991b1b; color: white; }
    .auth { padding: .7rem; background: #fef3c7; color: #451a03; border-radius: 8px; }
  </style>
</head>
<body>
  <h1>Schwab MCP Control Panel</h1>
  <div class="card">
    <h2 id="status" class="stopped">MCP: STOPPED</h2>
    <p id="event"></p>
    <div id="auth" class="auth" hidden>
      <p id="auth-reason"></p>
      <a id="auth-link" target="_blank" rel="noopener noreferrer">Open Schwab authentication</a>
    </div>
    <button id="start-btn" onclick="startServer()">Start MCP server</button>
    <button id="stop-btn" class="danger" onclick="stopServer()">Stop MCP server</button>
    <button id="auth-btn" onclick="openAuthLink()" disabled>Authenticate with Schwab</button>
  </div>
  <div class="card">
    <h2>Configuration</h2>
    <div class="row"><label for="mcp-host">MCP host</label><input id="mcp-host"></div>
    <div class="row"><label for="mcp-port">MCP port</label><input id="mcp-port" type="number" min="1" max="65535"></div>
    <div class="row"><label for="callback-url">OAuth callback URL</label><input id="callback-url"></div>
  <div class="row"><label for="always-on">MCP server runs all the time</label><input id="always-on" type="checkbox"></div>
  <div class="row"><label for="start-time">Auto Start time</label><input id="start-time" placeholder="09:30"></div>
  <div class="row"><label for="close-time">Auto Stop time</label><input id="close-time" placeholder="16:00"></div>
    <div class="row"><label for="timezone">Timezone</label>
      <select id="timezone">
        <option value="America/New_York">America/New_York</option>
        <option value="America/Detroit">America/Detroit</option>
        <option value="America/Kentucky/Louisville">America/Kentucky/Louisville</option>
        <option value="America/Kentucky/Monticello">America/Kentucky/Monticello</option>
        <option value="America/Indiana/Indianapolis">America/Indiana/Indianapolis</option>
        <option value="America/Indiana/Vincennes">America/Indiana/Vincennes</option>
        <option value="America/Indiana/Winamac">America/Indiana/Winamac</option>
        <option value="America/Indiana/Marengo">America/Indiana/Marengo</option>
        <option value="America/Indiana/Petersburg">America/Indiana/Petersburg</option>
        <option value="America/Indiana/Vevay">America/Indiana/Vevay</option>
        <option value="America/Chicago">America/Chicago</option>
        <option value="America/Indiana/Tell_City">America/Indiana/Tell_City</option>
        <option value="America/Indiana/Knox">America/Indiana/Knox</option>
        <option value="America/Menominee">America/Menominee</option>
        <option value="America/North_Dakota/Center">America/North_Dakota/Center</option>
        <option value="America/North_Dakota/New_Salem">America/North_Dakota/New_Salem</option>
        <option value="America/North_Dakota/Beulah">America/North_Dakota/Beulah</option>
        <option value="America/Denver">America/Denver</option>
        <option value="America/Boise">America/Boise</option>
        <option value="America/Phoenix">America/Phoenix</option>
        <option value="America/Los_Angeles">America/Los_Angeles</option>
        <option value="America/Anchorage">America/Anchorage</option>
        <option value="America/Juneau">America/Juneau</option>
        <option value="America/Sitka">America/Sitka</option>
        <option value="America/Metlakatla">America/Metlakatla</option>
        <option value="America/Yakutat">America/Yakutat</option>
        <option value="America/Nome">America/Nome</option>
        <option value="America/Adak">America/Adak</option>
        <option value="Pacific/Honolulu">Pacific/Honolulu</option>
        <option value="Pacific/Pago_Pago">Pacific/Pago_Pago</option>
        <option value="Pacific/Guam">Pacific/Guam</option>
        <option value="Pacific/Saipan">Pacific/Saipan</option>
        <option value="America/Puerto_Rico">America/Puerto_Rico</option>
        <option value="America/St_Thomas">America/St_Thomas</option>
      </select>
    </div>
  <div class="row"><label for="weekends">Run on weekends</label><input id="weekends" type="checkbox"></div>
    <div class="row"><label for="client-id">Schwab Client ID</label><input id="client-id" autocomplete="off"></div>
    <div class="row"><label for="client-secret">Schwab Client Secret</label><input id="client-secret" type="password" autocomplete="new-password"></div>
    <button onclick="saveSettings()">Save configuration</button>
  </div>
  <div class="card">
    <h2>MCP logs</h2>
    <div class="row">
      <button onclick="copyLogs()">Copy logs</button>
      <button onclick="downloadLogs()">Download logs</button>
    </div>
    <pre id="logs"></pre>
  </div>
  <script>
    let settingsDirty = false;
    let syncingSettings = false;
    let currentLogs = [];

    async function request(url, options = {}) {
      const response = await fetch(url, options);
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.message || payload.error || response.statusText);
      return payload;
    }
    function applyScheduleFieldState(alwaysOn) {
      const disabled = Boolean(alwaysOn);
      document.getElementById('start-time').disabled = disabled;
      document.getElementById('close-time').disabled = disabled;
      document.getElementById('timezone').disabled = disabled;
      document.getElementById('weekends').disabled = disabled;
    }
    function markSettingsDirty() {
      if (!syncingSettings) settingsDirty = true;
    }
    function bindSettingsDirtyTracking() {
      const ids = [
        'mcp-host',
        'mcp-port',
        'callback-url',
        'always-on',
        'start-time',
        'close-time',
        'timezone',
        'weekends',
        'client-id',
        'client-secret'
      ];
      for (const id of ids) {
        const element = document.getElementById(id);
        const eventName = element.type === 'checkbox' || element.tagName === 'SELECT' ? 'change' : 'input';
        element.addEventListener(eventName, markSettingsDirty);
      }
      document.getElementById('always-on').addEventListener('change', () => {
        applyScheduleFieldState(document.getElementById('always-on').checked);
      });
    }
    async function refresh() {
      try {
        const state = await request('/api/status');
        const status = document.getElementById('status');
        status.textContent = `MCP: ${state.running ? 'RUNNING' : 'STOPPED'}${state.pid ? ` (PID ${state.pid})` : ''}`;
        status.className = state.running ? 'running' : 'stopped';
        document.getElementById('event').textContent =
          `${state.last_event} ${state.next_auto_start ? `Next auto-start: ${state.next_auto_start}` : ''} ${state.next_auto_stop ? `Next auto-stop: ${state.next_auto_stop}` : ''}`;
        if (!settingsDirty) {
          syncingSettings = true;
          document.getElementById('mcp-host').value = state.mcp_host;
          document.getElementById('mcp-port').value = state.mcp_port;
          document.getElementById('callback-url').value = state.callback_url;
          document.getElementById('always-on').checked = state.always_on;
          document.getElementById('weekends').checked = state.runs_on_weekends;
          document.getElementById('start-time').value = state.auto_start_time;
          document.getElementById('close-time').value = state.auto_stop_time;
          document.getElementById('timezone').value = state.schedule_timezone;
          applyScheduleFieldState(state.always_on);
          syncingSettings = false;
        }
        currentLogs = state.logs || [];
        const logsElement = document.getElementById('logs');
        const selection = window.getSelection ? window.getSelection() : null;
        const copyingLogs = selection && selection.toString().length > 0 && logsElement.contains(selection.anchorNode);
        if (!copyingLogs) {
          logsElement.textContent = currentLogs.join('\\n');
          logsElement.scrollTop = logsElement.scrollHeight;
        }
        const auth = document.getElementById('auth');
        auth.hidden = !state.auth_required || !state.auth_url;
        document.getElementById('auth-reason').textContent = state.auth_reason || state.callback_error || '';
        const link = document.getElementById('auth-link');
        link.href = state.auth_url || '#';
        const authFailed = Boolean(state.auth_required && state.auth_url);
        document.getElementById('start-btn').disabled = authFailed;
        document.getElementById('stop-btn').disabled = authFailed;
        document.getElementById('auth-btn').disabled = !authFailed;
      } catch (error) {
        document.getElementById('event').textContent = `Control panel error: ${error}`;
      }
    }
    async function copyLogs() {
      const text = currentLogs.join('\\n');
      try {
        await navigator.clipboard.writeText(text);
      } catch (error) {
        alert(`Could not copy logs: ${error}`);
      }
    }
    function downloadLogs() {
      const text = currentLogs.join('\\n');
      const blob = new Blob([text], {type: 'text/plain;charset=utf-8'});
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      const timestamp = new Date().toISOString().replaceAll(':', '-');
      link.href = url;
      link.download = `schwab-mcp-logs-${timestamp}.txt`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    }
    async function startServer() {
      const authWindow = window.open('about:blank', '_blank');
      try {
        const state = await request('/api/server/start', {method: 'POST'});
        if (state.auth_url) {
          if (authWindow) {
            authWindow.location.replace(state.auth_url);
          } else {
            window.open(state.auth_url, '_blank', 'noopener,noreferrer');
          }
        } else {
          if (authWindow) authWindow.close();
          if (!state.ok) alert(state.message || 'MCP server could not be started.');
        }
      } catch (error) {
        if (authWindow) authWindow.close();
        alert(error);
      }
      await refresh();
    }
    async function stopServer() {
      try { await request('/api/server/stop', {method: 'POST'}); }
      catch (error) { alert(error); }
      await refresh();
    }
    function openAuthLink() {
      const link = document.getElementById('auth-link').href;
      if (!link || link.endsWith('#')) {
        alert('No authentication link is available yet.');
        return;
      }
      window.open(link, '_blank', 'noopener,noreferrer');
    }
    async function saveSettings() {
      const payload = {
        mcp_host: document.getElementById('mcp-host').value,
        mcp_port: Number(document.getElementById('mcp-port').value),
        callback_url: document.getElementById('callback-url').value,
        always_on: document.getElementById('always-on').checked,
        runs_on_weekends: document.getElementById('weekends').checked,
        auto_start_time: document.getElementById('start-time').value,
        auto_stop_time: document.getElementById('close-time').value,
        schedule_timezone: document.getElementById('timezone').value
      };
      const clientId = document.getElementById('client-id').value;
      const clientSecret = document.getElementById('client-secret').value;
      if (clientId || clientSecret) {
        payload.client_id = clientId;
        payload.client_secret = clientSecret;
      }
      try { await request('/api/settings', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)
      });
      settingsDirty = false;
      } catch (error) { alert(error); }
      await refresh();
    }
    bindSettingsDirtyTracking();
    setInterval(refresh, 1000);
    refresh();
  </script>
</body>
</html>"""


class CallbackServer:
    """Separate HTTPS listener for the configured Schwab callback URL."""

    def __init__(self, panel: ControlPanel) -> None:
        self.panel = panel
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self._lock = threading.Lock()
        panel.set_callback_reconfigure(self.restart)

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        panel = self.panel

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                callback = urlsplit(panel.settings.callback_url)
                request = urlsplit(self.path)
                if request.path != callback.path:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                received_url = urlunsplit(("https", callback.netloc, request.path, request.query, ""))
                ok, message = panel.complete_auth_callback(received_url)
                body = (
                    "<h1>Schwab authentication complete</h1>"
                    "<p>The token was saved. The startup page will continue the requested action.</p>"
                    if ok
                    else f"<h1>Schwab authentication failed</h1><pre>{escape(message)}</pre>"
                )
                encoded = body.encode()
                self.send_response(HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, _message_format: str, *args: Any) -> None:
                return

        return Handler

    def start(self) -> None:
        """Start the HTTPS callback listener."""
        with self._lock:
            if self.server is not None:
                return
            _, port, _ = validate_callback_url(self.panel.settings.callback_url)
            token_dir = Path(self.panel.settings.token_path).parent
            certificate_path = token_dir / "ssl" / "callback-cert.pem"
            key_path = token_dir / "ssl" / "callback-key.pem"
            _ensure_ssl_certificate(certificate_path, key_path)

            try:
                server = ThreadingHTTPServer(("0.0.0.0", port), self._handler())  # noqa: S104
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(certificate_path, key_path)
                server.socket = context.wrap_socket(server.socket, server_side=True)
            except OSError as exc:
                message = f"Could not start HTTPS callback listener on port {port}: {exc}"
                self.panel.set_callback_error(message)
                return

            self.server = server
            self.thread = threading.Thread(target=server.serve_forever, name="oauth-callback", daemon=True)
            self.thread.start()
            self.panel.set_callback_error(None)
            self.panel._append_log(f"HTTPS callback listener started on 0.0.0.0:{port}.")  # noqa: SLF001

    def stop(self) -> None:
        """Stop the HTTPS callback listener."""
        with self._lock:
            server = self.server
            self.server = None
            if server is not None:
                server.shutdown()
                server.server_close()
        thread = self.thread
        self.thread = None
        if thread is not None:
            thread.join(timeout=2.0)

    def restart(self) -> None:
        """Restart after the callback URL changes."""
        self.stop()
        self.start()


def run_control_panel(settings: ControlPanelSettings) -> None:
    """Serve the startup page and OAuth callback listener until interrupted."""
    _port(settings.ui_port, "UI port")
    _port(settings.mcp_port, "MCP port")
    parse_close_time(settings.auto_start_time)
    ZoneInfo(settings.schedule_timezone)
    parse_close_time(settings.auto_stop_time)
    ZoneInfo(settings.schedule_timezone)
    validate_callback_url(settings.callback_url)

    panel = ControlPanel(settings)
    callbacks = CallbackServer(panel)
    callbacks.start()
    if settings.always_on:
        panel.start_server()

    class Handler(BaseHTTPRequestHandler):
        def _json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path == "/":
                body = _startup_html().encode()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/status":
                self._json(panel.status())
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path == "/api/server/start":
                ok, message = panel.start_server()
                payload = panel.status()
                payload.update({"ok": ok, "message": message})
                self._json(payload, _start_response_status(ok, payload))
                return
            if path == "/api/server/stop":
                ok, message = panel.stop_server("manual stop from startup page")
                payload = panel.status()
                payload.update({"ok": ok, "message": message})
                self._json(payload)
                return
            if path == "/api/settings":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    payload = json.loads(self.rfile.read(length) or b"{}")
                    if not isinstance(payload, dict):
                        raise ValueError("settings body must be a JSON object")
                    ok, message = panel.save_settings(payload)
                    result = panel.status()
                    result.update({"ok": ok, "message": message})
                    self._json(result)
                except (json.JSONDecodeError, OSError, TypeError, ValueError) as exc:
                    self._json({"ok": False, "message": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def log_message(self, _message_format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer((settings.ui_host, settings.ui_port), Handler)
    try:
        server.serve_forever()
    finally:
        panel.close()
        callbacks.stop()
        server.server_close()


__all__ = [
    "ControlPanel",
    "ControlPanelSettings",
    "DEFAULT_AUTO_START_TIME",
    "DEFAULT_CALLBACK_URL",
    "next_market_close",
    "parse_close_time",
    "run_control_panel",
    "validate_callback_url",
]
