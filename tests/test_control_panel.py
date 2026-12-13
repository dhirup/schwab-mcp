from __future__ import annotations

import io
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest

from schwab_mcp import cli, control_panel as control, tokens


@pytest.fixture
def panel(tmp_path: Path):
    settings = control.ControlPanelSettings(token_path=str(tmp_path / "token.yaml"))
    instance = control.ControlPanel(settings)
    yield instance
    instance.close()


def test_control_panel_default_ui_port():
    assert control.ControlPanelSettings().ui_port == 8888


def test_parse_close_time_accepts_valid_time():
    parsed = control.parse_close_time("16:05")

    assert parsed.hour == 16
    assert parsed.minute == 5


def test_control_panel_default_start_time():
    assert control.ControlPanelSettings().auto_start_time == "09:30"


@pytest.mark.parametrize("value", ["", "4pm", "24:00", "16:60", "16-00"])
def test_parse_close_time_rejects_invalid_time(value: str):
    with pytest.raises(ValueError):
        control.parse_close_time(value)


def test_validate_callback_url_accepts_local_https_callback():
    assert control.validate_callback_url("https://127.0.0.1:8443/callback") == (
        "127.0.0.1",
        8443,
        "/callback",
    )


@pytest.mark.parametrize(
    "value",
    [
        "http://127.0.0.1:8443/callback",
        "https://example.com:8443/callback",
        "https://127.0.0.1:8443/callback?x=1",
    ],
)
def test_validate_callback_url_rejects_nonlocal_or_insecure_callback(value: str):
    with pytest.raises(ValueError):
        control.validate_callback_url(value)


def test_next_market_close_advances_to_next_day():
    friday_after_close = datetime(2026, 11, 13, 21, 30, tzinfo=UTC)

    result = control.next_market_close(
        friday_after_close,
        control.parse_close_time("16:00"),
        "America/New_York",
    )

    assert result.weekday() == 5
    assert result.date().isoformat() == "2026-11-14"


def test_next_market_close_skips_to_monday_when_weekends_disabled():
    friday_after_close = datetime(2026, 11, 13, 21, 30, tzinfo=UTC)

    result = control.next_market_close(
        friday_after_close,
        control.parse_close_time("16:00"),
        "America/New_York",
        runs_on_weekends=False,
    )

    assert result.weekday() == 0
    assert result.date().isoformat() == "2026-11-16"


class FakeProcess:
    def __init__(self) -> None:
        self.pid = 1234
        self.returncode: int | None = None
        self.stdout = io.StringIO("server started\n")
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def wait(self, timeout: float) -> int:
        return self.returncode or 0


def test_start_server_launches_http_child_and_captures_logs(monkeypatch, panel: control.ControlPanel):
    captured: dict[str, Any] = {}
    process = FakeProcess()

    monkeypatch.setattr(panel, "_validate_token", lambda: True)

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["env"] = kwargs["env"]
        return process

    monkeypatch.setattr(control.subprocess, "Popen", fake_popen)

    started, _ = panel.start_server()
    if panel._process_output_thread is not None:
        panel._process_output_thread.join(timeout=1)

    assert started is True
    assert captured["command"][:4] == [
        control.sys.executable,
        "-m",
        "schwab_mcp.cli",
        "server",
    ]
    assert "--http" in captured["command"]
    assert captured["env"]["SCHWAB_CALLBACK_URL"] == control.DEFAULT_CALLBACK_URL
    assert any("server started" in line for line in panel.status()["logs"])


def test_start_server_requests_auth_when_token_is_unavailable(monkeypatch, panel: control.ControlPanel):
    monkeypatch.setattr(panel, "_validate_token", lambda: False)
    panel._auth_reason = "Token expired."
    panel._auth_url = "https://api.schwabapi.com/authorize"

    started, message = panel.start_server()

    assert started is False
    assert message == "Token expired."
    assert panel._restart_after_auth is True


def test_start_response_accepts_authentication_as_successful_pending_action():
    payload = {"auth_url": "https://api.schwabapi.com/authorize"}

    assert control._start_response_status(False, payload) is HTTPStatus.ACCEPTED


