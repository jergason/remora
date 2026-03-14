from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="REMORA_", extra="ignore")

    db_path: Path = Field(default_factory=lambda: Path.home() / ".remora" / "remora.db")
    screenshot_dir: Path = Field(default_factory=lambda: Path.home() / ".remora" / "screenshots")

    capture_interval_seconds: int = 8
    dedupe_window_seconds: int = 25
    min_text_chars: int = 12
    bucket_minutes: int = 15

    keyframe_interval_seconds: int = 60
    keyframe_min_change_ratio: float = 0.18
    delta_min_change_ratio: float = 0.01
    pixel_change_intensity_threshold: int = 24
    delta_grid_rows: int = 6
    delta_grid_cols: int = 8
    delta_tile_change_ratio: float = 0.05
    delta_max_regions: int = 8

    capture_all_displays: bool = True
    keep_screenshots: bool = False
    ocr_lang: str = "eng"
    redact_pii: bool = True
    ignore_apps_csv: str = "1Password,Bitwarden,Keychain Access,LastPass"
    capture_debug_logging: bool = False
    analysis_debug_logging: bool = False

    api_host: str = "127.0.0.1"
    api_port: int = 4477

    @property
    def ignore_apps(self) -> set[str]:
        return {part.strip() for part in self.ignore_apps_csv.split(",") if part.strip()}
