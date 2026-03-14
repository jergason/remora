from __future__ import annotations

from pathlib import Path

import pytest
from remora.config import Settings


def test_ignore_apps_parses_csv_into_trimmed_set() -> None:
    settings = Settings(ignore_apps_csv=" Slack, , Cursor ,Slack ")
    assert settings.ignore_apps == {"Slack", "Cursor"}


def test_settings_reads_env_prefixed_values(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_path = tmp_path / "from-env.db"
    monkeypatch.setenv("REMORA_DB_PATH", str(db_path))
    monkeypatch.setenv("REMORA_CAPTURE_INTERVAL_SECONDS", "19")

    settings = Settings()

    assert settings.db_path == db_path
    assert settings.capture_interval_seconds == 19