def test_start_page_preopens_auth_tab_during_user_click():
    html = control._startup_html()

    assert "window.open('about:blank', '_blank')" in html
    assert "authWindow.location.replace(state.auth_url)" in html
    assert "Authenticate with Schwab" in html
    assert "Copy logs" in html
    assert "Download logs" in html
    assert "MCP server runs all the time" in html
    assert "Run on weekends" in html
    assert "<select id=\"timezone\">" in html
    assert "EST/EDT (America/New_York)" in html
    assert "CST/CDT (America/Chicago)" in html
    assert "MST/MDT (America/Denver)" in html
    assert "PST/PDT (America/Los_Angeles)" in html
    assert "AKST/AKDT (America/Anchorage)" in html
    assert "HST (Pacific/Honolulu)" in html
    assert "settingsDirty = false" in html
    assert "bindSettingsDirtyTracking()" in html
    assert "document.getElementById('start-btn').disabled = authFailed" in html
    assert "document.getElementById('stop-btn').disabled = authFailed" in html
    assert "document.getElementById('auth-btn').disabled = !authFailed" in html


def test_stop_server_terminates_managed_child(monkeypatch, panel: control.ControlPanel):
    process = FakeProcess()
    panel._process = process  # type: ignore[assignment]

    stopped, _ = panel.stop_server("manual test")

    assert stopped is True
    assert process.terminated is True
    assert panel.status()["running"] is False


def test_callback_exchange_saves_token_and_optionally_restarts(monkeypatch, panel: control.ControlPanel):
    captured: dict[str, Any] = {}
    panel._auth_context = object()
    panel._restart_after_auth = True
    monkeypatch.setattr(
        panel,
        "_credentials",
        lambda: tokens.Credentials(client_id="client", client_secret="secret"),
    )

    def fake_exchange(
        client_id: str,
        client_secret: str,
        auth_context: Any,
        received_url: str,
        token_writer: Any,
        **kwargs: Any,
    ) -> None:
        captured.update(
            client_id=client_id,
            client_secret=client_secret,
            auth_context=auth_context,
            received_url=received_url,
            token_writer=token_writer,
            kwargs=kwargs,
        )

    monkeypatch.setattr(control.schwab_auth, "client_from_received_url", fake_exchange)
    monkeypatch.setattr(panel, "start_server", lambda: (True, "MCP server started."))

    ok, _ = panel.complete_auth_callback("https://127.0.0.1:8443/callback?code=abc&state=xyz")

    assert ok is True
    assert captured["received_url"].endswith("code=abc&state=xyz")
    assert captured["kwargs"]["asyncio"] is True
    assert panel._auth_context is None


def test_save_settings_updates_callback_and_daily_stop(monkeypatch, panel: control.ControlPanel, tmp_path: Path):
    reconfigured = False

    def mark_reconfigured() -> None:
        nonlocal reconfigured
        assert panel.settings.callback_url == "https://localhost:9443/oauth/callback"
        reconfigured = True

    monkeypatch.setattr(panel, "_callback_port_change", mark_reconfigured)

    ok, _ = panel.save_settings(
        {
            "mcp_port": 9000,
            "callback_url": "https://localhost:9443/oauth/callback",
            "always_on": False,
            "runs_on_weekends": False,
            "auto_start_time": "09:15",
            "schedule_timezone": "America/Chicago",
            "auto_stop_time": "15:30",
        }
    )

    assert ok is True
    assert panel.settings.mcp_port == 9000
    assert panel.settings.always_on is False
    assert panel.settings.runs_on_weekends is False
    assert panel.settings.auto_start_time == "09:15"
    assert panel.settings.schedule_timezone == "America/Chicago"
    assert panel.settings.auto_stop_time == "15:30"
    assert reconfigured is True
    persisted_path = Path(panel.settings.token_path).parent / "control-panel-settings.json"
    saved = persisted_path.read_text(encoding="utf-8")
    assert '"always_on": false' in saved
    assert '"schedule_timezone": "America/Chicago"' in saved


