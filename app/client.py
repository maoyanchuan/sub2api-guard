"""Minimal HTTP client for Sub2API Admin API using Python standard library.

All account tests are delegated to Sub2API's own `/api/v1/admin/accounts/:id/test`
endpoint so traffic always exits through each account's originally bound proxy/IP.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AccountInfo:
    id: int
    name: str
    platform: str
    account_type: str
    status: str
    schedulable: bool
    notes: str
    error_message: str
    rate_limit_reset_at: str | None
    temp_unschedulable_until: str | None
    group_ids: tuple[int, ...] = ()
    concurrency: int = 0
    current_concurrency: int = 0


@dataclass(frozen=True)
class GroupInfo:
    id: int
    name: str
    platform: str
    status: str


@dataclass(frozen=True)
class AccountTestResult:
    ok: bool
    text: str
    error: str
    elapsed_seconds: float
    model: str
    rate_limited: bool


def _is_rate_limit_error(message: str) -> bool:
    lowered = message.lower()
    keywords = (
        "rate limit",
        "rate_limit",
        "too many requests",
        "429",
        "quota",
        "overloaded",
        "capacity",
    )
    return any(k in lowered for k in keywords)


class Sub2APIClient:
    def __init__(
        self,
        base_url: str,
        admin_api_key: str = "",
        admin_email: str = "",
        admin_password: str = "",
        default_timeout: int = 30,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.admin_api_key = admin_api_key
        self.admin_email = admin_email
        self.admin_password = admin_password
        self.default_timeout = default_timeout
        self._access_token: str = ""
        self._token_expires_at: float = 0.0

    def _uses_login_auth(self) -> bool:
        return not self.admin_api_key and bool(self.admin_email and self.admin_password)

    def _login(self) -> None:
        url = f"{self.base_url}/api/v1/auth/login"
        payload = {"email": self.admin_email, "password": self.admin_password}
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "sub2api-guard/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.default_timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise RuntimeError(f"Admin login HTTP {exc.code}: {body[:200]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Admin login network error: {exc.reason}") from exc

        parsed = json.loads(raw)
        data = parsed.get("data") if isinstance(parsed, dict) else None
        token = (data or {}).get("access_token") if isinstance(data, dict) else ""
        if not token:
            raise RuntimeError("Admin login succeeded without access_token")
        expires_in = int((data or {}).get("expires_in") or 3600)
        self._access_token = str(token)
        # Refresh 60 seconds early to avoid edge-of-expiry 401s
        self._token_expires_at = time.time() + max(60, expires_in - 60)

    def _ensure_auth(self, force_refresh: bool = False) -> None:
        if self.admin_api_key:
            return
        if not self._uses_login_auth():
            return
        if force_refresh or not self._access_token or time.time() >= self._token_expires_at:
            self._login()

    def _headers(self, accept: str = "application/json") -> dict[str, str]:
        headers = {
            "Accept": accept,
            "Content-Type": "application/json",
            "User-Agent": "sub2api-guard/1.0",
        }
        if self.admin_api_key:
            headers["x-api-key"] = self.admin_api_key
        elif self._access_token:
            headers["Authorization"] = f"Bearer {self._access_token}"
        return headers

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout: int | None = None,
        _retried_auth: bool = False,
    ) -> dict[str, Any]:
        self._ensure_auth()
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, headers=self._headers(), method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.default_timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and self._uses_login_auth() and not _retried_auth:
                self._ensure_auth(force_refresh=True)
                return self._request_json(method, path, payload=payload, timeout=timeout, _retried_auth=True)
            body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise RuntimeError(f"HTTP {exc.code} on {method} {path}: {body[:300]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Network error on {method} {path}: {exc.reason}") from exc

        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Invalid JSON from {method} {path}: {raw[:200]}") from exc
        if isinstance(parsed, dict):
            return parsed
        raise RuntimeError(f"Unexpected response type from {method} {path}")

    def _parse_account(self, item: dict[str, Any]) -> AccountInfo:
        raw_gids = item.get("group_ids") or []
        gids = tuple(int(g) for g in raw_gids if g is not None)
        return AccountInfo(
            id=int(item["id"]),
            name=str(item.get("name") or f"account-{item['id']}"),
            platform=str(item.get("platform") or "").lower(),
            account_type=str(item.get("type") or ""),
            status=str(item.get("status") or "").lower(),
            schedulable=bool(item.get("schedulable", False)),
            notes=str(item.get("notes") or ""),
            error_message=str(item.get("error_message") or ""),
            rate_limit_reset_at=item.get("rate_limit_reset_at"),
            temp_unschedulable_until=item.get("temp_unschedulable_until"),
            group_ids=gids,
            concurrency=max(0, int(item.get("concurrency") or 0)),
            current_concurrency=max(0, int(item.get("current_concurrency") or 0)),
        )

    def get_account(self, account_id: int) -> AccountInfo | None:
        body = self._request_json("GET", f"/api/v1/admin/accounts/{int(account_id)}")
        data = body.get("data")
        if not isinstance(data, dict) or "id" not in data:
            return None
        return self._parse_account(data)

    def list_accounts(self, platform: str | None = None) -> list[AccountInfo]:
        accounts: list[AccountInfo] = []
        page = 1
        page_size = 100

        while True:
            params: dict[str, Any] = {"page": page, "page_size": page_size, "sort_by": "id", "sort_order": "asc"}
            if platform:
                params["platform"] = platform
            query = urllib.parse.urlencode(params)
            body = self._request_json("GET", f"/api/v1/admin/accounts?{query}")
            data = body.get("data") or {}
            items = data.get("items") or []
            if not isinstance(items, list) or not items:
                break

            for item in items:
                accounts.append(self._parse_account(item))

            total = int(data.get("total") or len(accounts))
            if len(accounts) >= total or len(items) < page_size:
                break
            page += 1

        return accounts

    def set_schedulable(self, account_id: int, schedulable: bool) -> None:
        self._request_json(
            "POST",
            f"/api/v1/admin/accounts/{account_id}/schedulable",
            payload={"schedulable": bool(schedulable)},
        )

    def update_notes(self, account_id: int, notes: str) -> None:
        self._request_json(
            "PUT",
            f"/api/v1/admin/accounts/{account_id}",
            payload={"notes": notes},
        )

    def set_group_ids(self, account_id: int, group_ids: list[int]) -> None:
        self._request_json(
            "PUT",
            f"/api/v1/admin/accounts/{account_id}",
            payload={"group_ids": [int(g) for g in group_ids]},
        )

    def list_groups(self) -> list[GroupInfo]:
        body = self._request_json("GET", "/api/v1/admin/groups?page=1&page_size=100")
        items = (body.get("data") or {}).get("items") or []
        return [
            GroupInfo(
                id=int(g["id"]),
                name=str(g.get("name") or f"group-{g['id']}"),
                platform=str(g.get("platform") or "").lower(),
                status=str(g.get("status") or "").lower(),
            )
            for g in items
        ]

    def ensure_probe_group(self, name: str = "guard-probe", platform: str = "openai") -> GroupInfo:
        for g in self.list_groups():
            if g.name == name and g.platform == platform.lower():
                self._request_json(
                    "PUT",
                    f"/api/v1/admin/groups/{g.id}",
                    payload={"status": "active", "is_exclusive": False, "rate_multiplier": 0.01},
                )
                return GroupInfo(id=g.id, name=g.name, platform=g.platform, status="active")
        body = self._request_json(
            "POST",
            "/api/v1/admin/groups",
            payload={
                "name": name,
                "description": "sub2api-guard 专用单号测智商分组（请勿手动添加账号）",
                "platform": platform.lower(),
                "rate_multiplier": 0.01,
                "is_exclusive": False,
                "subscription_type": "standard",
            },
        )
        data = body.get("data") or {}
        return GroupInfo(
            id=int(data["id"]),
            name=str(data.get("name") or name),
            platform=str(data.get("platform") or platform).lower(),
            status=str(data.get("status") or "active").lower(),
        )

    def ensure_probe_api_key(self, name: str, group_id: int) -> tuple[int, str]:
        body = self._request_json("GET", "/api/v1/keys?page=1&page_size=100")
        items = (body.get("data") or {}).get("items") or []
        for item in items:
            if str(item.get("name") or "") == name:
                key_id = int(item["id"])
                key_val = str(item.get("key") or "")
                if key_val:
                    if item.get("group_id") != group_id:
                        self._request_json("PUT", f"/api/v1/keys/{key_id}", payload={"group_id": group_id})
                    return key_id, key_val
        created = self._request_json(
            "POST",
            "/api/v1/keys",
            payload={"name": name, "group_id": int(group_id)},
        )
        data = created.get("data") or {}
        key_id = int(data["id"])
        key_val = str(data.get("key") or "")
        if not key_val:
            raise RuntimeError("Created probe API key did not return key value")
        return key_id, key_val

    def get_today_stats(self, account_id: int) -> dict[str, Any]:
        body = self._request_json("GET", f"/api/v1/admin/accounts/{account_id}/today-stats")
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    def test_account(
        self,
        account_id: int,
        prompt: str,
        model_id: str = "",
        timeout: int = 90,
        _retried_auth: bool = False,
    ) -> AccountTestResult:
        self._ensure_auth()
        url = f"{self.base_url}/api/v1/admin/accounts/{account_id}/test"
        payload: dict[str, Any] = {"prompt": prompt}
        if model_id:
            payload["model_id"] = model_id
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers=self._headers(accept="text/event-stream"),
            method="POST",
        )

        start = time.monotonic()
        chunks: list[str] = []
        error_text = ""
        model_used = model_id
        completed = False
        success = False

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    event_raw = line[5:].strip()
                    if not event_raw or event_raw == "[DONE]":
                        continue
                    try:
                        event = json.loads(event_raw)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(event, dict):
                        continue

                    ev_type = str(event.get("type") or "")
                    if ev_type == "test_start":
                        if event.get("model"):
                            model_used = str(event["model"])
                    elif ev_type == "content":
                        text = event.get("text")
                        if text:
                            chunks.append(str(text))
                    elif ev_type == "error":
                        err = event.get("error") or event.get("text") or "unknown test error"
                        error_text = str(err)
                    elif ev_type == "test_complete":
                        completed = True
                        success = bool(event.get("success", False))
                        if not success and event.get("error"):
                            error_text = str(event["error"])
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and self._uses_login_auth() and not _retried_auth:
                self._ensure_auth(force_refresh=True)
                return self.test_account(account_id, prompt, model_id=model_id, timeout=timeout, _retried_auth=True)
            body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            error_text = f"HTTP {exc.code}: {body[:300]}"
        except Exception as exc:  # noqa: BLE001
            error_text = str(exc)

        elapsed = round(time.monotonic() - start, 2)
        combined_text = "".join(chunks).strip()
        ok = (completed and success) or (not completed and not error_text and bool(combined_text))
        return AccountTestResult(
            ok=ok,
            text=combined_text,
            error=error_text,
            elapsed_seconds=elapsed,
            model=model_used,
            rate_limited=_is_rate_limit_error(error_text),
        )
