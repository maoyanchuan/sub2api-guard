import tempfile
import unittest
from pathlib import Path

from app.ccfp_runner import CcfpResult, _extract_score
from app.client import AccountInfo, GroupInfo
from app.config import Config
from app.guard import AccountGuard, StateStore, merge_guard_note


class FakeClient:
    def __init__(self, accounts: list[AccountInfo], groups: list[GroupInfo]) -> None:
        self.accounts = accounts
        self.groups = groups
        self.sched_calls: list[tuple[int, bool]] = []
        self.note_calls: list[tuple[int, str]] = []

    def list_accounts(self, platform: str | None = None) -> list[AccountInfo]:
        return list(self.accounts)

    def get_account(self, account_id: int) -> AccountInfo | None:
        return next((a for a in self.accounts if a.id == account_id), None)

    def list_groups(self) -> list[GroupInfo]:
        return list(self.groups)

    def set_schedulable(self, account_id: int, schedulable: bool) -> None:
        self.sched_calls.append((account_id, schedulable))
        for i, acc in enumerate(self.accounts):
            if acc.id == account_id:
                self.accounts[i] = AccountInfo(**{**acc.__dict__, "schedulable": schedulable})

    def update_notes(self, account_id: int, notes: str) -> None:
        self.note_calls.append((account_id, notes))


def _acc(
    acc_id: int,
    group_ids: tuple[int, ...] = (2,),
    schedulable: bool = True,
    notes: str = "",
    concurrency: int = 0,
    current_concurrency: int = 0,
) -> AccountInfo:
    return AccountInfo(
        id=acc_id,
        name=f"acct-{acc_id}",
        platform="openai",
        account_type="oauth",
        status="active",
        schedulable=schedulable,
        notes=notes,
        error_message="",
        rate_limit_reset_at=None,
        temp_unschedulable_until=None,
        group_ids=group_ids,
        concurrency=concurrency,
        current_concurrency=current_concurrency,
    )


class GuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = str(Path(self.tmp.name) / "state.json")
        self.groups = [
            GroupInfo(id=2, name="GPT高缓", platform="openai", status="active"),
            GroupInfo(id=3, name="GPT高缓2 随缘降智", platform="openai", status="inactive"),
        ]
        self.groups_map = {g.id: g for g in self.groups}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_extract_score_variants(self) -> None:
        s1, v1 = _extract_score({"score": 88, "verdict": "ok"})
        self.assertEqual((s1, v1), (88, "ok"))
        s2, _ = _extract_score({"summary": {"passed": 9, "total": 12}})
        self.assertEqual(s2, 75)
        s3, v3 = _extract_score({"tasks": [{"passed": True}, {"passed": False}], "verdict": "downgraded"})
        self.assertEqual((s3, v3), (50, "downgraded"))

    def test_merge_guard_note_preserves_user_note(self) -> None:
        note1 = merge_guard_note("主力账号", "2026-12-22 00:30:00 已暂停调度：降智")
        self.assertEqual(note1, "主力账号\n[sub2api-guard] 2026-12-22 00:30:00 已暂停调度：降智")
        note2 = merge_guard_note(note1, "2026-12-22 02:30:00 复测恢复：得分 100")
        self.assertEqual(note2, "主力账号\n[sub2api-guard] 2026-12-22 02:30:00 复测恢复：得分 100")

    def test_downgrade_pauses_immediately_by_default(self) -> None:
        accounts = [_acc(1, (2,), notes="主力"), _acc(2, (2,)), _acc(3, (2,))]
        client = FakeClient(accounts, self.groups)
        bad = CcfpResult(ok=True, score=40, verdict="downgraded", elapsed_seconds=15.0, error="", rate_limited=False, summary="", raw={})
        cfg = Config(dry_run=False, downgrade_action="pause", fail_streak_to_pause=2, min_active_accounts=1, iq_pass_score=75)
        guard = AccountGuard(cfg, client, StateStore(self.state_path), probe_runner=lambda *_: bad)

        r1 = guard.run_single_probe(accounts[0], accounts, self.groups_map, now_ts=100.0)
        self.assertFalse(r1["ok"])
        self.assertEqual(client.sched_calls, [(1, False)])
        self.assertTrue(client.note_calls[0][1].startswith("主力\n[sub2api-guard]"))

    def test_auth_401_pauses_immediately(self) -> None:
        accounts = [_acc(1, (2,)), _acc(2, (2,)), _acc(3, (2,))]
        client = FakeClient(accounts, self.groups)
        auth_err = CcfpResult(ok=False, score=None, verdict="error", elapsed_seconds=1.5, error="HTTP 401 unauthorized", rate_limited=False, summary="", raw={})
        cfg = Config(dry_run=False, downgrade_action="recheck_then_pause", fail_streak_to_pause=3, min_active_accounts=1)
        guard = AccountGuard(cfg, client, StateStore(self.state_path), probe_runner=lambda *_: auth_err)

        r1 = guard.run_single_probe(accounts[0], accounts, self.groups_map, now_ts=100.0)
        self.assertFalse(r1["ok"])
        self.assertEqual(client.sched_calls, [(1, False)])

    def test_downgrade_recheck_mode_queues_immediate_recheck_then_pauses(self) -> None:
        accounts = [_acc(1, (2,), notes="主力"), _acc(2, (2,)), _acc(3, (2,))]
        client = FakeClient(accounts, self.groups)
        bad = CcfpResult(ok=True, score=40, verdict="downgraded", elapsed_seconds=15.0, error="", rate_limited=False, summary="", raw={})
        cfg = Config(dry_run=False, downgrade_action="recheck_then_pause", fail_streak_to_pause=2, min_active_accounts=1, iq_pass_score=75)
        guard = AccountGuard(cfg, client, StateStore(self.state_path), probe_runner=lambda *_: bad)

        r1 = guard.run_single_probe(accounts[0], accounts, self.groups_map, now_ts=100.0)
        self.assertFalse(r1["ok"])
        self.assertEqual(client.sched_calls, [])
        self.assertEqual([j.account_id for j in guard._queue], [1])

        r2 = guard.process_next_queued_probe()
        self.assertIsNotNone(r2)
        self.assertFalse(r2["ok"])
        self.assertEqual(client.sched_calls, [(1, False)])
        self.assertEqual(list(guard._queue), [])

    def test_timeout_still_requires_consecutive_failures(self) -> None:
        accounts = [_acc(1, (2,)), _acc(2, (2,)), _acc(3, (2,))]
        client = FakeClient(accounts, self.groups)
        timeout_res = CcfpResult(ok=False, score=None, verdict="timeout", elapsed_seconds=150.0, error="timeout", rate_limited=False, summary="", raw={})
        cfg = Config(dry_run=False, downgrade_action="pause", fail_streak_to_pause=2, min_active_accounts=1)
        guard = AccountGuard(cfg, client, StateStore(self.state_path), probe_runner=lambda *_: timeout_res)

        guard.run_single_probe(accounts[0], accounts, self.groups_map, now_ts=100.0)
        self.assertEqual(client.sched_calls, [])
        guard.run_single_probe(accounts[0], accounts, self.groups_map, now_ts=200.0)
        self.assertEqual(client.sched_calls, [(1, False)])

    def test_auto_recover_hint_and_restore(self) -> None:
        accounts = [_acc(1, (2,)), _acc(2, (2,)), _acc(3, (2,))]
        client = FakeClient(accounts, self.groups)
        results = [
            CcfpResult(ok=True, score=40, verdict="downgraded", elapsed_seconds=15.0, error="", rate_limited=False, summary="", raw={}),
            CcfpResult(ok=True, score=100, verdict="ok", elapsed_seconds=15.0, error="", rate_limited=False, summary="", raw={}),
        ]
        cfg = Config(dry_run=False, downgrade_action="pause", auto_recover=True, recover_interval_seconds=3600, min_active_accounts=1)
        guard = AccountGuard(cfg, client, StateStore(self.state_path), probe_runner=lambda *_: results.pop(0))
        guard.set_group_auto_enabled(2, True)

        guard.run_single_probe(accounts[0], accounts, self.groups_map, now_ts=1000.0)
        self.assertEqual(client.sched_calls, [(1, False)])
        snap = guard.build_dashboard_snapshot()
        acct1_row = snap["group_sections"][0]["accounts"][0]
        self.assertIn("自动恢复", acct1_row["recover_hint"])

        res = guard.run_due_group_auto_probes(now_ts=1000.0 + 3601.0)
        self.assertIsNotNone(res)
        self.assertTrue(res["ok"])
        self.assertEqual(client.sched_calls, [(1, False), (1, True)])

    def test_auto_probe_skips_busy_account_and_picks_idle(self) -> None:
        accounts = [
            _acc(1, (2,), concurrency=1, current_concurrency=1),
            _acc(2, (2,), concurrency=1, current_concurrency=0),
        ]
        client = FakeClient(accounts, self.groups)
        ok_res = CcfpResult(ok=True, score=100, verdict="ok", elapsed_seconds=10.0, error="", rate_limited=False, summary="", raw={})
        guard = AccountGuard(Config(dry_run=False), client, StateStore(self.state_path), probe_runner=lambda *_: ok_res)
        guard.set_group_auto_enabled(2, True)

        res = guard.run_due_group_auto_probes(now_ts=10000.0)
        self.assertIsNotNone(res)
        self.assertEqual(res["account_id"], 2)

    def test_manual_probe_rejects_busy_account_and_group_once_skips_busy(self) -> None:
        accounts = [
            _acc(1, (2,), concurrency=1, current_concurrency=1),
            _acc(2, (2,), concurrency=1, current_concurrency=0),
        ]
        client = FakeClient(accounts, self.groups)
        guard = AccountGuard(Config(dry_run=False), client, StateStore(self.state_path))

        ok, status = guard.enqueue_probe(1, check_busy=True)
        self.assertFalse(ok)
        self.assertEqual(status, "busy")

        info = guard.enqueue_group_once(2)
        self.assertEqual(info, {"queued": 1, "skipped_busy": 1})

    def test_mid_probe_concurrency_conflict_does_not_pause_or_count_fail(self) -> None:
        accounts = [_acc(1, (2,), concurrency=1, current_concurrency=1), _acc(2, (2,)), _acc(3, (2,))]
        client = FakeClient(accounts, self.groups)
        conflict = CcfpResult(ok=False, score=None, verdict="error", elapsed_seconds=3.0, error="no available accounts (concurrency full)", rate_limited=True, summary="", raw={})
        guard = AccountGuard(Config(dry_run=False, min_active_accounts=1), client, StateStore(self.state_path), probe_runner=lambda *_: conflict)

        res = guard.run_single_probe(accounts[0], accounts, self.groups_map, now_ts=100.0)
        self.assertTrue(res.get("busy_conflict"))
        self.assertEqual(res["fail_streak"], 0)
        self.assertEqual(client.sched_calls, [])

    def test_cooldown_group_probe_does_not_pause_primary(self) -> None:
        accounts = [_acc(4, (3,)), _acc(11, (2,))]
        client = FakeClient(accounts, self.groups)
        bad = CcfpResult(ok=True, score=30, verdict="downgraded", elapsed_seconds=20.0, error="", rate_limited=False, summary="", raw={})
        cfg = Config(dry_run=False, fail_streak_to_pause=1, min_active_accounts=1, iq_pass_score=75)
        guard = AccountGuard(cfg, client, StateStore(self.state_path), probe_runner=lambda *_: bad)

        r = guard.run_single_probe(accounts[0], accounts, self.groups_map, now_ts=100.0)
        self.assertFalse(r["ok"])
        self.assertEqual(client.sched_calls, [])

    def test_min_active_accounts_prevents_emptying_pool(self) -> None:
        accounts = [_acc(1, (2,)), _acc(2, (2,))]
        client = FakeClient(accounts, self.groups)
        rl = CcfpResult(ok=False, score=None, verdict="error", elapsed_seconds=2.0, error="429 rate limit", rate_limited=True, summary="", raw={})
        cfg = Config(dry_run=False, min_active_accounts=2)
        guard = AccountGuard(cfg, client, StateStore(self.state_path), probe_runner=lambda *_: rl)

        guard.run_single_probe(accounts[0], accounts, self.groups_map, now_ts=100.0)
        self.assertEqual(client.sched_calls, [])

    def test_auto_test_is_off_until_manually_enabled_per_group(self) -> None:
        accounts = [_acc(1, (2,)), _acc(2, (3,))]
        client = FakeClient(accounts, self.groups)
        ok_res = CcfpResult(ok=True, score=100, verdict="ok", elapsed_seconds=20.0, error="", rate_limited=False, summary="", raw={})
        cfg = Config(dry_run=False, min_active_accounts=1)
        guard = AccountGuard(cfg, client, StateStore(self.state_path), probe_runner=lambda *_: ok_res)

        # Default: nothing runs automatically
        self.assertIsNone(guard.run_due_group_auto_probes(now_ts=10000.0))

        # Manually enable group 2
        guard.set_group_auto_enabled(2, True)
        res = guard.run_due_group_auto_probes(now_ts=10000.0)
        self.assertIsNotNone(res)
        self.assertEqual(res["account_id"], 1)

        # Settings update persists
        s = guard.update_settings({"recover_cooldown_hours": 12, "iq_pass_score": 80})
        self.assertEqual(s["recover_cooldown_hours"], 12.0)
        self.assertEqual(s["iq_pass_score"], 80)

        # Per-group override persists
        gs = guard.update_group_settings(2, {"interval_minutes": 45, "model": "gpt-6.3-astra", "level": "standard", "reasoning_effort": "xhigh"})
        self.assertEqual(gs["interval_minutes"], 45)
        self.assertEqual(gs["level"], "standard")
        self.assertEqual(gs["reasoning_effort"], "xhigh")
        self.assertTrue(gs["customized"])


if __name__ == "__main__":
    unittest.main()