def test_load_runtime_settings_overrides_startup_defaults(tmp_path: Path):
    settings = control.ControlPanelSettings(token_path=str(tmp_path / "token.yaml"))
    persisted_path = Path(settings.token_path).parent / "control-panel-settings.json"
    persisted_path.write_text(
        (
            '{\n'
            '  "always_on": false,\n'
            '  "auto_start_time": "09:35",\n'
            '  "auto_stop_time": "15:45",\n'
            '  "callback_url": "https://127.0.0.1:9443/callback",\n'
            '  "mcp_host": "127.0.0.1",\n'
            '  "mcp_port": 9001,\n'
            '  "runs_on_weekends": false,\n'
            '  "schedule_timezone": "America/Chicago"\n'
            '}\n'
        ),
        encoding="utf-8",
    )

    control._load_runtime_settings(settings)

    assert settings.always_on is False
    assert settings.auto_start_time == "09:35"
    assert settings.auto_stop_time == "15:45"
    assert settings.callback_url == "https://127.0.0.1:9443/callback"
    assert settings.mcp_host == "127.0.0.1"
    assert settings.mcp_port == 9001
    assert settings.runs_on_weekends is False
    assert settings.schedule_timezone == "America/Chicago"


def test_load_runtime_settings_rejects_non_object_payload(tmp_path: Path):
    settings = control.ControlPanelSettings(token_path=str(tmp_path / "token.yaml"))
    persisted_path = Path(settings.token_path).parent / "control-panel-settings.json"
    persisted_path.write_text("[]\n", encoding="utf-8")

    with pytest.raises(ValueError, match="must contain a JSON object"):
        control._load_runtime_settings(settings)


def test_supervisor_auto_start_uses_daily_start_schedule(monkeypatch, panel: control.ControlPanel):
    panel.settings.always_on = False
    panel.settings.auto_start_time = "00:00"
    panel.settings.schedule_timezone = "UTC"
    panel.settings.runs_on_weekends = True

    calls: list[None] = []

    def fake_start() -> tuple[bool, str]:
        calls.append(None)
        return True, "started"

    monkeypatch.setattr(panel, "start_server", fake_start)

    panel._supervise_once()
    panel._supervise_once()

    assert len(calls) == 1


def test_always_on_mode_disables_scheduling(monkeypatch, panel: control.ControlPanel):
    panel.settings.always_on = True
    panel.settings.auto_start_time = "00:00"
    panel.settings.auto_stop_time = "00:00"

    calls: list[None] = []

    def fake_start() -> tuple[bool, str]:
        calls.append(None)
        return True, "started"

    monkeypatch.setattr(panel, "start_server", fake_start)

    panel._supervise_once()

    assert not calls
    status = panel.status()
    assert status["next_auto_start"] is None
    assert status["next_auto_stop"] is None


def test_supervisor_skips_weekend_when_disabled(monkeypatch, panel: control.ControlPanel):
    class FakeSaturdayDateTime(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            value = cls(2026, 11, 14, 12, 0)
            return value if tz is None else value.replace(tzinfo=tz)

    panel.settings.always_on = False
    panel.settings.runs_on_weekends = False
    panel.settings.auto_start_time = "00:00"
    panel.settings.schedule_timezone = "UTC"
    monkeypatch.setattr(control, "datetime", FakeSaturdayDateTime)

    calls: list[None] = []

    def fake_start() -> tuple[bool, str]:
        calls.append(None)
        return True, "started"

    monkeypatch.setattr(panel, "start_server", fake_start)

    panel._supervise_once()

    assert not calls


def test_control_panel_cli_passes_configured_defaults(monkeypatch, cli_runner):
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        control,
        "run_control_panel",
        lambda settings: captured.setdefault("settings", settings),
    )
    monkeypatch.setattr(
        cli,
        "run_control_panel",
        lambda settings: captured.setdefault("settings", settings),
    )

    result = cli_runner.invoke(
        cli.cli,
        [
            "control-panel",
            "--ui-port",
            "8081",
            "--mcp-port",
            "8001",
            "--callback-url",
            "https://127.0.0.1:9443/callback",
            "--scheduled-window",
            "--auto-start-time",
            "09:35",
            "--schedule-timezone",
            "America/Chicago",
            "--auto-stop-time",
            "15:45",
            "--no-run-on-weekends",
        ],
        catch_exceptions=False,
    )

    assert result.exit_code == 0
    settings = captured["settings"]
    assert settings.ui_port == 8081
    assert settings.mcp_port == 8001
    assert settings.callback_url == "https://127.0.0.1:9443/callback"
    assert settings.always_on is False
    assert settings.runs_on_weekends is False
    assert settings.auto_start_time == "09:35"
    assert settings.schedule_timezone == "America/Chicago"
    assert settings.auto_stop_time == "15:45"
