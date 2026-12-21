"""Core inspection loop, upstream ccfingerprint targeted probing, and safe scheduling guard."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.ccfp_runner import CcfpResult, get_ccfp_version, run_ccfp_iq, update_ccfp_repo
from app.client import AccountInfo, GroupInfo, Sub2APIClient
from app.config import Config

logger = logging.getLogger("sub2api-guard")

GUARD_TAG_RE = re.compile(r"\n?\[sub2api-guard\][^\n]*$")
VALID_LEVELS = ("quick", "standard", "full")
VALID_EFFORTS = ("low", "medium", "high", "xhigh")
VALID_DOWNGRADE_ACTIONS = ("pause", "recheck_then_pause")
AUTH_ERROR_KEYWORDS = ("401", "unauthorized", "invalid_api_key", "authentication", "token expired", "认证", "登录失效")
RATE_LIMIT_KEYWORDS = ("限流", "rate limit", "rate_limit", "429", "quota", "overloaded", "过载")
CONCURRENCY_CONFLICT_KEYWORDS = (
    "concurrency",
    "concurrent",
    "并发",
    "no available account",
    "no available accounts",
    "all accounts busy",
    "account is busy",
    "busy_conflict",
)
LEVEL_ZH = {"quick": "轻量", "standard": "标准", "full": "完整"}
EFFORT_ZH = {"low": "低", "medium": "中", "high": "高", "xhigh": "超高"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def merge_guard_note(existing_notes: str, message: str) -> str:
    """Keep user's original notes intact and only replace the trailing guard line."""
    base = GUARD_TAG_RE.sub("", existing_notes or "").rstrip()
    tag_line = f"[sub2api-guard] {message}"
    if not base:
        return tag_line
    return f"{base}\n{tag_line}"


def _group_key(group_id: int | None) -> str:
    return "ungrouped" if group_id is None else str(group_id)


@dataclass(frozen=True)
class ProbeJob:
    account_id: int
    model: str
    level: str
    reasoning_effort: str


def is_account_busy(acc: AccountInfo) -> bool:
    """Return True when the account has reached its configured concurrency limit."""
    return acc.concurrency > 0 and acc.current_concurrency >= acc.concurrency


def classify_health_badge(
    *,
    rate_limited: bool,
    last_score: int | None,
    last_verdict: str,
    last_result: str,
    last_tested_at: str,
    pass_score: int,
) -> dict[str, str]:
    """Return concise Chinese health label and style class for the web UI."""
    if rate_limited:
        return {"label": "限流", "kind": "bad"}
    if not last_tested_at and not last_result:
        return {"label": "未测", "kind": "muted"}
    text = f"{last_verdict} {last_result}".lower()
    if any(k in text for k in ("并发避让", "并发占用", "busy_conflict")):
        return {"label": "并发避让", "kind": "muted"}
    if any(k in text for k in AUTH_ERROR_KEYWORDS):
        return {"label": "认证失效", "kind": "bad"}
    if any(k in text for k in RATE_LIMIT_KEYWORDS):
        return {"label": "限流", "kind": "bad"}
    if any(k in text for k in ("超时", "timeout", "timed out")):
        return {"label": "超时", "kind": "warn"}
    if any(k in text for k in ("已终止", "cancelled", "已手动终止")):
        return {"label": "已终止", "kind": "muted"}
    if any(k in text for k in ("降智", "downgraded", "downgrade", "未达标")):
        return {"label": "降智", "kind": "bad"}
    if any(k in text for k in ("偏慢", "降速")):
        return {"label": "降速", "kind": "warn"}
    if last_score is not None and last_score < pass_score:
        return {"label": "降智", "kind": "bad"}
    if any(k in text for k in ("失败", "error", "出错")):
        return {"label": "报错", "kind": "bad"}
    if last_result.startswith("正常") or (last_score is not None and last_score >= pass_score):
        return {"label": "正常", "kind": "ok"}
    return {"label": "未测", "kind": "muted"}


