"""Runner wrapper for upstream HoneyMeta/ccfingerprint (`ccfp iq`).

All IQ test tasks, model definitions, and deterministic grading are maintained
by upstream HoneyMeta/ccfingerprint instead of being hardcoded in this project.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class CcfpResult:
    ok: bool
    score: int | None
    verdict: str
    elapsed_seconds: float
    error: str
    rate_limited: bool
    summary: str
    raw: dict[str, Any]


def _is_rate_limit_text(text: str) -> bool:
    lowered = (text or "").lower()
    return any(
        k in lowered
        for k in ("rate limit", "rate_limit", "too many requests", "429", "quota", "overloaded", "capacity")
    )


def get_ccfp_version(ccfp_dir: str) -> str:
    pkg_file = Path(ccfp_dir) / "package.json"
    if not pkg_file.exists():
        return "unknown"
    try:
        pkg = json.loads(pkg_file.read_text(encoding="utf-8"))
        return str(pkg.get("version") or "unknown")
    except Exception:  # noqa: BLE001
        return "unknown"


def update_ccfp_repo(ccfp_dir: str, timeout: int = 120) -> tuple[bool, str]:
    repo = Path(ccfp_dir)
    if not (repo / ".git").exists():
        return False, "未找到上游题库仓库目录"
    try:
        p1 = subprocess.run(
            ["git", "-C", str(repo), "pull", "--ff-only"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if p1.returncode != 0:
            return False, (p1.stderr or p1.stdout or "git pull 失败").strip()[:300]
        p2 = subprocess.run(
            ["npm", "--prefix", str(repo), "install", "--omit=dev", "--no-audit", "--no-fund"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if p2.returncode != 0:
            return False, (p2.stderr or p2.stdout or "npm install 失败").strip()[:300]
        ver = get_ccfp_version(ccfp_dir)
        return True, f"已更新到 ccfingerprint v{ver}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)[:300]


def _extract_score(data: dict[str, Any]) -> tuple[int | None, str]:
    """Extract normalized 0-100 score and verdict from ccfp iq JSON output."""
    verdict = str(data.get("verdict") or data.get("status") or "")
    # Common top-level fields across ccfingerprint versions
    for key in ("score", "overall_score", "total_score", "iq_score"):
        val = data.get(key)
        if isinstance(val, (int, float)):
            return int(round(val)), verdict

    summary = data.get("summary")
    if isinstance(summary, dict):
        for key in ("score", "overall_score", "accuracy", "pass_rate"):
            val = summary.get(key)
            if isinstance(val, (int, float)):
                # Convert 0..1 ratio to percentage if needed
                pct = val * 100 if (0.0 <= val <= 1.0 and key in {"accuracy", "pass_rate"}) else val
                return int(round(pct)), str(summary.get("verdict") or verdict)
        passed = summary.get("passed")
        total = summary.get("total")
        if isinstance(passed, (int, float)) and isinstance(total, (int, float)) and total > 0:
            return int(round(passed * 100.0 / total)), str(summary.get("verdict") or verdict)

    # Check tasks / results list
    tasks = data.get("tasks") or data.get("results")
    if isinstance(tasks, list) and tasks:
        total = len(tasks)
        passed = sum(
            1
            for t in tasks
            if isinstance(t, dict) and (t.get("passed") is True or t.get("ok") is True or t.get("score") == 1)
        )
        return int(round(passed * 100.0 / total)), verdict

    # Fallback: check nested `overall` dict
    overall = data.get("overall")
    if isinstance(overall, dict):
        passed = overall.get("passed")
        total = overall.get("total")
        if isinstance(passed, (int, float)) and isinstance(total, (int, float)) and total > 0:
            return int(round(passed * 100.0 / total)), verdict

    return None, verdict


def _parse_json_output(stdout: str) -> dict[str, Any] | None:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return None
    return None


def run_ccfp_iq(
    *,
    ccfp_dir: str,
    base_url: str,
    api_key: str,
    model_id: str,
    level: str = "quick",
    reasoning_effort: str = "high",
    concurrency: int = 1,
    timeout_seconds: int = 180,
    cancel_event: threading.Event | None = None,
) -> CcfpResult:
    bin_path = Path(ccfp_dir) / "bin" / "ccfp.js"
    if not bin_path.exists():
        return CcfpResult(
            ok=False,
            score=None,
            verdict="error",
            elapsed_seconds=0.0,
            error=f"未找到 ccfp 可执行入口：{bin_path}",
            rate_limited=False,
            summary="题库组件缺失",
            raw={},
        )

    endpoint = base_url.rstrip("/")
    if not endpoint.endswith("/v1"):
        endpoint = f"{endpoint}/v1"

    cmd = [
        "node",
        str(bin_path),
        "iq",
        "--base-url",
        endpoint,
        "--model",
        model_id,
        "--api",
        "responses",
        "--level",
        level,
        "--context",
        "0",
        "--concurrency",
        str(max(1, concurrency)),
        "--timeout",
        str(max(30, timeout_seconds)),
        "--json",
    ]
    if reasoning_effort:
        cmd.extend(["--reasoning-effort", reasoning_effort])

    env = os.environ.copy()
    env["CCFP_API_KEY"] = api_key

    start = time.monotonic()
    deadline = start + timeout_seconds + 60
    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
                elapsed = round(time.monotonic() - start, 2)
                return CcfpResult(
                    ok=False,
                    score=None,
                    verdict="cancelled",
                    elapsed_seconds=elapsed,
                    error="已手动终止测试",
                    rate_limited=False,
                    summary="已手动终止",
                    raw={},
                )
            if time.monotonic() >= deadline:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
                elapsed = round(time.monotonic() - start, 2)
                return CcfpResult(
                    ok=False,
                    score=None,
                    verdict="timeout",
                    elapsed_seconds=elapsed,
                    error=f"上游测智商超时（>{timeout_seconds}s）",
                    rate_limited=False,
                    summary="测试超时",
                    raw={},
                )
            time.sleep(0.25)

        stdout_text, stderr_text = proc.communicate(timeout=5)
        returncode = proc.returncode
    except Exception as exc:  # noqa: BLE001
        if proc is not None and proc.poll() is None:
            proc.kill()
        elapsed = round(time.monotonic() - start, 2)
        return CcfpResult(
            ok=False,
            score=None,
            verdict="error",
            elapsed_seconds=elapsed,
            error=str(exc)[:240],
            rate_limited=False,
            summary="调用失败",
            raw={},
        )

    elapsed = round(time.monotonic() - start, 2)
    combined_err = (stderr_text or "").strip()
    parsed = _parse_json_output(stdout_text)

    if parsed is None:
        err_msg = (combined_err or stdout_text or f"exit code {returncode}").strip()[:280]
        return CcfpResult(
            ok=False,
            score=None,
            verdict="error",
            elapsed_seconds=elapsed,
            error=err_msg,
            rate_limited=_is_rate_limit_text(err_msg),
            summary=err_msg[:80],
            raw={},
        )

    score, verdict = _extract_score(parsed)
    err_field = str(parsed.get("error") or "")
    # Extract helpful flags/label from ccfp iq v2 output when score is null (e.g. all requests failed)
    flags = parsed.get("flags") or []
    flag_msgs = [str(f.get("message") or "") for f in flags if isinstance(f, dict) and f.get("message")]
    label = str(parsed.get("label") or "")
    ok = (returncode in (0, 2)) and not err_field and score is not None
    tps = parsed.get("tokens_per_second")
    summary = label or verdict or ""
    if score is not None:
        summary = f"得分 {score}" + (f"，速度 {round(tps, 1)} tok/s" if isinstance(tps, (int, float)) else "")
    elif flag_msgs:
        err_field = err_field or flag_msgs[0]
    return CcfpResult(
        ok=ok,
        score=score,
        verdict=verdict or ("ok" if ok else "error"),
        elapsed_seconds=elapsed,
        error=err_field or ("" if ok else combined_err[:240]),
        rate_limited=_is_rate_limit_text(err_field or combined_err),
        summary=summary[:160],
        raw=parsed,
    )
