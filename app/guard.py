"""Core inspection loop, upstream ccfingerprint targeted probing, and safe scheduling guard."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.ccfp_runner import CcfpResult, get_ccfp_version, run_ccfp_iq, update_ccfp_repo
from app.client import AccountInfo, GroupInfo, Sub2APIClient
from app.config import Config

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
        self._lock = threading.RLock()
        self.data: dict[str, Any] = {
            "round_robin_index": 0,
            "probe_group_id": None,
            "probe_api_key_id": None,
            "probe_api_key": "",
            "accounts": {},
        }
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        with self._lock:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self.data.setdefault("round_robin_index", 0)
                    self.data.setdefault("accounts", {})
                    self.data.update(raw)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to load state file %s: %s", self.path, exc)

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    def account_state(self, account_id: int) -> dict[str, Any]:
        with self._lock:
            key = str(account_id)
            accounts = self.data.setdefault("accounts", {})
            if key not in accounts:
                accounts[key] = {
                    "fail_streak": 0,
                    "last_test_ts": 0.0,
                    "last_tested_at": "",
                    "last_score": None,
                    "last_latency": None,
                    "last_verdict": "",
                    "last_result": "",
                    "paused_by_guard": False,
                    "pause_reason": "",
                    "paused_at": "",
                }
            return accounts[key]


ProbeRunnerFn = Callable[[int, str, str], CcfpResult]


class AccountGuard:
    def __init__(
        self,
        config: Config,
        client: Sub2APIClient,
        state: StateStore,
        probe_runner: ProbeRunnerFn | None = None,
    ) -> None:
        self.config = config
        self.client = client
        self.state = state
        self._probe_runner = probe_runner
        self._probe_lock = threading.Lock()
        self._queue_lock = threading.Lock()
        self._queue: deque[int] = deque()
        self._current_account_id: int | None = None
        self._last_update_msg: str = ""

    def list_groups_map(self) -> dict[int, GroupInfo]:
        return {g.id: g for g in self.client.list_groups()}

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

    def _active_group_accounts(self, accounts: list[AccountInfo], groups_map: dict[int, GroupInfo]) -> list[AccountInfo]:
        probe_gid = self.state.data.get("probe_group_id")
        res: list[AccountInfo] = []
        for acc in accounts:
            if any(gid != probe_gid and groups_map.get(gid) and groups_map[gid].status == "active" for gid in acc.group_ids):
                res.append(acc)
        return res

    def _is_in_active_group(self, acc: AccountInfo, groups_map: dict[int, GroupInfo]) -> bool:
        probe_gid = self.state.data.get("probe_group_id")
        return any(
            gid != probe_gid and groups_map.get(gid) and groups_map[gid].status == "active"
            for gid in acc.group_ids
        )

    def _active_count(self, accounts: list[AccountInfo], groups_map: dict[int, GroupInfo]) -> int:
        return sum(
            1
            for acc in accounts
            if acc.schedulable and acc.status == "active" and self._is_in_active_group(acc, groups_map)
        )

    def ensure_probe_channel(self) -> tuple[int, str]:
        group = self.client.ensure_probe_group(
            name=self.config.probe_group_name,
            platform=self.config.target_platforms[0] if self.config.target_platforms else "openai",
        )
        key_id = self.state.data.get("probe_api_key_id")
        key_val = str(self.state.data.get("probe_api_key") or "")
        if key_id and key_val:
            return group.id, key_val
        key_id, key_val = self.client.ensure_probe_api_key(self.config.probe_api_key_name, group.id)
        self.state.data["probe_group_id"] = group.id
        self.state.data["probe_api_key_id"] = key_id
        self.state.data["probe_api_key"] = key_val
        self.state.save()
        logger.info("Probe channel ready: group=%s (id=%d), key_id=%d", group.name, group.id, key_id)
        return group.id, key_val

    def _pause_account(
        self,
        acc: AccountInfo,
        reason: str,
        all_accounts: list[AccountInfo],
        groups_map: dict[int, GroupInfo],
        force: bool = False,
    ) -> bool:
        st = self.state.account_state(acc.id)
        is_primary = self._is_in_active_group(acc, groups_map)
        active_now = self._active_count(all_accounts, groups_map)

        if not force and is_primary and acc.schedulable and active_now <= self.config.min_active_accounts:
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

    def manual_set_schedulable(self, account_id: int, schedulable: bool) -> None:
        self.client.set_schedulable(account_id, schedulable)
        st = self.state.account_state(account_id)
        now = _now_iso()
        if schedulable:
            st["paused_by_guard"] = False
            st["pause_reason"] = ""
            st["fail_streak"] = 0
            st["last_result"] = f"手动恢复调度（{now}）"
        else:
            st["paused_by_guard"] = False
            st["pause_reason"] = "手动暂停调度"
            st["paused_at"] = now
            st["last_result"] = f"手动暂停调度（{now}）"
        self.state.save()

    def scan_status_only(self) -> None:
        """Zero-token scan of account runtime status and rate-limit flags."""
        groups_map = self.list_groups_map()
        accounts = self.list_target_accounts()
        for acc in accounts:
            if not acc.schedulable or not self._is_in_active_group(acc, groups_map):
                continue
            if acc.rate_limit_reset_at or acc.temp_unschedulable_until:
                reason = "检测到上游限流或临时停用标记"
                logger.warning("Account %s (%s) flagged by runtime status: %s", acc.id, acc.name, reason)
                self._pause_account(acc, reason, accounts, groups_map)
            elif acc.status not in {"active", ""}:
                reason = f"账号状态异常（{acc.status}）"
                logger.warning("Account %s (%s) abnormal status: %s", acc.id, acc.name, acc.status)
                self._pause_account(acc, reason, accounts, groups_map)

    def _run_targeted_ccfp(self, acc: AccountInfo) -> CcfpResult:
        if self._probe_runner is not None:
            return self._probe_runner(acc.id, self.config.test_model_id, "")

        probe_gid, probe_key = self.ensure_probe_channel()
        orig_gids = [gid for gid in acc.group_ids if gid != probe_gid]
        temp_gids = orig_gids + [probe_gid]
        temp_enabled = False

        # Temporarily attach the dedicated probe group so traffic routes 100% to this account
        # through Sub2API's native gateway (keeping the exact bound proxy/IP).
        try:
            self.client.set_group_ids(acc.id, temp_gids)
            if not acc.schedulable:
                self.client.set_schedulable(acc.id, True)
                temp_enabled = True
            return run_ccfp_iq(
                ccfp_dir=self.config.ccfp_dir,
                base_url=self.config.base_url,
                api_key=probe_key,
                model_id=self.config.test_model_id,
                level=self.config.ccfp_level,
                reasoning_effort=self.config.ccfp_reasoning_effort,
                concurrency=self.config.ccfp_concurrency,
                timeout_seconds=self.config.test_timeout_seconds,
            )
        finally:
            try:
                self.client.set_group_ids(acc.id, orig_gids)
            except Exception as exc:  # noqa: BLE001
                logger.error("Failed to restore group_ids for account %s: %s", acc.id, exc)
            if temp_enabled:
                try:
                    self.client.set_schedulable(acc.id, False)
                except Exception as exc:  # noqa: BLE001
                    logger.error("Failed to restore schedulable=false for account %s: %s", acc.id, exc)

    def run_single_probe(
        self,
        acc: AccountInfo,
        all_accounts: list[AccountInfo],
        groups_map: dict[int, GroupInfo],
        now_ts: float,
    ) -> dict[str, Any]:
        with self._probe_lock:
            self._current_account_id = acc.id
            try:
                st = self.state.account_state(acc.id)
                res = self._run_targeted_ccfp(acc)

                st["last_test_ts"] = now_ts
                st["last_tested_at"] = _now_iso()
                st["last_latency"] = res.elapsed_seconds
                st["last_verdict"] = res.verdict
                if res.score is not None:
                    st["last_score"] = res.score

                is_primary = self._is_in_active_group(acc, groups_map)
                failure_reason = ""
                verdict_low = (res.verdict or "").lower()

                if not res.ok:
                    if res.rate_limited:
                        failure_reason = f"上游限流/过载（耗时 {res.elapsed_seconds}s）"
                    else:
                        short_err = (res.error or "测智商失败").replace("\n", " ")[:100]
                        failure_reason = f"测试失败：{short_err}"
                else:
                    if verdict_low in {"downgraded", "downgrade"}:
                        failure_reason = f"疑似降智（得分 {res.score}，判定：{res.verdict}，耗时 {res.elapsed_seconds}s）"
                    elif res.score is not None and res.score < self.config.iq_pass_score:
                        failure_reason = f"测智商未达标（得分 {res.score} < {self.config.iq_pass_score}，耗时 {res.elapsed_seconds}s）"
                    elif res.elapsed_seconds > self.config.slow_threshold_seconds * 4:
                        # quick suite runs 12 tasks sequentially; scale slow threshold
                        failure_reason = f"整体响应明显偏慢（总耗时 {res.elapsed_seconds}s，得分 {res.score}）"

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
                    if is_primary and (res.rate_limited or st["fail_streak"] >= self.config.fail_streak_to_pause):
                        self._pause_account(acc, failure_reason, all_accounts, groups_map)
                else:
                    st["fail_streak"] = 0
                    detail = f"正常 | 得分 {res.score}，总耗时 {res.elapsed_seconds}s"
                    st["last_result"] = detail
                    logger.info("Probe PASSED for account %s (%s): %s", acc.id, acc.name, detail)
                    if is_primary and bool(st.get("paused_by_guard")) and self.config.auto_recover:
                        self._resume_account(acc, detail)

                self.state.save()
                return {
                    "account_id": acc.id,
                    "name": acc.name,
                    "ok": failure_reason == "",
                    "score": res.score,
                    "verdict": res.verdict,
                    "latency_seconds": res.elapsed_seconds,
                    "reason": failure_reason,
                    "fail_streak": st["fail_streak"],
                }
            finally:
                self._current_account_id = None

    def enqueue_probe(self, account_id: int) -> bool:
        with self._queue_lock:
            if account_id == self._current_account_id or account_id in self._queue:
                return False
            self._queue.append(account_id)
            return True

    def enqueue_cooldown_accounts(self) -> int:
        groups_map = self.list_groups_map()
        accounts = self.list_target_accounts()
        added = 0
        for acc in accounts:
            if not self._is_in_active_group(acc, groups_map) or not acc.schedulable:
                if self.enqueue_probe(acc.id):
                    added += 1
        return added

    def process_next_queued_probe(self) -> dict[str, Any] | None:
        with self._queue_lock:
            if not self._queue:
                return None
            account_id = self._queue.popleft()
        groups_map = self.list_groups_map()
        accounts = self.list_target_accounts()
        target = next((a for a in accounts if a.id == account_id), None)
        if target is None:
            return None
        return self.run_single_probe(target, accounts, groups_map, time.time())

    def pick_next_account(
        self,
        accounts: list[AccountInfo],
        groups_map: dict[int, GroupInfo],
        now_ts: float,
    ) -> AccountInfo | None:
        if not accounts:
            return None

        if self.config.auto_recover:
            for acc in accounts:
                st = self.state.account_state(acc.id)
                if st.get("paused_by_guard") and (now_ts - float(st.get("last_test_ts") or 0.0)) >= self.config.recover_interval_seconds:
                    return acc

        candidates = [
            acc
            for acc in self._active_group_accounts(accounts, groups_map)
            if acc.schedulable
        ]
        if not candidates:
            return None

        idx = int(self.state.data.get("round_robin_index") or 0) % len(candidates)
        chosen = candidates[idx]
        self.state.data["round_robin_index"] = (idx + 1) % len(candidates)
        return chosen

    def run_next_round_robin_probe(self, now_ts: float) -> dict[str, Any] | None:
        groups_map = self.list_groups_map()
        accounts = self.list_target_accounts()
        chosen = self.pick_next_account(accounts, groups_map, now_ts)
        if chosen is None:
            logger.info("No eligible account to probe right now.")
            return None
        return self.run_single_probe(chosen, accounts, groups_map, now_ts)

    def refresh_ccfp_repo(self) -> tuple[bool, str]:
        ok, msg = update_ccfp_repo(self.config.ccfp_dir)
        self._last_update_msg = msg
        return ok, msg

    def build_dashboard_snapshot(self) -> dict[str, Any]:
        groups_map = self.list_groups_map()
        accounts = self.list_target_accounts()
        probe_gid = self.state.data.get("probe_group_id")

        with self._queue_lock:
            queued_ids = list(self._queue)
        current_id = self._current_account_id

        primary_rows: list[dict[str, Any]] = []
        cooldown_rows: list[dict[str, Any]] = []
        grouped: dict[int, list[dict[str, Any]]] = {}
        ungrouped_rows: list[dict[str, Any]] = []

        for acc in accounts:
            st = self.state.account_state(acc.id)
            visible_gids = [gid for gid in acc.group_ids if gid != probe_gid and gid in groups_map]
            visible_groups = [groups_map[gid].name for gid in visible_gids]
            row = {
                "id": acc.id,
                "name": acc.name,
                "status": acc.status,
                "schedulable": acc.schedulable,
                "rate_limited": bool(acc.rate_limit_reset_at or acc.temp_unschedulable_until),
                "groups": visible_groups,
                "last_score": st.get("last_score"),
                "last_latency": st.get("last_latency"),
                "last_verdict": st.get("last_verdict") or "",
                "last_result": st.get("last_result") or "",
                "last_tested_at": st.get("last_tested_at") or "",
                "last_test_ts": float(st.get("last_test_ts") or 0.0),
                "fail_streak": int(st.get("fail_streak") or 0),
                "paused_by_guard": bool(st.get("paused_by_guard")),
                "testing": acc.id == current_id,
                "queued": acc.id in queued_ids,
            }
            if self._is_in_active_group(acc, groups_map):
                primary_rows.append(row)
            else:
                cooldown_rows.append(row)

            if not visible_gids:
                ungrouped_rows.append(row)
            else:
                for gid in visible_gids:
                    grouped.setdefault(gid, []).append(row)

        # Build sections sorted by active groups first, then inactive, then ungrouped
        sections: list[dict[str, Any]] = []
        for gid, rows in sorted(
            grouped.items(),
            key=lambda kv: (0 if groups_map[kv[0]].status == "active" else 1, kv[0]),
        ):
            g = groups_map[gid]
            sections.append(
                {
                    "id": gid,
                    "name": g.name,
                    "status": g.status,
                    "accounts": rows,
                }
            )
        if ungrouped_rows:
            sections.append(
                {
                    "id": None,
                    "name": "未分组",
                    "status": "ungrouped",
                    "accounts": ungrouped_rows,
                }
            )

        return {
            "dry_run": self.config.dry_run,
            "model": self.config.test_model_id,
            "ccfp_version": get_ccfp_version(self.config.ccfp_dir),
            "ccfp_level": self.config.ccfp_level,
            "check_interval_seconds": self.config.check_interval_seconds,
            "min_active_accounts": self.config.min_active_accounts,
            "iq_pass_score": self.config.iq_pass_score,
            "auto_recover": self.config.auto_recover,
            "testing_account_id": current_id,
            "queued_ids": queued_ids,
            "last_update_msg": self._last_update_msg,
            "group_sections": sections,
            "primary_accounts": primary_rows,
            "cooldown_accounts": cooldown_rows,
        }
