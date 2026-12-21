"""Core inspection loop and safe scheduling guard for Sub2API accounts."""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.client import AccountInfo, Sub2APIClient
from app.config import Config
from app.probes import generate_probe, score_response

logger = logging.getLogger("sub2api-guard")

GUARD_TAG_RE = re.compile(r"\n?\[sub2api-guard\][^\n]*$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def merge_guard_note(existing_notes: str, message: str) -> str:
    """Keep user's original notes intact and only replace the trailing guard line."""
    base = GUARD_TAG_RE.sub("", existing_notes or "").rstrip()
    tag_line = f"[sub2api-guard] {message}"
    if not base:
        return tag_line
    return f"{base}\n{tag_line}"


class StateStore:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.data: dict[str, Any] = {
            "round_robin_index": 0,
            "accounts": {},
        }
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data.setdefault("round_robin_index", 0)
                self.data.setdefault("accounts", {})
                self.data.update(raw)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to load state file %s: %s", self.path, exc)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def account_state(self, account_id: int) -> dict[str, Any]:
        key = str(account_id)
        accounts = self.data.setdefault("accounts", {})
        if key not in accounts:
            accounts[key] = {
                "fail_streak": 0,
                "last_test_ts": 0.0,
                "last_score": None,
                "last_latency": None,
                "last_result": "",
                "paused_by_guard": False,
                "pause_reason": "",
                "paused_at": "",
            }
        return accounts[key]


class AccountGuard:
    def __init__(self, config: Config, client: Sub2APIClient, state: StateStore) -> None:
        self.config = config
        self.client = client
        self.state = state

    def list_target_accounts(self) -> list[AccountInfo]:
        all_accounts = self.client.list_accounts()
        result: list[AccountInfo] = []
        for acc in all_accounts:
            if self.config.target_account_ids and acc.id not in self.config.target_account_ids:
                continue
            if self.config.target_platforms and acc.platform not in self.config.target_platforms:
                continue
            result.append(acc)
        return result

    def _active_count(self, accounts: list[AccountInfo]) -> int:
        return sum(1 for acc in accounts if acc.schedulable and acc.status == "active")

    def _pause_account(self, acc: AccountInfo, reason: str, all_accounts: list[AccountInfo], force: bool = False) -> bool:
        st = self.state.account_state(acc.id)
        active_now = self._active_count(all_accounts)

        if not force and acc.schedulable and active_now <= self.config.min_active_accounts:
            logger.warning(
                "Skip pausing account %s (%s): active=%d <= min_active_accounts=%d | reason=%s",
                acc.id,
                acc.name,
                active_now,
                self.config.min_active_accounts,
                reason,
            )
            return False

        now = _now_iso()
        note_msg = f"{now} 已暂停调度：{reason}"
        if self.config.dry_run:
            logger.info("[DRY_RUN] Would pause account %s (%s) | %s", acc.id, acc.name, note_msg)
            st["paused_by_guard"] = False
            st["pause_reason"] = reason
            return True

        self.client.set_schedulable(acc.id, False)
        if self.config.update_account_notes:
            try:
                updated_note = merge_guard_note(acc.notes, note_msg)
                self.client.update_notes(acc.id, updated_note)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to update note for account %s: %s", acc.id, exc)

        st["paused_by_guard"] = True
        st["pause_reason"] = reason
        st["paused_at"] = now
        self.state.save()
        logger.warning("Paused account %s (%s) | %s", acc.id, acc.name, reason)
        return True

    def _resume_account(self, acc: AccountInfo, detail: str) -> None:
        st = self.state.account_state(acc.id)
        now = _now_iso()
        note_msg = f"{now} 复测恢复：{detail}"
        if self.config.dry_run:
            logger.info("[DRY_RUN] Would resume account %s (%s) | %s", acc.id, acc.name, note_msg)
            return

        self.client.set_schedulable(acc.id, True)
        if self.config.update_account_notes:
            try:
                updated_note = merge_guard_note(acc.notes, note_msg)
                self.client.update_notes(acc.id, updated_note)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to update note for account %s: %s", acc.id, exc)

        st["paused_by_guard"] = False
        st["pause_reason"] = ""
        st["fail_streak"] = 0
        self.state.save()
        logger.info("Resumed account %s (%s) | %s", acc.id, acc.name, detail)

    def scan_status_only(self) -> None:
        """Zero-token scan of account runtime status and rate-limit flags."""
        accounts = self.list_target_accounts()
        for acc in accounts:
            if not acc.schedulable:
                continue
            if acc.rate_limit_reset_at or acc.temp_unschedulable_until:
                reason = "检测到上游限流或临时停用标记"
                logger.warning("Account %s (%s) flagged by runtime status: %s", acc.id, acc.name, reason)
                self._pause_account(acc, reason, accounts)
            elif acc.status not in {"active", ""}:
                reason = f"账号状态异常（{acc.status}）"
                logger.warning("Account %s (%s) abnormal status: %s", acc.id, acc.name, acc.status)
                self._pause_account(acc, reason, accounts)

    def run_single_probe(self, acc: AccountInfo, all_accounts: list[AccountInfo], now_ts: float, seed: int | None = None) -> dict[str, Any]:
        st = self.state.account_state(acc.id)
        probe = generate_probe(seed=seed)
        res = self.client.test_account(
            account_id=acc.id,
            prompt=probe.prompt,
            model_id=self.config.test_model_id,
            timeout=self.config.test_timeout_seconds,
        )

        st["last_test_ts"] = now_ts
        st["last_latency"] = res.elapsed_seconds

        failure_reason = ""
        score_val: int | None = None

        if not res.ok:
            if res.rate_limited:
                failure_reason = f"上游限流/过载（耗时 {res.elapsed_seconds}s）"
            else:
                short_err = (res.error or "测试失败").replace("\n", " ")[:80]
                failure_reason = f"测试请求失败：{short_err}"
        else:
            scored = score_response(res.text, probe.expected)
            score_val = scored.score
            st["last_score"] = score_val
            if score_val < self.config.iq_pass_score:
                failed = ",".join(scored.failed_items)
                failure_reason = f"测智商未达标（得分 {score_val}，未过项：{failed}，耗时 {res.elapsed_seconds}s）"
            elif res.elapsed_seconds > self.config.slow_threshold_seconds:
                failure_reason = f"响应明显降速（耗时 {res.elapsed_seconds}s > {self.config.slow_threshold_seconds}s，得分 {score_val}）"

        if failure_reason:
            st["fail_streak"] = int(st.get("fail_streak") or 0) + 1
            st["last_result"] = failure_reason
            logger.warning(
                "Probe FAILED for account %s (%s) [streak=%d/%d]: %s",
                acc.id,
                acc.name,
                st["fail_streak"],
                self.config.fail_streak_to_pause,
                failure_reason,
            )

            # Important safeguard: Sub2API's `/test` handler calls RecoverAccountAfterSuccessfulTest
            # whenever transport succeeds. If the account was ALREADY paused by guard, or has reached
            # the failure streak threshold, enforce schedulable=false immediately.
            already_paused_by_guard = bool(st.get("paused_by_guard")) and not acc.schedulable
            if res.rate_limited or st["fail_streak"] >= self.config.fail_streak_to_pause:
                self._pause_account(acc, failure_reason, all_accounts)
            elif already_paused_by_guard and res.ok:
                self._pause_account(acc, f"复测仍未恢复：{failure_reason}", all_accounts, force=True)
        else:
            st["fail_streak"] = 0
            detail = f"得分 {score_val}，耗时 {res.elapsed_seconds}s"
            st["last_result"] = f"通过（{detail}）"
            logger.info("Probe PASSED for account %s (%s): %s", acc.id, acc.name, detail)
            if bool(st.get("paused_by_guard")) and self.config.auto_recover:
                self._resume_account(acc, detail)

        self.state.save()
        return {
            "account_id": acc.id,
            "name": acc.name,
            "ok": failure_reason == "",
            "score": score_val,
            "latency_seconds": res.elapsed_seconds,
            "reason": failure_reason,
            "fail_streak": st["fail_streak"],
        }

    def pick_next_account(self, accounts: list[AccountInfo], now_ts: float) -> AccountInfo | None:
        if not accounts:
            return None

        # Priority 1: accounts paused by guard when auto-recover is enabled and cooldown passed
        if self.config.auto_recover:
            for acc in accounts:
                st = self.state.account_state(acc.id)
                if st.get("paused_by_guard") and (now_ts - float(st.get("last_test_ts") or 0.0)) >= self.config.recover_interval_seconds:
                    return acc

        # Priority 2: round-robin among currently schedulable accounts
        schedulable = [acc for acc in accounts if acc.schedulable]
        if not schedulable:
            return None

        idx = int(self.state.data.get("round_robin_index") or 0) % len(schedulable)
        chosen = schedulable[idx]
        self.state.data["round_robin_index"] = (idx + 1) % len(schedulable)
        return chosen

    def run_next_round_robin_probe(self, now_ts: float) -> dict[str, Any] | None:
        accounts = self.list_target_accounts()
        chosen = self.pick_next_account(accounts, now_ts)
        if chosen is None:
            logger.info("No eligible account to probe right now.")
            return None
        return self.run_single_probe(chosen, accounts, now_ts)
