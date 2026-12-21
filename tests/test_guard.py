import json
import tempfile
import unittest
from pathlib import Path

from app.client import AccountInfo, AccountTestResult
from app.config import Config
from app.guard import AccountGuard, StateStore, merge_guard_note
from app.probes import generate_probe


class FakeClient:
    def __init__(self, accounts: list[AccountInfo], test_results: list[AccountTestResult]) -> None:
        self.accounts = accounts
        self.test_results = list(test_results)
        self.sched_calls: list[tuple[int, bool]] = []
        self.note_calls: list[tuple[int, str]] = []

    def list_accounts(self, platform: str | None = None) -> list[AccountInfo]:
        return list(self.accounts)

    def set_schedulable(self, account_id: int, schedulable: bool) -> None:
        self.sched_calls.append((account_id, schedulable))
        for i, acc in enumerate(self.accounts):
            if acc.id == account_id:
                self.accounts[i] = AccountInfo(**{**acc.__dict__, "schedulable": schedulable})

    def update_notes(self, account_id: int, notes: str) -> None:
        self.note_calls.append((account_id, notes))

    def test_account(self, account_id: int, prompt: str, model_id: str = "", timeout: int = 90) -> AccountTestResult:
        return self.test_results.pop(0)


def _acc(acc_id: int, schedulable: bool = True, notes: str = "", rate_limit: str | None = None) -> AccountInfo:
    return AccountInfo(
        id=acc_id,
        name=f"acct-{acc_id}",
        platform="openai",
        account_type="oauth",
        status="active",
        schedulable=schedulable,
        notes=notes,
        error_message="",
        rate_limit_reset_at=rate_limit,
        temp_unschedulable_until=None,
    )


class GuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = str(Path(self.tmp.name) / "state.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_merge_guard_note_preserves_user_note(self) -> None:
        note1 = merge_guard_note("主力账号", "2026-12-22 00:30:00 已暂停调度：降智")
        self.assertEqual(note1, "主力账号\n[sub2api-guard] 2026-12-22 00:30:00 已暂停调度：降智")
        note2 = merge_guard_note(note1, "2026-12-22 02:30:00 复测恢复：得分 100")
        self.assertEqual(note2, "主力账号\n[sub2api-guard] 2026-12-22 02:30:00 复测恢复：得分 100")

    def test_two_consecutive_low_scores_pause_account(self) -> None:
        accounts = [_acc(1, notes="主力"), _acc(2), _acc(3)]
        bad = AccountTestResult(ok=True, text="bad output", error="", elapsed_seconds=10.0, model="gpt", rate_limited=False)
        client = FakeClient(accounts, [bad, bad])
        cfg = Config(dry_run=False, fail_streak_to_pause=2, min_active_accounts=1, iq_pass_score=75)
        guard = AccountGuard(cfg, client, StateStore(self.state_path))

        r1 = guard.run_single_probe(accounts[0], accounts, now_ts=100.0, seed=111111)
        self.assertFalse(r1["ok"])
        self.assertEqual(client.sched_calls, [])

        r2 = guard.run_single_probe(accounts[0], accounts, now_ts=200.0, seed=222222)
        self.assertFalse(r2["ok"])
        self.assertEqual(client.sched_calls, [(1, False)])
        self.assertTrue(client.note_calls[0][1].startswith("主力\n[sub2api-guard]"))

    def test_min_active_accounts_prevents_emptying_pool(self) -> None:
        accounts = [_acc(1), _acc(2)]
        rl = AccountTestResult(ok=False, text="", error="429 rate limit exceeded", elapsed_seconds=2.0, model="gpt", rate_limited=True)
        client = FakeClient(accounts, [rl])
        cfg = Config(dry_run=False, min_active_accounts=2)
        guard = AccountGuard(cfg, client, StateStore(self.state_path))

        guard.run_single_probe(accounts[0], accounts, now_ts=100.0, seed=333333)
        self.assertEqual(client.sched_calls, [])

    def test_dry_run_never_changes_schedulable(self) -> None:
        accounts = [_acc(1), _acc(2), _acc(3)]
        rl = AccountTestResult(ok=False, text="", error="429 rate limit", elapsed_seconds=1.0, model="gpt", rate_limited=True)
        client = FakeClient(accounts, [rl])
        cfg = Config(dry_run=True, min_active_accounts=1)
        guard = AccountGuard(cfg, client, StateStore(self.state_path))

        guard.run_single_probe(accounts[0], accounts, now_ts=100.0, seed=444444)
        self.assertEqual(client.sched_calls, [])

    def test_auto_recover_resumes_paused_account(self) -> None:
        probe = generate_probe(seed=555555)
        accounts = [_acc(1, schedulable=False), _acc(2), _acc(3)]
        good = AccountTestResult(
            ok=True,
            text=json.dumps(probe.expected),
            error="",
            elapsed_seconds=12.0,
            model="gpt",
            rate_limited=False,
        )
        client = FakeClient(accounts, [good])
        state = StateStore(self.state_path)
        state.account_state(1)["paused_by_guard"] = True
        cfg = Config(dry_run=False, auto_recover=True, min_active_accounts=1)
        guard = AccountGuard(cfg, client, state)

        r = guard.run_single_probe(accounts[0], accounts, now_ts=1000.0, seed=555555)
        self.assertTrue(r["ok"])
        self.assertEqual(client.sched_calls, [(1, True)])


if __name__ == "__main__":
    unittest.main()