class StateStore:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self.data: dict[str, Any] = {
            "round_robin_index": 0,
            "probe_group_id": None,
            "probe_api_key_id": None,
            "probe_api_key": "",
            "group_auto_enabled": {},
            "group_rr_index": {},
            "group_last_probe_ts": {},
            "group_settings": {},
            "settings": {},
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
                    self.data.update(raw)
                    self.data.setdefault("round_robin_index", 0)
                    self.data.setdefault("group_auto_enabled", {})
                    self.data.setdefault("group_rr_index", {})
                    self.data.setdefault("group_last_probe_ts", {})
                    self.data.setdefault("group_settings", {})
                    self.data.setdefault("settings", {})
                    self.data.setdefault("accounts", {})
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
                    "last_level": "",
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
        self._queue: deque[ProbeJob] = deque()
        self._current_account_id: int | None = None
        self._current_started_ts: float = 0.0
        self._current_cancel_event: threading.Event | None = None
        self._last_update_msg: str = ""

    def effective_settings(self) -> dict[str, Any]:
        saved = self.state.data.get("settings") or {}
        level = str(saved.get("ccfp_level") or self.config.ccfp_level)
        if level not in VALID_LEVELS:
            level = "quick"
        effort = str(saved.get("ccfp_reasoning_effort") or self.config.ccfp_reasoning_effort)
        if effort not in VALID_EFFORTS:
            effort = "high"
        downgrade_action = str(saved.get("downgrade_action") or self.config.downgrade_action)
        if downgrade_action not in VALID_DOWNGRADE_ACTIONS:
            downgrade_action = "pause"
        return {
            "dry_run": bool(saved["dry_run"]) if "dry_run" in saved else self.config.dry_run,
            "auto_recover": bool(saved["auto_recover"]) if "auto_recover" in saved else self.config.auto_recover,
            "recover_cooldown_hours": float(saved.get("recover_cooldown_hours", round(self.config.recover_interval_seconds / 3600, 2))),
            "check_interval_minutes": int(saved.get("check_interval_minutes", max(1, round(self.config.check_interval_seconds / 60)))),
            "iq_pass_score": int(saved.get("iq_pass_score", self.config.iq_pass_score)),
            "downgrade_action": downgrade_action,
            "fail_streak_to_pause": int(saved.get("fail_streak_to_pause", self.config.fail_streak_to_pause)),
            "min_active_accounts": int(saved.get("min_active_accounts", self.config.min_active_accounts)),
            "model": str(saved.get("model") or self.config.test_model_id).strip() or self.config.test_model_id,
            "ccfp_level": level,
            "ccfp_reasoning_effort": effort,
        }

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        saved = self.state.data.setdefault("settings", {})
        if "dry_run" in patch:
            saved["dry_run"] = bool(patch["dry_run"])
        if "auto_recover" in patch:
            saved["auto_recover"] = bool(patch["auto_recover"])
        if "recover_cooldown_hours" in patch:
            hours = max(0.5, min(168.0, float(patch["recover_cooldown_hours"])))
            saved["recover_cooldown_hours"] = round(hours, 2)
        if "check_interval_minutes" in patch:
            mins = max(5, min(1440, int(patch["check_interval_minutes"])))
            saved["check_interval_minutes"] = mins
        if "iq_pass_score" in patch:
            saved["iq_pass_score"] = max(1, min(100, int(patch["iq_pass_score"])))
        if "downgrade_action" in patch and str(patch["downgrade_action"]) in VALID_DOWNGRADE_ACTIONS:
            saved["downgrade_action"] = str(patch["downgrade_action"])
        if "fail_streak_to_pause" in patch:
            saved["fail_streak_to_pause"] = max(1, min(10, int(patch["fail_streak_to_pause"])))
        if "min_active_accounts" in patch:
            saved["min_active_accounts"] = max(0, min(50, int(patch["min_active_accounts"])))
        if "model" in patch and str(patch["model"]).strip():
            saved["model"] = str(patch["model"]).strip()
        if "ccfp_level" in patch and str(patch["ccfp_level"]) in VALID_LEVELS:
            saved["ccfp_level"] = str(patch["ccfp_level"])
        if "ccfp_reasoning_effort" in patch and str(patch["ccfp_reasoning_effort"]) in VALID_EFFORTS:
            saved["ccfp_reasoning_effort"] = str(patch["ccfp_reasoning_effort"])
        self.state.save()
        return self.effective_settings()

