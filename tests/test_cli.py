from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import remora.cli as cli


def test_main_maps_cli_flags_to_env_and_uvicorn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured = {}

    def fake_run(app, *, factory, host, port, log_level, log_config):
        captured.update(
            {
                "app": app,
                "factory": factory,
                "host": host,
                "port": port,
                "log_level": log_level,
                "log_config": log_config,
            }
        )

    tracked_env = [
        "REMORA_CAPTURE_INTERVAL_SECONDS",
        "REMORA_DB_PATH",
        "REMORA_KEEP_SCREENSHOTS",
        "REMORA_CAPTURE_DEBUG_LOGGING",
        "REMORA_ANALYSIS_DEBUG_LOGGING",
    ]
    for key in tracked_env:
        monkeypatch.setenv(key, "")

    monkeypatch.setattr(cli.uvicorn, "run", fake_run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "remora",
            "--host",
            "0.0.0.0",
            "--port",
            "9999",
            "--interval",
            "15",
            "--db-path",
            str(tmp_path / "test.db"),
            "--keep-screenshots",
            "--capture-debug",
            "--analysis-debug",
            "--log-level",
            "warning",
        ],
    )

    cli.main()

    assert os.environ["REMORA_CAPTURE_INTERVAL_SECONDS"] == "15"
    assert os.environ["REMORA_DB_PATH"] == str(tmp_path / "test.db")
    assert os.environ["REMORA_KEEP_SCREENSHOTS"] == "true"
    assert os.environ["REMORA_CAPTURE_DEBUG_LOGGING"] == "true"
    assert os.environ["REMORA_ANALYSIS_DEBUG_LOGGING"] == "true"

    assert captured["app"] == "remora.api:create_app"
    assert captured["factory"] is True
    assert captured["host"] == "0.0.0.0"
    assert captured["port"] == 9999
    assert captured["log_level"] == "warning"
    assert captured["log_config"]["loggers"]["remora"] == {
        "handlers": ["default"],
        "level": "INFO",
        "propagate": False,
    }
