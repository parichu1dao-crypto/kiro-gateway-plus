# -*- coding: utf-8 -*-

# Kiro Gateway
# https://github.com/jwadow/kiro-gateway
# Copyright (C) 2025 Jwadow
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""
Unified Account System for Kiro Gateway.

Manages multiple Kiro accounts with intelligent failover, round-robin behavior,
and circuit breaker pattern for reliability.

Key features:
- Lazy initialization (only first working account at startup)
- Round-robin behavior (spread requests across accounts)
- Circuit breaker with exponential backoff
- Probabilistic retry for "dead" accounts
- TTL-based model cache refresh (only when using account)
- Atomic state persistence
"""

import asyncio
import hashlib
import json
import os
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import httpx
from loguru import logger

from kiro.auth import KiroAuthManager, AuthType
from kiro.cache import ModelInfoCache
from kiro.model_resolver import ModelResolver, normalize_model_name
from kiro.config import (
    HIDDEN_MODELS,
    MODEL_ALIASES,
    HIDDEN_FROM_LIST,
    ACCOUNT_RECOVERY_TIMEOUT,
    ACCOUNT_MAX_BACKOFF_MULTIPLIER,
    ACCOUNT_PROBABILISTIC_RETRY_CHANCE,
    ACCOUNT_CACHE_TTL,
    STATE_SAVE_INTERVAL_SECONDS,
    ACCOUNT_ROUTING_STRATEGY,
    ACCOUNT_FIXED_ID,
    BALANCE_CACHE_FILE,
    ACCOUNT_QUOTA_PAUSE_USAGE_PERCENT,
    FALLBACK_MODELS,
)
from kiro.utils import get_kiro_headers
from kiro.account_errors import ErrorType
from kiro.http_client import KiroHttpClient


def _format_duration(seconds: float) -> str:
    """
    Format duration in human-readable format.
    
    Args:
        seconds: Duration in seconds
    
    Returns:
        Formatted string (e.g., "30s", "5m", "2h", "1d")
    
    Examples:
        >>> _format_duration(30)
        '30s'
        >>> _format_duration(300)
        '5m'
        >>> _format_duration(7200)
        '2h'
        >>> _format_duration(86400)
        '1d'
    """
    if seconds < 60:
        return f"{int(seconds)}s"
    elif seconds < 3600:
        return f"{int(seconds / 60)}m"
    elif seconds < 86400:
        return f"{int(seconds / 3600)}h"
    else:
        return f"{int(seconds / 86400)}d"


def _next_month_start_epoch() -> float:
    """Return local timestamp for 00:00:00 on the first day of next month."""
    now = time.localtime()
    year = now.tm_year + (1 if now.tm_mon == 12 else 0)
    month = 1 if now.tm_mon == 12 else now.tm_mon + 1
    return time.mktime((year, month, 1, 0, 0, 0, -1, -1, -1))


@dataclass
class AccountStats:
    """
    Statistics for account usage.
    
    Tracks request counts for monitoring and future web UI.
    """
    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0


@dataclass
class Account:
    """
    Complete account entity with all dependencies.
    
    Represents a single Kiro account with its authentication,
    model cache, resolver, and runtime state.
    
    Attributes:
        id: Unique identifier (path to credentials file)
        auth_manager: Authentication manager (lazy initialized)
        model_cache: Model metadata cache (lazy initialized)
        model_resolver: Model resolver (lazy initialized)
        failures: Consecutive failure count (for Circuit Breaker)
        last_failure_time: Timestamp of last failure
        quota_exhausted_until: Local timestamp when monthly quota can be tried again
        models_cached_at: Timestamp of last model cache update
        stats: Usage statistics
    """
    id: str
    auth_manager: Optional[KiroAuthManager] = None
    model_cache: Optional[ModelInfoCache] = None
    model_resolver: Optional[ModelResolver] = None
    failures: int = 0
    last_failure_time: float = 0.0
    quota_exhausted_until: float = 0.0
    models_cached_at: float = 0.0
    stats: AccountStats = field(default_factory=AccountStats)


@dataclass
class ModelAccountList:
    """
    List of accounts for a specific model.
    
    Attributes:
        accounts: List of account IDs that have this model
    
    Note: next_index removed - now using global _current_account_index
    """
    accounts: List[str] = field(default_factory=list)


class AccountManager:
    """
    Manages multiple Kiro accounts with intelligent failover.
    
    Responsibilities:
    - Load credentials from credentials.json
    - Lazy initialization of accounts
    - Select next available account (Circuit Breaker + Round-robin)
    - Track statistics and failures
    - Persist state to state.json
    
    Example:
        >>> manager = AccountManager("credentials.json", "state.json")
        >>> await manager.load_credentials()
        >>> await manager.load_state()
        >>> account = await manager.get_next_account("claude-opus-4.5")
        >>> await manager.report_success(account.id, "claude-opus-4.5")
    """
    
    def __init__(self, credentials_file: str, state_file: str):
        """
        Initialize AccountManager.
        
        Args:
            credentials_file: Path to credentials.json
            state_file: Path to state.json
        """
        self._credentials_file = credentials_file
        self._state_file = state_file
        self._accounts: Dict[str, Account] = {}
        self._model_to_accounts: Dict[str, ModelAccountList] = {}
        self._lock = asyncio.Lock()
        self._dirty = False
        self._credentials_config: List[Dict] = []
        self._current_account_index: int = 0  # GLOBAL round-robin index for all models
        self._routing_strategy: str = self._normalize_routing_strategy(ACCOUNT_ROUTING_STRATEGY)
        self._fixed_account_id: str = ACCOUNT_FIXED_ID
        self._balance_cache_mtime: float = 0.0
        self._balance_cache_by_email: Dict[str, Dict] = {}
        self._balance_cache_by_key: Dict[str, Dict] = {}
    
    async def load_credentials(self) -> None:
        """
        Load credentials from credentials.json.
        
        Validates each entry and creates Account objects.
        Invalid entries are skipped with warnings.
        Folders are scanned for credential files.
        """
        creds_path = Path(self._credentials_file).expanduser()
        
        if not creds_path.exists():
            logger.warning(f"Credentials file not found: {self._credentials_file}")
            return
        
        try:
            with open(creds_path, 'r', encoding='utf-8') as f:
                self._credentials_config = json.load(f)
        except Exception as e:
            logger.error(f"Failed to load credentials: {e}")
            return
        
        # Process each credential entry
        for entry in self._credentials_config:
            cred_type = entry.get("type")
            path = entry.get("path")
            enabled = entry.get("enabled", True)
            
            if not enabled:
                continue
            
            # Validate required fields based on type
            if not cred_type:
                logger.warning(f"Invalid credential entry (missing type): {entry}")
                continue
            
            # For json/sqlite types, path is required
            if cred_type in ("json", "sqlite") and not path:
                logger.warning(f"Invalid credential entry (type={cred_type} requires path): {entry}")
                continue
            
            # For refresh_token type, refresh_token field is required
            if cred_type == "refresh_token" and not entry.get("refresh_token"):
                logger.warning(f"Invalid credential entry (type=refresh_token requires refresh_token field): {entry}")
                continue
            
            # Handle refresh_token type (no path processing needed)
            if cred_type == "refresh_token":
                # Use deterministic hash for refresh_token (hash() is not deterministic between process restarts)
                token = entry.get('refresh_token', '')
                token_hash = hashlib.sha256(token.encode()).hexdigest()[:16]
                account_id = f"refresh_token_{token_hash}"
                self._accounts[account_id] = Account(id=account_id)
                logger.debug(f"Added account: {account_id}")
                continue  # Skip path processing for refresh_token
            
            # Handle folder scanning for json/sqlite types
            expanded_path = Path(path).expanduser()
            if expanded_path.is_dir():
                logger.info(f"Scanning folder for credentials: {path}")
                for file_path in expanded_path.iterdir():
                    if not file_path.is_file():
                        continue
                    
                    # Validate file before adding as account
                    account_id = str(file_path.resolve())
                    is_valid = False
                    
                    # Try JSON validation
                    if cred_type == "json":
                        try:
                            with open(file_path, 'r', encoding='utf-8') as f:
                                data = json.load(f)
                                # Valid if has refreshToken or clientId
                                if 'refreshToken' in data or 'clientId' in data:
                                    is_valid = True
                        except Exception as e:
                            logger.warning(f"Invalid JSON credentials file {file_path.name}: {e}")
                    
                    # Try SQLite validation
                    elif cred_type == "sqlite":
                        try:
                            import sqlite3
                            conn = sqlite3.connect(str(file_path))
                            cursor = conn.cursor()
                            # Check if auth_kv table exists
                            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='auth_kv'")
                            if cursor.fetchone():
                                is_valid = True
                            conn.close()
                        except Exception as e:
                            logger.warning(f"Invalid SQLite database file {file_path.name}: {e}")
                    
                    if is_valid:
                        self._accounts[account_id] = Account(id=account_id)
                        logger.debug(f"Added account from folder: {account_id}")
                    else:
                        logger.warning(f"Skipping invalid credentials file: {file_path.name}")
            elif expanded_path.is_file() or cred_type == "refresh_token":
                # Single file or refresh_token type
                if cred_type == "refresh_token":
                    # Use deterministic hash for refresh_token (hash() is not deterministic between process restarts)
                    token = entry.get('refresh_token', '')
                    token_hash = hashlib.sha256(token.encode()).hexdigest()[:16]
                    account_id = f"refresh_token_{token_hash}"
                else:
                    account_id = str(expanded_path.resolve())
                self._accounts[account_id] = Account(id=account_id)
                logger.debug(f"Added account: {account_id}")
            else:
                logger.warning(f"Credential path not found: {path}")
        
        logger.info(f"Loaded {len(self._accounts)} account(s) from credentials")
    
    async def load_state(self) -> None:
        """
        Load runtime state from state.json.
        
        Restores model_to_accounts mapping and account runtime state.
        Creates empty state if file doesn't exist.
        """
        state_path = Path(self._state_file)
        
        if not state_path.exists():
            logger.debug("State file not found, starting with empty state")
            return
        
        try:
            with open(state_path, 'r', encoding='utf-8') as f:
                state_data = json.load(f)
            # Restore global current_account_index
            self._current_account_index = state_data.get("current_account_index", 0)
            self._routing_strategy = self._normalize_routing_strategy(
                state_data.get("routing_strategy") or self._routing_strategy
            )
            self._fixed_account_id = state_data.get("fixed_account_id") or self._fixed_account_id
            
            # Restore model_to_accounts mapping (without next_index), but discard
            # account ids that are no longer loaded from the current credentials
            # config. This prevents old workspace paths from accumulating in
            # state.local.json after a project move or account folder migration.
            for model, data in state_data.get("model_to_accounts", {}).items():
                accounts = [
                    account_id
                    for account_id in data.get("accounts", [])
                    if account_id in self._accounts
                ]
                if not accounts:
                    continue
                self._model_to_accounts[model] = ModelAccountList(
                    accounts=accounts
                )
            
            # Restore account runtime state
            for account_id, data in state_data.get("accounts", {}).items():
                if account_id in self._accounts:
                    account = self._accounts[account_id]
                    account.failures = data.get("failures", 0)
                    account.last_failure_time = data.get("last_failure_time", 0.0)
                    account.quota_exhausted_until = data.get("quota_exhausted_until", 0.0)
                    account.models_cached_at = data.get("models_cached_at", 0.0)
                    
                    stats_data = data.get("stats", {})
                    account.stats = AccountStats(
                        total_requests=stats_data.get("total_requests", 0),
                        successful_requests=stats_data.get("successful_requests", 0),
                        failed_requests=stats_data.get("failed_requests", 0)
                    )
            
            logger.info(f"Loaded state: {len(self._model_to_accounts)} model mappings, {len(self._accounts)} accounts")
            self._dirty = True
        
        except Exception as e:
            logger.error(f"Failed to load state: {e}")
    
    async def _save_state(self) -> None:
        """
        Save runtime state to state.json atomically.
        
        Uses tmp file + rename for atomic write.
        """
        state_data = {
            "current_account_index": self._current_account_index,
            "routing_strategy": self._routing_strategy,
            "fixed_account_id": self._fixed_account_id,
            "accounts": {
                account_id: {
                    "failures": account.failures,
                    "last_failure_time": account.last_failure_time,
                    "quota_exhausted_until": account.quota_exhausted_until,
                    "models_cached_at": account.models_cached_at,
                    "stats": {
                        "total_requests": account.stats.total_requests,
                        "successful_requests": account.stats.successful_requests,
                        "failed_requests": account.stats.failed_requests
                    }
                }
                for account_id, account in self._accounts.items()
            },
            "model_to_accounts": {
                model: {
                    "accounts": [
                        account_id
                        for account_id in mal.accounts
                        if account_id in self._accounts
                    ]
                }
                for model, mal in self._model_to_accounts.items()
            }
        }
        
        state_path = Path(self._state_file)
        tmp_path = state_path.with_suffix('.json.tmp')
        
        try:
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(state_data, f, indent=2, ensure_ascii=False)
            
            # Atomic rename
            tmp_path.replace(state_path)
            logger.debug("State saved successfully")
        
        except Exception as e:
            logger.error(f"Failed to save state: {e}")
            if tmp_path.exists():
                tmp_path.unlink()
    
    async def save_state_periodically(self) -> None:
        """
        Background task for periodic state saving.
        
        Saves state every STATE_SAVE_INTERVAL_SECONDS if dirty flag is set.
        """
        while True:
            await asyncio.sleep(STATE_SAVE_INTERVAL_SECONDS)
            
            if self._dirty:
                async with self._lock:
                    await self._save_state()
                    self._dirty = False

    def _account_email(self, account_id: str) -> Optional[str]:
        """
        Read the account email from JSON, falling back to the filename.

        Imported files are named like:
        01_JacobNelson5176_at_outlook.com.json
        """
        try:
            path = Path(account_id)
            if path.is_file():
                with open(path, "r", encoding="utf-8") as credential_file:
                    email = str(json.load(credential_file).get("email") or "").strip()
                if "@" in email:
                    return email.lower()

            name = path.name
            if name.lower().endswith(".json"):
                name = name[:-5]
            if "_" in name:
                name = name.split("_", 1)[1]
            email = name.replace("_at_", "@")
            return email.lower() if "@" in email else None
        except Exception:
            return None

    def _load_balance_cache_if_needed(self) -> None:
        """
        Load cached quota data generated by the balance dashboard.

        This is intentionally local-file only; account selection must never wait
        on quota network requests.
        """
        cache_path = Path(BALANCE_CACHE_FILE)
        if not cache_path.exists():
            return

        try:
            mtime = cache_path.stat().st_mtime
            if mtime == self._balance_cache_mtime:
                return

            with open(cache_path, "r", encoding="utf-8") as f:
                payload = json.load(f)

            by_email: Dict[str, Dict] = {}
            by_key: Dict[str, Dict] = {}
            for item in payload.get("accounts", []):
                email = str(item.get("email") or "").lower()
                if email:
                    by_email[email] = item
                    by_key[email] = item
                for key_name in ("accountId", "path", "file", "credentialPath", "credentialsPath"):
                    key = str(item.get(key_name) or "").lower()
                    if key:
                        by_key[key] = item
                        by_key[Path(key).name.lower()] = item
                item_id = item.get("id")
                if item_id is not None:
                    by_key[str(item_id).lower()] = item

            self._balance_cache_by_email = by_email
            self._balance_cache_by_key = by_key
            self._balance_cache_mtime = mtime
            logger.info(f"Loaded balance cache for {len(by_key)} account key(s): {BALANCE_CACHE_FILE}")
        except Exception as e:
            logger.warning(f"Failed to load balance cache {BALANCE_CACHE_FILE}: {e}")

    def _balance_item_for_account(self, account_id: str) -> Optional[Dict]:
        email = self._account_email(account_id)
        if email:
            item = self._balance_cache_by_email.get(email)
            if item:
                return item

        account_key = account_id.lower()
        return (
            self._balance_cache_by_key.get(account_key)
            or self._balance_cache_by_key.get(Path(account_id).name.lower())
        )

    def _balance_usage_percent(self, item: Dict) -> float:
        try:
            explicit = item.get("usagePercentage")
            if explicit is not None:
                return float(explicit)
        except (TypeError, ValueError):
            pass

        try:
            used = float(item.get("currentUsage") or item.get("used") or 0.0)
            limit = float(item.get("usageLimit") or item.get("limit") or 0.0)
            if limit > 0:
                return used / limit * 100.0
        except (TypeError, ValueError):
            pass

        return 0.0

    def _maybe_pause_account_for_quota(self, account_id: str, item: Dict) -> bool:
        threshold = ACCOUNT_QUOTA_PAUSE_USAGE_PERCENT
        if threshold <= 0:
            return False
        if not item.get("ok"):
            return False

        account = self._accounts.get(account_id)
        if not account:
            return False

        usage_percent = self._balance_usage_percent(item)
        if usage_percent < threshold:
            if account.quota_exhausted_until:
                account.quota_exhausted_until = 0.0
                account.failures = 0
                account.last_failure_time = 0.0
                self._dirty = True
                logger.info(
                    f"Account {account_id} quota recovered at {usage_percent:.1f}% usage; "
                    "monthly pause cleared"
                )
            return False

        until = _next_month_start_epoch()
        if account.quota_exhausted_until != until:
            account.quota_exhausted_until = until
            account.failures = max(account.failures, 12)
            account.last_failure_time = time.time()
            self._dirty = True
            reset_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(until))
            logger.warning(
                f"Account {account_id} quota usage {usage_percent:.1f}% >= "
                f"{threshold:.1f}%; paused until {reset_at}"
            )
        return True

    def _balance_rank(self, account_id: str) -> tuple:
        item = self._balance_item_for_account(account_id)
        if not item:
            return (1, 0.0, account_id)

        ok = bool(item.get("ok"))
        remaining = float(item.get("remaining") or 0.0)
        if ok and remaining > 0:
            return (0, -remaining, account_id)
        return (2, 0.0, account_id)

    def _order_accounts_by_balance(self, account_ids: List[str]) -> List[str]:
        self._load_balance_cache_if_needed()
        if not self._balance_cache_by_email:
            return account_ids
        return sorted(account_ids, key=self._balance_rank)

    def _filter_accounts_with_balance(self, account_ids: List[str]) -> List[str]:
        self._load_balance_cache_if_needed()
        if not self._balance_cache_by_key:
            return account_ids

        filtered: List[str] = []
        skipped = 0
        paused = 0
        for account_id in account_ids:
            item = self._balance_item_for_account(account_id)
            if not item:
                filtered.append(account_id)
                continue

            if self._maybe_pause_account_for_quota(account_id, item):
                paused += 1
                continue

            ok = bool(item.get("ok"))
            remaining = float(item.get("remaining") or 0.0)
            if ok and remaining <= 0:
                skipped += 1
                continue
            filtered.append(account_id)

        if skipped:
            logger.info(f"Skipped {skipped} account(s) with no remaining balance")
        if paused:
            logger.info(
                f"Paused {paused} account(s) with quota usage >= "
                f"{ACCOUNT_QUOTA_PAUSE_USAGE_PERCENT:.1f}%"
            )
        return filtered

    def _is_quota_exhausted_for_month(self, account: Account) -> bool:
        return bool(account.quota_exhausted_until and time.time() < account.quota_exhausted_until)

    def _quota_exhausted_message(self, account_id: str, until: float) -> str:
        reset_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(until))
        return f"Account {account_id} quota paused; skipping until {reset_at}"

    def _normalize_routing_strategy(self, strategy: str) -> str:
        supported = {"round_robin", "high_balance", "random_round_robin", "fixed"}
        return strategy if strategy in supported else "round_robin"

    def get_routing_config(self) -> Dict[str, str]:
        return {
            "strategy": self._routing_strategy,
            "fixedAccountId": self._fixed_account_id,
        }

    async def set_routing_config(self, strategy: str, fixed_account_id: str = "") -> Dict[str, str]:
        async with self._lock:
            normalized = self._normalize_routing_strategy(strategy)
            if normalized == "fixed" and fixed_account_id and fixed_account_id not in self._accounts:
                raise ValueError("fixed_account_id does not match any loaded account")
            self._routing_strategy = normalized
            self._fixed_account_id = fixed_account_id
            self._current_account_index = 0
            self._dirty = True
            await self._save_state()
            self._dirty = False
            return self.get_routing_config()

    def _candidate_account_ids(self) -> List[str]:
        account_ids = list(self._accounts.keys())
        if self._routing_strategy == "fixed":
            return [self._fixed_account_id] if self._fixed_account_id in self._accounts else []
        account_ids = self._filter_accounts_with_balance(account_ids)
        if self._routing_strategy == "high_balance":
            return self._order_accounts_by_balance(account_ids)
        if self._routing_strategy == "random_round_robin":
            randomized = account_ids[:]
            random.shuffle(randomized)
            return randomized
        return account_ids

    def _next_index_after_selection(self, selected_index: int, account_count: int) -> int:
        if account_count <= 0:
            return 0
        if self._routing_strategy in {"high_balance", "fixed", "random_round_robin"}:
            return self._current_account_index
        return (selected_index + 1) % account_count
    
    async def _initialize_account(self, account_id: str) -> bool:
        """
        Initialize account (lazy initialization).
        
        Creates auth_manager, fetches models, creates cache and resolver.
        
        Args:
            account_id: Account ID to initialize
        
        Returns:
            True if successful, False otherwise
        """
        account = self._accounts.get(account_id)
        if not account:
            return False
        
        try:
            # Find credentials config for this account
            creds_config = None
            for entry in self._credentials_config:
                path = entry.get("path", "")
                expanded_path = Path(path).expanduser()
                
                if entry.get("type") == "refresh_token":
                    # Match by deterministic hash for refresh_token type
                    token = entry.get('refresh_token', '')
                    token_hash = hashlib.sha256(token.encode()).hexdigest()[:16]
                    if account_id == f"refresh_token_{token_hash}":
                        creds_config = entry
                        break
                elif str(expanded_path.resolve()) == account_id or (expanded_path.is_dir() and account_id.startswith(str(expanded_path.resolve()) + os.sep)):
                    creds_config = entry
                    break
            
            if not creds_config:
                logger.error(f"No credentials config found for account: {account_id}")
                return False
            
            # Create KiroAuthManager based on type
            cred_type = creds_config.get("type")
            if cred_type == "json":
                auth_manager = KiroAuthManager(
                    creds_file=account_id,
                    profile_arn=creds_config.get("profile_arn"),
                    region=creds_config.get("region", "us-east-1"),
                    api_region=creds_config.get("api_region")
                )
            elif cred_type == "sqlite":
                auth_manager = KiroAuthManager(
                    sqlite_db=account_id,
                    profile_arn=creds_config.get("profile_arn"),
                    region=creds_config.get("region", "us-east-1"),
                    api_region=creds_config.get("api_region")
                )
            elif cred_type == "refresh_token":
                auth_manager = KiroAuthManager(
                    refresh_token=creds_config.get("refresh_token"),
                    profile_arn=creds_config.get("profile_arn"),
                    region=creds_config.get("region", "us-east-1"),
                    api_region=creds_config.get("api_region")
                )
            else:
                logger.error(f"Unknown credential type: {cred_type}")
                return False
            
            # Get token to verify credentials
            token = await auth_manager.get_access_token()
            
            # Fetch models list with retry + fallback
            params = {"origin": "AI_EDITOR"}
            if auth_manager.auth_type == AuthType.KIRO_DESKTOP and auth_manager.profile_arn:
                params["profileArn"] = auth_manager.profile_arn
            
            list_models_url = f"{auth_manager.q_host}/ListAvailableModels"
            
            # Use KiroHttpClient for retry logic (3 attempts with exponential backoff)
            http_client = KiroHttpClient(auth_manager, shared_client=None)
            
            try:
                response = await http_client.request_with_retry(
                    method="GET",
                    url=list_models_url,
                    json_data=None,
                    params=params,
                    stream=False
                )
                
                if response.status_code == 200:
                    data = response.json()
                    models_list = data.get("models", [])
                else:
                    # Shouldn't happen (retry handles non-200), but keep for safety
                    raise Exception(f"HTTP {response.status_code}")
            
            except Exception as e:
                # All retries exhausted - use fallback
                logger.error(f"Failed to fetch models for {account_id} after retries: {e}")
                logger.warning("Using pre-configured fallback models. Models will be refreshed on next TTL cycle when network recovers.")
                models_list = FALLBACK_MODELS
            
            finally:
                await http_client.close()
            
            # Create model cache and update
            model_cache = ModelInfoCache()
            await model_cache.update(models_list)
            
            # Add hidden models
            for display_name, internal_id in HIDDEN_MODELS.items():
                model_cache.add_hidden_model(display_name, internal_id)
            
            # Create model resolver
            model_resolver = ModelResolver(
                cache=model_cache,
                hidden_models=HIDDEN_MODELS,
                aliases=MODEL_ALIASES,
                hidden_from_list=HIDDEN_FROM_LIST
            )
            
            # Update account
            account.auth_manager = auth_manager
            account.model_cache = model_cache
            account.model_resolver = model_resolver
            account.models_cached_at = time.time()
            
            # Update model_to_accounts mapping
            available_models = model_resolver.get_available_models()
            for model in available_models:
                if model not in self._model_to_accounts:
                    self._model_to_accounts[model] = ModelAccountList()
                if account_id not in self._model_to_accounts[model].accounts:
                    self._model_to_accounts[model].accounts.append(account_id)
            
            logger.info(f"Initialized account: {account_id} ({len(available_models)} models)")
            self._dirty = True
            return True
        
        except Exception as e:
            logger.error(f"Failed to initialize account {account_id}: {e}")
            return False
    
    async def _refresh_account_models(self, account_id: str) -> None:
        """
        Refresh model cache for account (TTL refresh).
        
        Args:
            account_id: Account ID to refresh
        """
        account = self._accounts.get(account_id)
        if not account or not account.auth_manager:
            return
        
        # Use KiroHttpClient for retry logic
        http_client = KiroHttpClient(account.auth_manager, shared_client=None)
        
        try:
            params = {"origin": "AI_EDITOR"}
            if account.auth_manager.auth_type == AuthType.KIRO_DESKTOP and account.auth_manager.profile_arn:
                params["profileArn"] = account.auth_manager.profile_arn
            
            list_models_url = f"{account.auth_manager.q_host}/ListAvailableModels"
            
            response = await http_client.request_with_retry(
                method="GET",
                url=list_models_url,
                json_data=None,
                params=params,
                stream=False
            )
            
            if response.status_code == 200:
                data = response.json()
                models_list = data.get("models", [])
                await account.model_cache.update(models_list)
                account.models_cached_at = time.time()
                
                # Update model_to_accounts mapping (new models may have appeared)
                available_models = account.model_resolver.get_available_models()
                for model in available_models:
                    if model not in self._model_to_accounts:
                        self._model_to_accounts[model] = ModelAccountList()
                    if account_id not in self._model_to_accounts[model].accounts:
                        self._model_to_accounts[model].accounts.append(account_id)
                
                logger.debug(f"Refreshed models for {account_id}")
                self._dirty = True
        
        except Exception as e:
            # All retries exhausted - keep using stale cache
            logger.warning(f"Failed to refresh models for {account_id} after retries: {e}")
        
        finally:
            await http_client.close()
    
    async def get_next_account(self, model: str, exclude_accounts: Optional[set] = None) -> Optional[Account]:
        """
        Get next available account for model (Circuit Breaker + Round-robin).
        
        Implements:
        - Round-robin behavior (spread requests across accounts)
        - Circuit Breaker with exponential backoff
        - Probabilistic retry for "dead" accounts (10%)
        - TTL-based model cache refresh
        - Exclusion of already-tried accounts in current failover loop
        
        Args:
            model: Model name (will be normalized)
            exclude_accounts: Set of account IDs to exclude (already tried in current failover loop)
        
        Returns:
            Account object or None if no accounts available
        """
        async with self._lock:
            # Special case: single account - bypass Circuit Breaker
            # Circuit Breaker is meaningless for single account - user should see real Kiro API errors
            # instead of generic "Account unavailable" after cooldown kicks in
            if len(self._accounts) == 1:
                account_id = list(self._accounts.keys())[0]
                account = self._accounts[account_id]

                if self._is_quota_exhausted_for_month(account):
                    logger.info(self._quota_exhausted_message(account_id, account.quota_exhausted_until))
                    return None
                
                # Skip if already tried in current failover loop
                if exclude_accounts and account_id in exclude_accounts:
                    return None
                
                # Lazy initialization if needed
                if account.auth_manager is None:
                    success = await self._initialize_account(account_id)
                    if not success:
                        return None
                
                # Check TTL and refresh if needed
                if account.models_cached_at > 0:
                    age = time.time() - account.models_cached_at
                    if age > ACCOUNT_CACHE_TTL:
                        try:
                            await self._refresh_account_models(account_id)
                        except Exception as e:
                            logger.warning(f"Failed to refresh models for {account_id}: {e}")
                
                # Validate model availability
                if account.model_resolver:
                    normalized_model = normalize_model_name(model)
                    available_models = account.model_resolver.get_available_models()
                    if normalized_model not in available_models:
                        return None
                
                # Always return single account (ignore cooldown/failures)
                return account
            
            # Multi-account logic: selected routing strategy + Circuit Breaker.
            normalized_model = normalize_model_name(model)

            all_account_ids = self._candidate_account_ids()
            if not all_account_ids:
                return None

            if self._routing_strategy == "round_robin":
                start_index = self._current_account_index % len(all_account_ids)
            else:
                start_index = 0
            
            for i in range(len(all_account_ids)):
                current_index = (start_index + i) % len(all_account_ids)
                account_id = all_account_ids[current_index]
                account = self._accounts[account_id]
                
                # Skip accounts already tried in current failover loop
                if exclude_accounts and account_id in exclude_accounts:
                    continue

                if self._is_quota_exhausted_for_month(account):
                    logger.info(self._quota_exhausted_message(account_id, account.quota_exhausted_until))
                    continue
                
                # Check Circuit Breaker (Half-Open state with exponential backoff)
                if account.failures > 0:
                    time_since_failure = time.time() - account.last_failure_time
                    
                    # Exponential backoff: base * 2^(failures - 1), capped at MAX_MULTIPLIER
                    # 1 failure: 60s, 2: 120s, 3: 240s, ..., 12+: 86400s (1 day cap)
                    backoff_multiplier = min(2 ** (account.failures - 1), ACCOUNT_MAX_BACKOFF_MULTIPLIER)
                    effective_timeout = ACCOUNT_RECOVERY_TIMEOUT * backoff_multiplier
                    
                    if time_since_failure < effective_timeout:
                        # Hard cooldowns, such as monthly quota exhaustion,
                        # should not be probed during large batch jobs.
                        if account.failures >= 12:
                            continue

                        # Probabilistic retry (10% chance)
                        if random.random() > ACCOUNT_PROBABILISTIC_RETRY_CHANCE:
                            continue
                        else:
                            logger.info(f"Probabilistic retry for broken account {account_id}")
                    else:
                        # Half-Open: recovery timeout passed
                        logger.info(f"Half-Open state for {account_id} (recovery timeout passed, effective={effective_timeout}s)")
                
                # Lazy initialization
                if account.auth_manager is None:
                    success = await self._initialize_account(account_id)
                    if not success:
                        account.failures += 1
                        self._dirty = True
                        continue
                
                # Check TTL and refresh if needed
                if account.models_cached_at > 0:
                    age = time.time() - account.models_cached_at
                    if age > ACCOUNT_CACHE_TTL:
                        try:
                            await self._refresh_account_models(account_id)
                        except Exception as e:
                            logger.warning(f"Failed to refresh models for {account_id}: {e}")
                
                # Check if model is available on this account
                available_models = account.model_resolver.get_available_models()
                if normalized_model not in available_models:
                    continue
                
                # Account is suitable!
                self._current_account_index = self._next_index_after_selection(current_index, len(all_account_ids))
                self._dirty = True
                return account
            
            # All accounts unavailable
            return None
    
    async def report_success(self, account_id: str, model: str) -> None:
        """
        Report successful request (reset failures, update stats).
        
        Args:
            account_id: Account ID
            model: Model name
        """
        async with self._lock:
            account = self._accounts.get(account_id)
            if not account:
                return
            
            # Reset failures
            if account.failures > 0:
                account.failures = 0
                self._dirty = True
            if account.quota_exhausted_until and time.time() >= account.quota_exhausted_until:
                account.quota_exhausted_until = 0.0
                self._dirty = True
            
            # Update stats
            account.stats.total_requests += 1
            account.stats.successful_requests += 1
            self._dirty = True
    
    async def report_failure(
        self,
        account_id: str,
        model: str,
        error_type: ErrorType,
        status_code: int,
        reason: Optional[str]
    ) -> None:
        """
        Report failed request (update failures, stats, failover).
        
        Args:
            account_id: Account ID
            model: Model name
            error_type: Error classification (FATAL or RECOVERABLE)
            status_code: HTTP status code
            reason: Error reason from Kiro API
        """
        async with self._lock:
            account = self._accounts.get(account_id)
            if not account:
                return
            
            # Update failure count (only for RECOVERABLE)
            if error_type == ErrorType.RECOVERABLE:
                if reason == "MONTHLY_REQUEST_COUNT":
                    # Monthly quota exhaustion recovers on the next natural
                    # month, not after a short cooldown.
                    account.failures = max(account.failures + 1, 12)
                    account.quota_exhausted_until = _next_month_start_epoch()
                else:
                    account.failures += 1
                account.last_failure_time = time.time()
                self._dirty = True
                
                # Calculate backoff for logging
                backoff_multiplier = min(2 ** (account.failures - 1), ACCOUNT_MAX_BACKOFF_MULTIPLIER)
                effective_timeout = ACCOUNT_RECOVERY_TIMEOUT * backoff_multiplier
                logger.warning(
                    f"Account {account_id} failure #{account.failures}: "
                    f"status={status_code}, reason={reason}, "
                    f"cooldown={_format_duration(effective_timeout)}"
                )
            
            # Update stats
            account.stats.total_requests += 1
            account.stats.failed_requests += 1
            self._dirty = True
            
            # Do not rewind _current_account_index on failure. Failover happens through
            # exclude_accounts in get_next_account().
    
    def get_first_account(self) -> Account:
        """
        Get first initialized account (for legacy mode).
        
        Returns:
            First initialized account
        
        Raises:
            RuntimeError: If no initialized accounts available
        """
        for account in self._accounts.values():
            if account.auth_manager is not None:
                return account
        raise RuntimeError("No initialized accounts available")
    
    def get_all_available_models(self) -> List[str]:
        """
        Collect unique models from all initialized accounts.
        
        Used by /v1/models endpoint in account system to show
        all available models across all accounts.
        
        Returns:
            Sorted list of unique model IDs
        """
        all_models = set()
        for account in self._accounts.values():
            if account.model_resolver:
                all_models.update(account.model_resolver.get_available_models())
        return sorted(all_models)
