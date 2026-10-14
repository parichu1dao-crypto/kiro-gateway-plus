"""
Small local token/request usage ledger for the dashboard.

The gateway already returns OpenAI-style ``usage`` objects when it can. This
module persists a bounded local copy so the dashboard can show recent requests
and per-model/per-account totals without adding a database dependency.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Optional


USAGE_LEDGER_FILE = Path(os.getenv("KIRO_USAGE_LEDGER_FILE", "token-usage.local.json"))
USAGE_LEDGER_MAX_RECORDS = int(os.getenv("KIRO_USAGE_LEDGER_MAX_RECORDS", "100000"))
_LOCK = Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _account_email(account_id: Optional[str]) -> Optional[str]:
    if not account_id:
        return None
    try:
        name = Path(account_id).name
        if name.lower().endswith(".json"):
            name = name[:-5]
        if "_" in name:
            name = name.split("_", 1)[1]
        email = name.replace("_at_", "@")
        return email.lower() if "@" in email else None
    except Exception:
        return None


def _read_payload_unlocked() -> dict[str, Any]:
    if not USAGE_LEDGER_FILE.exists():
        return {"version": 1, "records": []}
    try:
        with open(USAGE_LEDGER_FILE, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if not isinstance(payload, dict):
            return {"version": 1, "records": []}
        records = payload.get("records")
        if not isinstance(records, list):
            payload["records"] = []
        return payload
    except Exception:
        return {"version": 1, "records": []}


def _write_payload_unlocked(payload: dict[str, Any]) -> None:
    USAGE_LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = USAGE_LEDGER_FILE.with_suffix(USAGE_LEDGER_FILE.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    tmp_path.replace(USAGE_LEDGER_FILE)


def _empty_totals() -> dict[str, int]:
    return {
        "requests": 0,
        "promptTokens": 0,
        "completionTokens": 0,
        "totalTokens": 0,
        "failed": 0,
    }


def _totals_from_records(records: list[Any]) -> dict[str, int]:
    totals = _empty_totals()
    for item in records:
        if not isinstance(item, dict):
            continue
        prompt = int(item.get("promptTokens") or 0)
        completion = int(item.get("completionTokens") or 0)
        total = int(item.get("totalTokens") or (prompt + completion))
        totals["requests"] += 1
        totals["promptTokens"] += prompt
        totals["completionTokens"] += completion
        totals["totalTokens"] += total
        totals["failed"] += 1 if item.get("status") != "ok" else 0
    return totals


def _get_all_time_totals(payload: dict[str, Any], records: list[Any]) -> dict[str, int]:
    totals = payload.get("totalsAllTime")
    if not isinstance(totals, dict):
        totals = _totals_from_records(records)
        payload["totalsAllTime"] = totals
    merged = _empty_totals()
    for key in merged:
        merged[key] = int(totals.get(key) or 0)
    return merged


def record_usage(
    *,
    model: str,
    account_id: Optional[str] = None,
    usage: Optional[dict[str, Any]] = None,
    stream: bool = False,
    status: str = "ok",
    error: Optional[str] = None,
    source: str = "openai",
) -> dict[str, Any]:
    usage = usage or {}
    prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
    record = {
        "id": uuid.uuid4().hex,
        "timestamp": _now_iso(),
        "timestampEpoch": time.time(),
        "model": model,
        "accountId": account_id,
        "accountEmail": _account_email(account_id),
        "stream": bool(stream),
        "status": status,
        "source": source,
        "promptTokens": prompt_tokens,
        "completionTokens": completion_tokens,
        "totalTokens": total_tokens,
        "estimated": bool(usage.get("estimated", False)),
    }
    if error:
        record["error"] = str(error)[:500]
    if "credits_used" in usage:
        record["creditsUsed"] = usage.get("credits_used")

    try:
        with _LOCK:
            payload = _read_payload_unlocked()
            records = payload.setdefault("records", [])
            totals = _get_all_time_totals(payload, records)
            totals["requests"] += 1
            totals["promptTokens"] += prompt_tokens
            totals["completionTokens"] += completion_tokens
            totals["totalTokens"] += total_tokens
            totals["failed"] += 1 if status != "ok" else 0
            payload["totalsAllTime"] = totals
            records.append(record)
            if len(records) > USAGE_LEDGER_MAX_RECORDS:
                del records[: len(records) - USAGE_LEDGER_MAX_RECORDS]
            payload["updatedAt"] = _now_iso()
            _write_payload_unlocked(payload)
    except Exception:
        # Usage accounting must never break a successful model response.
        pass
    return record


def get_usage_summary(limit: int = 50) -> dict[str, Any]:
    with _LOCK:
        payload = _read_payload_unlocked()
    records = payload.get("records", [])
    if not isinstance(records, list):
        records = []

    totals = _get_all_time_totals(payload, records)
    by_model: dict[str, dict[str, Any]] = {}
    by_account: dict[str, dict[str, Any]] = {}
    today = datetime.now(timezone.utc).date()
    today_totals = dict(totals)
    today_totals["requests"] = 0

    for item in records:
        prompt = int(item.get("promptTokens") or 0)
        completion = int(item.get("completionTokens") or 0)
        total = int(item.get("totalTokens") or (prompt + completion))
        failed = item.get("status") != "ok"

        model = str(item.get("model") or "unknown")
        model_row = by_model.setdefault(model, {"model": model, "requests": 0, "totalTokens": 0})
        model_row["requests"] += 1
        model_row["totalTokens"] += total

        account = str(item.get("accountEmail") or item.get("accountId") or "unknown")
        account_row = by_account.setdefault(account, {"account": account, "requests": 0, "totalTokens": 0})
        account_row["requests"] += 1
        account_row["totalTokens"] += total

        try:
            ts = datetime.fromisoformat(str(item.get("timestamp")).replace("Z", "+00:00"))
            if ts.date() == today:
                today_totals["requests"] += 1
                today_totals["promptTokens"] += prompt
                today_totals["completionTokens"] += completion
                today_totals["totalTokens"] += total
                today_totals["failed"] += 1 if failed else 0
        except Exception:
            pass

    recent = sorted(records, key=lambda row: float(row.get("timestampEpoch") or 0), reverse=True)[:limit]
    return {
        "updatedAt": payload.get("updatedAt"),
        "ledgerFile": str(USAGE_LEDGER_FILE),
        "totals": totals,
        "today": today_totals,
        "byModel": sorted(by_model.values(), key=lambda row: row["totalTokens"], reverse=True)[:20],
        "byAccount": sorted(by_account.values(), key=lambda row: row["totalTokens"], reverse=True)[:20],
        "recent": recent,
    }


def _account_keys(record: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    account_id = record.get("accountId")
    account_email = record.get("accountEmail") or _account_email(str(account_id) if account_id else None)
    if account_email:
        keys.add(str(account_email).strip().lower())
    if account_id:
        text = str(account_id).strip()
        if text:
            keys.add(text)
            keys.add(Path(text).name)
    return keys


def _record_datetime(record: dict[str, Any]) -> Optional[datetime]:
    timestamp = record.get("timestamp")
    if timestamp:
        try:
            parsed = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed
        except Exception:
            pass

    timestamp_epoch = record.get("timestampEpoch")
    try:
        return datetime.fromtimestamp(float(timestamp_epoch), timezone.utc)
    except Exception:
        return None


def _is_current_local_month(record: dict[str, Any]) -> bool:
    record_dt = _record_datetime(record)
    if not record_dt:
        return False
    local_tz = datetime.now().astimezone().tzinfo
    now = datetime.now(local_tz)
    local_dt = record_dt.astimezone(local_tz)
    return local_dt.year == now.year and local_dt.month == now.month


def get_account_usage_counts(period: str = "all") -> dict[str, dict[str, Any]]:
    """
    Return request counts indexed by account email, account id, and filename.

    The dashboard receives accounts from the 8990 account service, while request
    usage is recorded by this gateway. Indexing the same aggregate by multiple
    stable keys lets the dashboard merge both views without depending on one
    service's internal numeric id.
    """
    with _LOCK:
        payload = _read_payload_unlocked()
    records = payload.get("records", [])
    if not isinstance(records, list):
        return {}

    aggregates: dict[str, dict[str, Any]] = {}
    current_month_only = period == "current_month"

    for record in records:
        if current_month_only and not _is_current_local_month(record):
            continue
        keys = _account_keys(record)
        if not keys:
            continue
        failed = record.get("status") != "ok"
        timestamp_epoch = float(record.get("timestampEpoch") or 0)
        timestamp = record.get("timestamp")
        primary = next(iter(keys))
        aggregate = aggregates.setdefault(
            primary,
            {
                "successCount": 0,
                "failureCount": 0,
                "requestCount": 0,
                "promptTokens": 0,
                "completionTokens": 0,
                "totalTokens": 0,
                "lastUsedAt": None,
                "lastUsedAtEpoch": 0.0,
            },
        )
        prompt = int(record.get("promptTokens") or 0)
        completion = int(record.get("completionTokens") or 0)
        total = int(record.get("totalTokens") or (prompt + completion))
        aggregate["requestCount"] += 1
        aggregate["promptTokens"] += prompt
        aggregate["completionTokens"] += completion
        aggregate["totalTokens"] += total
        if failed:
            aggregate["failureCount"] += 1
        else:
            aggregate["successCount"] += 1
        if timestamp_epoch >= float(aggregate.get("lastUsedAtEpoch") or 0):
            aggregate["lastUsedAtEpoch"] = timestamp_epoch
            aggregate["lastUsedAt"] = timestamp

        for key in keys:
            aggregates[key] = aggregate
    return aggregates