    def effective_group_settings(self, group_id: int | None) -> dict[str, Any]:
        global_s = self.effective_settings()
        all_gs = self.state.data.get("group_settings") or {}
        raw = all_gs.get(_group_key(group_id)) or {}
        level = str(raw.get("level") or global_s["ccfp_level"])
        if level not in VALID_LEVELS:
            level = global_s["ccfp_level"]
        effort = str(raw.get("reasoning_effort") or global_s["ccfp_reasoning_effort"])
        if effort not in VALID_EFFORTS:
            effort = global_s["ccfp_reasoning_effort"]
        model = str(raw.get("model") or global_s["model"]).strip() or global_s["model"]
        interval_min = int(raw.get("interval_minutes") or global_s["check_interval_minutes"])
        return {
            "interval_minutes": max(5, min(1440, interval_min)),
            "model": model,
            "level": level,
            "reasoning_effort": effort,
            "customized": bool(raw),
        }

    def update_group_settings(self, group_id: int | None, patch: dict[str, Any]) -> dict[str, Any]:
        all_gs = self.state.data.setdefault("group_settings", {})
        cur = dict(all_gs.get(_group_key(group_id)) or {})
        if "interval_minutes" in patch:
            cur["interval_minutes"] = max(5, min(1440, int(patch["interval_minutes"])))
        if "model" in patch and str(patch["model"]).strip():
            cur["model"] = str(patch["model"]).strip()
        if "level" in patch and str(patch["level"]) in VALID_LEVELS:
            cur["level"] = str(patch["level"])
        if "reasoning_effort" in patch and str(patch["reasoning_effort"]) in VALID_EFFORTS:
            cur["reasoning_effort"] = str(patch["reasoning_effort"])
        all_gs[_group_key(group_id)] = cur
        self.state.save()
        return self.effective_group_settings(group_id)

    def available_models(self) -> list[str]:
        models: list[str] = []
        default_m = self.effective_settings()["model"]
        for m in (default_m, "gpt-6.3-astra", "gpt-5.4", "gpt-5.3-codex", "gpt-5.2-codex", "gpt-5.2", "gpt-5"):
            if m and m not in models:
                models.append(m)
        return models

    def is_group_auto_enabled(self, group_id: int | None) -> bool:
        mapping = self.state.data.get("group_auto_enabled") or {}
        return bool(mapping.get(_group_key(group_id), False))

    def set_group_auto_enabled(self, group_id: int | None, enabled: bool) -> None:
        mapping = self.state.data.setdefault("group_auto_enabled", {})
        mapping[_group_key(group_id)] = bool(enabled)
        self.state.save()
        logger.info("Group %s auto-test set to %s", _group_key(group_id), bool(enabled))

    def any_group_auto_enabled(self) -> bool:
        mapping = self.state.data.get("group_auto_enabled") or {}
        return any(bool(v) for v in mapping.values())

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

    def _accounts_in_section(
        self,
        accounts: list[AccountInfo],
        groups_map: dict[int, GroupInfo],
        group_id: int | None,
    ) -> list[AccountInfo]:
        probe_gid = self.state.data.get("probe_group_id")
        if group_id is None:
            return [
                acc
                for acc in accounts
                if not any(gid != probe_gid and gid in groups_map for gid in acc.group_ids)
            ]
        return [acc for acc in accounts if group_id in acc.group_ids]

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
        settings = self.effective_settings()
        st = self.state.account_state(acc.id)
        is_primary = self._is_in_active_group(acc, groups_map)
        active_now = self._active_count(all_accounts, groups_map)

        if not force and is_primary and acc.schedulable and active_now <= settings["min_active_accounts"]:
            logger.warning(
                "Skip pausing account %s (%s): active=%d <= min_active_accounts=%d | reason=%s",
                acc.id,
                acc.name,
                active_now,
                settings["min_active_accounts"],
                reason,
            )
            return False

