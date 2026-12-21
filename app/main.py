"""Entrypoint for sub2api-guard."""

from __future__ import annotations

import argparse
import logging
import sys
import time

from app.client import Sub2APIClient
from app.config import Config
from app.guard import AccountGuard, StateStore


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )


def main() -> int:
    _setup_logging()
    parser = argparse.ArgumentParser(description="Sub2API external IQ & health guard")
    parser.add_argument("--once", action="store_true", help="Run one status scan and one probe, then exit")
    parser.add_argument("--account-id", type=int, default=None, help="Probe a specific account ID once and exit")
    parser.add_argument("--dry-run", action="store_true", help="Force dry-run mode (never pause/resume accounts)")
    args = parser.parse_args()

    cfg = Config.from_env()
    if args.dry_run:
        cfg = Config(**{**cfg.__dict__, "dry_run": True})

    if not cfg.admin_api_key and not (cfg.admin_email and cfg.admin_password):
        logging.error(
            "Provide either SUB2API_ADMIN_API_KEY (full-access) or SUB2API_ADMIN_EMAIL + SUB2API_ADMIN_PASSWORD in .env."
        )
        return 2

    client = Sub2APIClient(
        cfg.base_url,
        admin_api_key=cfg.admin_api_key,
        admin_email=cfg.admin_email,
        admin_password=cfg.admin_password,
    )
    state = StateStore(cfg.state_file)
    guard = AccountGuard(cfg, client, state)

    logging.info(
        "sub2api-guard started | base_url=%s | platforms=%s | interval=%ss | dry_run=%s | min_active=%d | auto_recover=%s",
        cfg.base_url,
        ",".join(cfg.target_platforms) or "all",
        cfg.check_interval_seconds,
        cfg.dry_run,
        cfg.min_active_accounts,
        cfg.auto_recover,
    )

    if args.account_id is not None:
        accounts = guard.list_target_accounts()
        target = next((a for a in accounts if a.id == args.account_id), None)
        if target is None:
            all_accounts = client.list_accounts()
            target = next((a for a in all_accounts if a.id == args.account_id), None)
            if target is None:
                logging.error("Account ID %s not found.", args.account_id)
                return 1
            accounts = all_accounts
        guard.run_single_probe(target, accounts, time.time())
        return 0

    if args.once:
        guard.scan_status_only()
        guard.run_next_round_robin_probe(time.time())
        return 0

    last_status_scan = 0.0
    last_probe = 0.0
    while True:
        now_ts = time.time()
        try:
            if now_ts - last_status_scan >= cfg.status_scan_seconds:
                guard.scan_status_only()
                last_status_scan = now_ts
            if now_ts - last_probe >= cfg.check_interval_seconds:
                guard.run_next_round_robin_probe(now_ts)
                last_probe = now_ts
        except Exception as exc:  # noqa: BLE001
            logging.exception("Guard cycle error: %s", exc)
        time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
