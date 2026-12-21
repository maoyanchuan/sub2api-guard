from __future__ import annotations

import os
from dataclasses import dataclass, field


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, minimum: int = 0) -> int:
    if value is None or value.strip() == "":
        return default
    parsed = int(value.strip())
    return max(minimum, parsed)


def _parse_csv(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _parse_int_csv(value: str | None) -> tuple[int, ...]:
    result: list[int] = []
    for item in _parse_csv(value):
        result.append(int(item))
    return tuple(result)


@dataclass(frozen=True)
class Config:
    base_url: str = "http://sub2api:8080"
    admin_api_key: str = ""
    admin_email: str = ""
    admin_password: str = ""
    target_platforms: tuple[str, ...] = ("openai",)
    target_account_ids: tuple[int, ...] = field(default_factory=tuple)
    test_model_id: str = ""
    check_interval_seconds: int = 1800
    status_scan_seconds: int = 120
    test_timeout_seconds: int = 90
    slow_threshold_seconds: int = 60
    iq_pass_score: int = 75
    fail_streak_to_pause: int = 2
    min_active_accounts: int = 2
    auto_recover: bool = False
    recover_interval_seconds: int = 7200
    update_account_notes: bool = True
    dry_run: bool = True
    state_file: str = "/data/state.json"

    @classmethod
    def from_env(cls) -> "Config":
        platforms = tuple(p.lower() for p in _parse_csv(os.getenv("TARGET_PLATFORMS", "openai")))
        return cls(
            base_url=os.getenv("SUB2API_BASE_URL", "http://sub2api:8080").rstrip("/"),
            admin_api_key=os.getenv("SUB2API_ADMIN_API_KEY", "").strip(),
            admin_email=os.getenv("SUB2API_ADMIN_EMAIL", "").strip(),
            admin_password=os.getenv("SUB2API_ADMIN_PASSWORD", "").strip(),
            target_platforms=platforms,
            target_account_ids=_parse_int_csv(os.getenv("TARGET_ACCOUNT_IDS", "")),
            test_model_id=os.getenv("TEST_MODEL_ID", "").strip(),
            check_interval_seconds=_parse_int(os.getenv("CHECK_INTERVAL_SECONDS"), 1800, 30),
            status_scan_seconds=_parse_int(os.getenv("STATUS_SCAN_SECONDS"), 120, 15),
            test_timeout_seconds=_parse_int(os.getenv("TEST_TIMEOUT_SECONDS"), 90, 10),
            slow_threshold_seconds=_parse_int(os.getenv("SLOW_THRESHOLD_SECONDS"), 60, 5),
            iq_pass_score=_parse_int(os.getenv("IQ_PASS_SCORE"), 75, 1),
            fail_streak_to_pause=_parse_int(os.getenv("FAIL_STREAK_TO_PAUSE"), 2, 1),
            min_active_accounts=_parse_int(os.getenv("MIN_ACTIVE_ACCOUNTS"), 2, 0),
            auto_recover=_parse_bool(os.getenv("AUTO_RECOVER"), False),
            recover_interval_seconds=_parse_int(os.getenv("RECOVER_INTERVAL_SECONDS"), 7200, 60),
            update_account_notes=_parse_bool(os.getenv("UPDATE_ACCOUNT_NOTES"), True),
            dry_run=_parse_bool(os.getenv("DRY_RUN"), True),
            state_file=os.getenv("STATE_FILE", "/data/state.json").strip() or "/data/state.json",
        )