        now = _now_iso()
        note_msg = f"{now} 已暂停调度：{reason}"
        if settings["dry_run"]:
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
        settings = self.effective_settings()
        st = self.state.account_state(acc.id)
        now = _now_iso()
        note_msg = f"{now} 复测恢复：{detail}"
        if settings["dry_run"]:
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
        """Zero-token scan of account runtime status and rate-limit flags.

        Only runs when at least one group auto-test has been started manually.
        """
        if not self.any_group_auto_enabled():
            return
        groups_map = self.list_groups_map()
        accounts = self.list_target_accounts()
        for acc in accounts:
            if not acc.schedulable or not self._is_in_active_group(acc, groups_map):
                continue
            if not any(self.is_group_auto_enabled(gid) for gid in acc.group_ids):
                continue
            if acc.rate_limit_reset_at or acc.temp_unschedulable_until:
                reason = "检测到上游限流或临时停用标记"
                logger.warning("Account %s (%s) flagged by runtime status: %s", acc.id, acc.name, reason)
                self._pause_account(acc, reason, accounts, groups_map)
            elif acc.status not in {"active", ""}:
                reason = f"账号状态异常（{acc.status}）"
                logger.warning("Account %s (%s) abnormal status: %s", acc.id, acc.name, acc.status)
                self._pause_account(acc, reason, accounts, groups_map)

    def _run_targeted_ccfp(
        self,
        acc: AccountInfo,
        model_id: str,
        level: str,
        reasoning_effort: str,
        cancel_event: threading.Event | None = None,
    ) -> CcfpResult:
        if self._probe_runner is not None:
            return self._probe_runner(acc.id, model_id, level)

        probe_gid, probe_key = self.ensure_probe_channel()
        orig_gids = [gid for gid in acc.group_ids if gid != probe_gid]
        temp_gids = orig_gids + [probe_gid]
        temp_enabled = False

        try:
            self.client.set_group_ids(acc.id, temp_gids)
            if not acc.schedulable:
                self.client.set_schedulable(acc.id, True)
                temp_enabled = True
            return run_ccfp_iq(
                ccfp_dir=self.config.ccfp_dir,
                base_url=self.config.base_url,
                api_key=probe_key,
                model_id=model_id,
                level=level,
                reasoning_effort=reasoning_effort,
                concurrency=self.config.ccfp_concurrency,
                timeout_seconds=self.config.test_timeout_seconds,
                cancel_event=cancel_event,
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

    def cancel_probe(self, account_id: int) -> str:
        """Cancel a running probe or remove an account from the pending queue."""
        if self._current_account_id == account_id and self._current_cancel_event is not None:
            self._current_cancel_event.set()
            return "cancelling"
        with self._queue_lock:
            before = len(self._queue)
            self._queue = deque(j for j in self._queue if j.account_id != account_id)
            if len(self._queue) < before:
                return "dequeued"
        return "not_found"

    def _fetch_live_account(self, account_id: int) -> AccountInfo | None:
        getter = getattr(self.client, "get_account", None)
        if callable(getter):
            try:
                return getter(account_id)
            except Exception:  # noqa: BLE001
                pass
        try:
            for acc in self.list_target_accounts():
                if acc.id == account_id:
                    return acc
        except Exception:  # noqa: BLE001
            return None
        return None

    def _is_concurrency_conflict(self, acc: AccountInfo, res: CcfpResult) -> bool:
        if res.ok:
            return False
        err_text = f"{res.verdict or ''} {res.error or ''}".lower()
        if any(k in err_text for k in CONCURRENCY_CONFLICT_KEYWORDS):
            return True
        if res.rate_limited or any(k in err_text for k in ("overloaded", "capacity", "503", "过载")):
            live = self._fetch_live_account(acc.id)
            if live is not None and is_account_busy(live):
                return True
        return False

    def run_single_probe(
        self,
        acc: AccountInfo,
        all_accounts: list[AccountInfo],
        groups_map: dict[int, GroupInfo],
        now_ts: float,
        model: str | None = None,
        level: str | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        settings = self.effective_settings()
        use_model = (model or "").strip() or settings["model"]
        use_level = level if level in VALID_LEVELS else settings["ccfp_level"]
        use_effort = reasoning_effort if reasoning_effort in VALID_EFFORTS else settings["ccfp_reasoning_effort"]

        cancel_event = threading.Event()
        with self._probe_lock:
            self._current_account_id = acc.id
            self._current_started_ts = time.time()
            self._current_cancel_event = cancel_event
            try:
                st = self.state.account_state(acc.id)
                res = self._run_targeted_ccfp(acc, use_model, use_level, use_effort, cancel_event=cancel_event)

                if res.verdict == "cancelled":
                    st["last_test_ts"] = now_ts
                    st["last_tested_at"] = _now_iso()
                    st["last_latency"] = res.elapsed_seconds
                    st["last_verdict"] = "cancelled"
                    st["last_result"] = f"已手动终止测试（耗时 {res.elapsed_seconds}s）"
                    self.state.save()
                    logger.info("Probe CANCELLED by user for account %s (%s)", acc.id, acc.name)
                    return {
                        "account_id": acc.id,
                        "name": acc.name,
                        "ok": False,
                        "cancelled": True,
                        "score": st.get("last_score"),
                        "verdict": "cancelled",
                        "latency_seconds": res.elapsed_seconds,
                        "reason": "已手动终止测试",
                        "fail_streak": st["fail_streak"],
                    }

                if self._is_concurrency_conflict(acc, res):
                    st["last_test_ts"] = now_ts
                    st["last_tested_at"] = _now_iso()
                    st["last_latency"] = res.elapsed_seconds
                    st["last_verdict"] = "busy_conflict"
                    st["last_result"] = f"并发占用自动避让（耗时 {res.elapsed_seconds}s，未计入异常）"
                    self.state.save()
                    logger.info("Probe skipped due to concurrency conflict for account %s (%s)", acc.id, acc.name)
                    return {
                        "account_id": acc.id,
                        "name": acc.name,
                        "ok": False,
                        "busy_conflict": True,
                        "score": st.get("last_score"),
                        "verdict": "busy_conflict",
                        "latency_seconds": res.elapsed_seconds,
                        "reason": "并发占用自动避让",
                        "fail_streak": st["fail_streak"],
                    }

                st["last_test_ts"] = now_ts
                st["last_tested_at"] = _now_iso()
                st["last_latency"] = res.elapsed_seconds
                st["last_verdict"] = res.verdict
                st["last_level"] = f"{use_model} / {use_level} / {use_effort}"
                if res.score is not None:
                    st["last_score"] = res.score

                is_primary = self._is_in_active_group(acc, groups_map)
                failure_reason = ""
                verdict_low = (res.verdict or "").lower()
                err_text = f"{res.verdict or ''} {res.error or ''}".lower()
                is_rate_limited = bool(res.rate_limited) or any(k in err_text for k in RATE_LIMIT_KEYWORDS)
                is_auth_error = any(k in err_text for k in AUTH_ERROR_KEYWORDS)
                is_downgraded = False
                scale = {"quick": 4, "standard": 8, "full": 15}.get(use_level, 4)

                if not res.ok:
                    if is_rate_limited:
                        failure_reason = f"上游限流/过载（耗时 {res.elapsed_seconds}s）"
                    elif is_auth_error:
                        short_err = (res.error or "认证失效").replace("\n", " ")[:80]
                        failure_reason = f"认证失效/401：{short_err}"
                    else:
                        short_err = (res.error or "测智商失败").replace("\n", " ")[:100]
                        failure_reason = f"测试失败：{short_err}"
                else:
                    if verdict_low in {"downgraded", "downgrade"}:
                        is_downgraded = True
                        failure_reason = f"疑似降智（得分 {res.score}，判定：{res.verdict}，耗时 {res.elapsed_seconds}s）"
                    elif res.score is not None and res.score < settings["iq_pass_score"]:
                        is_downgraded = True
                        failure_reason = f"测智商未达标（得分 {res.score} < {settings['iq_pass_score']}，耗时 {res.elapsed_seconds}s）"
                    elif res.elapsed_seconds > self.config.slow_threshold_seconds * scale:
                        failure_reason = f"整体响应明显偏慢（总耗时 {res.elapsed_seconds}s，得分 {res.score}）"

                if failure_reason:
                    st["fail_streak"] = int(st.get("fail_streak") or 0) + 1
                    st["last_result"] = failure_reason
                    logger.warning(
                        "Probe FAILED for account %s (%s) [%s/%s/%s streak=%d/%d]: %s",
                        acc.id,
                        acc.name,
                        use_model,
                        use_level,
                        use_effort,
                        st["fail_streak"],
                        settings["fail_streak_to_pause"],
                        failure_reason,
                    )
                    if is_primary:
                        if is_rate_limited or is_auth_error:
                            if acc.schedulable:
                                self._pause_account(acc, failure_reason, all_accounts, groups_map)
                        elif is_downgraded:
                            if (
                                settings["downgrade_action"] == "recheck_then_pause"
                                and acc.schedulable
                                and st["fail_streak"] == 1
                            ):
                                if self.enqueue_probe_front(
                                    acc.id,
                                    model=use_model,
                                    level=use_level,
                                    reasoning_effort=use_effort,
                                ):
                                    st["last_result"] = f"{failure_reason}；已加入即时复测确认"
                            elif acc.schedulable:
                                self._pause_account(acc, failure_reason, all_accounts, groups_map)
                        elif acc.schedulable and st["fail_streak"] >= settings["fail_streak_to_pause"]:
                            self._pause_account(acc, failure_reason, all_accounts, groups_map)
                else:
                    st["fail_streak"] = 0
                    detail = f"正常 | 得分 {res.score}，耗时 {res.elapsed_seconds}s（模型：{use_model}，档位：{LEVEL_ZH.get(use_level, use_level)}，推理：{EFFORT_ZH.get(use_effort, use_effort)}）"
                    st["last_result"] = detail
                    logger.info("Probe PASSED for account %s (%s): %s", acc.id, acc.name, detail)
                    if is_primary and bool(st.get("paused_by_guard")) and settings["auto_recover"]:
                        self._resume_account(acc, detail)

                self.state.save()
                return {
                    "account_id": acc.id,
                    "name": acc.name,
                    "ok": failure_reason == "",
                    "score": res.score,
                    "verdict": res.verdict,
                    "model": use_model,
                    "level": use_level,
                    "effort": use_effort,
                    "latency_seconds": res.elapsed_seconds,
                    "reason": failure_reason,
                    "fail_streak": st["fail_streak"],
                }
            finally:
                self._current_account_id = None
                self._current_started_ts = 0.0
                self._current_cancel_event = None

    def enqueue_probe_front(
        self,
        account_id: int,
        model: str | None = None,
        level: str | None = None,
        reasoning_effort: str | None = None,
    ) -> bool:
        """Insert a high-priority recheck at the front of the queue (callable from an active probe)."""
        settings = self.effective_settings()
        use_model = (model or "").strip() or settings["model"]
        use_level = level if level in VALID_LEVELS else settings["ccfp_level"]
        use_effort = reasoning_effort if reasoning_effort in VALID_EFFORTS else settings["ccfp_reasoning_effort"]
        with self._queue_lock:
            if any(j.account_id == account_id for j in self._queue):
                return False
            self._queue.appendleft(
                ProbeJob(account_id=account_id, model=use_model, level=use_level, reasoning_effort=use_effort)
            )
            return True

    def enqueue_probe(
        self,
        account_id: int,
        model: str | None = None,
        level: str | None = None,
        reasoning_effort: str | None = None,
        check_busy: bool = False,
    ) -> tuple[bool, str]:
        if check_busy:
            live = self._fetch_live_account(account_id)
            if live is not None and is_account_busy(live):
                return False, "busy"
        settings = self.effective_settings()
        use_model = (model or "").strip() or settings["model"]
        use_level = level if level in VALID_LEVELS else settings["ccfp_level"]
        use_effort = reasoning_effort if reasoning_effort in VALID_EFFORTS else settings["ccfp_reasoning_effort"]
        with self._queue_lock:
            if account_id == self._current_account_id or any(j.account_id == account_id for j in self._queue):
                return False, "duplicate"
            self._queue.append(
                ProbeJob(account_id=account_id, model=use_model, level=use_level, reasoning_effort=use_effort)
            )
            return True, "queued"

    def enqueue_group_once(
        self,
        group_id: int | None,
        model: str | None = None,
        level: str | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, int]:
        gs = self.effective_group_settings(group_id)
        use_model = (model or "").strip() or gs["model"]
        use_level = level if level in VALID_LEVELS else gs["level"]
        use_effort = reasoning_effort if reasoning_effort in VALID_EFFORTS else gs["reasoning_effort"]
        groups_map = self.list_groups_map()
        accounts = self.list_target_accounts()
        added = 0
        skipped_busy = 0
        for acc in self._accounts_in_section(accounts, groups_map, group_id):
            if is_account_busy(acc):
                skipped_busy += 1
                continue
            ok, _ = self.enqueue_probe(acc.id, model=use_model, level=use_level, reasoning_effort=use_effort)
            if ok:
                added += 1
        return {"queued": added, "skipped_busy": skipped_busy}

    def process_next_queued_probe(self) -> dict[str, Any] | None:
        with self._queue_lock:
            if not self._queue:
                return None
            job = self._queue.popleft()
        groups_map = self.list_groups_map()
        accounts = self.list_target_accounts()
        target = next((a for a in accounts if a.id == job.account_id), None)
        if target is None:
            return None
        if is_account_busy(target):
            logger.info("Skip queued probe for account %s (%s): account is currently in use (%d/%d)", target.id, target.name, target.current_concurrency, target.concurrency)
            return {"account_id": target.id, "name": target.name, "ok": False, "busy": True, "reason": "该账号正在使用中"}
        return self.run_single_probe(
            target,
            accounts,
            groups_map,
            time.time(),
            model=job.model,
            level=job.level,
            reasoning_effort=job.reasoning_effort,
        )

    def run_due_group_auto_probes(self, now_ts: float) -> dict[str, Any] | None:
        """Check groups where user manually enabled auto-testing and run at most one due probe."""
        settings = self.effective_settings()
        recover_sec = settings["recover_cooldown_hours"] * 3600

        groups_map = self.list_groups_map()
        accounts = self.list_target_accounts()
        enabled_map = self.state.data.get("group_auto_enabled") or {}
        last_map = self.state.data.setdefault("group_last_probe_ts", {})
        rr_map = self.state.data.setdefault("group_rr_index", {})

        for gkey, is_on in enabled_map.items():
            if not is_on:
                continue
            gid: int | None = None if gkey == "ungrouped" else int(gkey)
            gs = self.effective_group_settings(gid)
            interval_sec = gs["interval_minutes"] * 60
            if now_ts - float(last_map.get(gkey) or 0.0) < interval_sec:
                continue

            sec_accounts = self._accounts_in_section(accounts, groups_map, gid)
            if not sec_accounts:
                continue

            if settings["auto_recover"]:
                for acc in sec_accounts:
                    if is_account_busy(acc):
                        continue
                    st = self.state.account_state(acc.id)
                    if st.get("paused_by_guard") and (now_ts - float(st.get("last_test_ts") or 0.0)) >= recover_sec:
                        last_map[gkey] = now_ts
                        return self.run_single_probe(
                            acc,
                            accounts,
                            groups_map,
                            now_ts,
                            model=gs["model"],
                            level=gs["level"],
                            reasoning_effort=gs["reasoning_effort"],
                        )

            schedulable_accounts = [acc for acc in sec_accounts if acc.schedulable]
            if not schedulable_accounts:
                continue

            # Round-robin starting from saved cursor, skipping any account currently in use
            total_sched = len(schedulable_accounts)
            start_idx = int(rr_map.get(gkey) or 0) % total_sched
            chosen: AccountInfo | None = None
            next_idx = start_idx
            for offset in range(total_sched):
                idx = (start_idx + offset) % total_sched
                cand = schedulable_accounts[idx]
                if not is_account_busy(cand):
                    chosen = cand
                    next_idx = (idx + 1) % total_sched
                    break

            if chosen is None:
                # All schedulable accounts are busy right now; back off briefly (30s) without consuming the full interval
                last_map[gkey] = now_ts - interval_sec + 30
                logger.info("Group %s auto-probe deferred: all %d schedulable accounts are busy", gkey, total_sched)
                continue

            rr_map[gkey] = next_idx
            last_map[gkey] = now_ts
            return self.run_single_probe(
                chosen,
                accounts,
                groups_map,
                now_ts,
                model=gs["model"],
                level=gs["level"],
                reasoning_effort=gs["reasoning_effort"],
            )

        return None

    def refresh_ccfp_repo(self) -> tuple[bool, str]:
        ok, msg = update_ccfp_repo(self.config.ccfp_dir)
        self._last_update_msg = msg
        return ok, msg

    def build_dashboard_snapshot(self) -> dict[str, Any]:
        settings = self.effective_settings()
        groups_map = self.list_groups_map()
        accounts = self.list_target_accounts()
        probe_gid = self.state.data.get("probe_group_id")

        with self._queue_lock:
            queued_ids = [j.account_id for j in self._queue]
        current_id = self._current_account_id
        current_started_ts = self._current_started_ts if current_id is not None else 0.0

        grouped: dict[int, list[dict[str, Any]]] = {}
        ungrouped_rows: list[dict[str, Any]] = []

        now_ts = time.time()
        recover_sec = settings["recover_cooldown_hours"] * 3600

        for acc in accounts:
            st = self.state.account_state(acc.id)
            visible_gids = [gid for gid in acc.group_ids if gid != probe_gid and gid in groups_map]
            rate_limited = bool(acc.rate_limit_reset_at or acc.temp_unschedulable_until)
            health = classify_health_badge(
                rate_limited=rate_limited,
                last_score=st.get("last_score"),
                last_verdict=st.get("last_verdict") or "",
                last_result=st.get("last_result") or "",
                last_tested_at=st.get("last_tested_at") or "",
                pass_score=settings["iq_pass_score"],
            )
            recover_hint = ""
            if bool(st.get("paused_by_guard")) and not acc.schedulable:
                if settings["auto_recover"]:
                    in_auto_group = (
                        any(self.is_group_auto_enabled(gid) for gid in visible_gids)
                        if visible_gids
                        else self.is_group_auto_enabled(None)
                    )
                    if in_auto_group:
                        last_ts = float(st.get("last_test_ts") or 0.0)
                        remaining = max(0.0, (last_ts + recover_sec) - now_ts)
                        if remaining <= 0:
                            recover_hint = "冷却已满，下次轮巡将优先复测，通过后自动恢复"
                        elif remaining < 3600:
                            recover_hint = f"约 {max(1, round(remaining / 60))} 分钟后自动复测，通过后自动恢复"
                        else:
                            hrs = f"{remaining / 3600:.1f}".rstrip("0").rstrip(".")
                            recover_hint = f"约 {hrs} 小时后自动复测，通过后自动恢复"
                    else:
                        recover_hint = "已开自动复测，但本组未开定时轮巡，暂不会自动复测"
                else:
                    recover_hint = "已自动暂停（未开自动复测，需手动测试或恢复调度）"
            row = {
                "id": acc.id,
                "name": acc.name,
                "status": acc.status,
                "schedulable": acc.schedulable,
                "concurrency": acc.concurrency,
                "current_concurrency": acc.current_concurrency,
                "busy": is_account_busy(acc),
                "rate_limited": rate_limited,
                "health_label": health["label"],
                "health_kind": health["kind"],
                "groups": [groups_map[gid].name for gid in visible_gids],
                "last_score": st.get("last_score"),
                "last_latency": st.get("last_latency"),
                "last_verdict": st.get("last_verdict") or "",
                "last_result": st.get("last_result") or "",
                "recover_hint": recover_hint,
                "last_level": st.get("last_level") or "",
                "last_tested_at": st.get("last_tested_at") or "",
                "last_test_ts": float(st.get("last_test_ts") or 0.0),
                "fail_streak": int(st.get("fail_streak") or 0),
                "paused_by_guard": bool(st.get("paused_by_guard")),
                "testing": acc.id == current_id,
                "testing_started_ts": current_started_ts if acc.id == current_id else 0.0,
                "queued": acc.id in queued_ids,
            }
            if not visible_gids:
                ungrouped_rows.append(row)
            else:
                for gid in visible_gids:
                    grouped.setdefault(gid, []).append(row)

        sections: list[dict[str, Any]] = []
        for gid, rows in sorted(
            grouped.items(),
            key=lambda kv: (0 if groups_map[kv[0]].status == "active" else 1, kv[0]),
        ):
            g = groups_map[gid]
            sections.append(
                {
                    "id": gid,
                    "key": str(gid),
                    "name": g.name,
                    "status": g.status,
                    "auto_enabled": self.is_group_auto_enabled(gid),
                    "group_settings": self.effective_group_settings(gid),
                    "accounts": rows,
                }
            )
        if ungrouped_rows:
            sections.append(
                {
                    "id": None,
                    "key": "ungrouped",
                    "name": "未分组",
                    "status": "ungrouped",
                    "auto_enabled": self.is_group_auto_enabled(None),
                    "group_settings": self.effective_group_settings(None),
                    "accounts": ungrouped_rows,
                }
            )

        return {
            "settings": settings,
            "model": settings["model"],
            "available_models": self.available_models(),
            "ccfp_version": get_ccfp_version(self.config.ccfp_dir),
            "testing_account_id": current_id,
            "queued_ids": queued_ids,
            "last_update_msg": self._last_update_msg,
            "group_sections": sections,
        }
