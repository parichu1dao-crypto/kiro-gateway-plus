# -*- coding: utf-8 -*-

import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from kiro import dashboard as dashboard_module


def _dashboard_client(account_manager=None) -> TestClient:
    app = FastAPI()
    app.include_router(dashboard_module.router)
    app.state.account_manager = account_manager or SimpleNamespace()
    return TestClient(app, client=("127.0.0.1", 50000))


def test_dashboard_page_contains_console_sections():
    client = _dashboard_client()

    response = client.get("/dashboard")

    assert response.status_code == 200
    assert "Kiro" in response.text
    assert "accountDetails" in response.text
    assert "/dashboard/api/settings" in response.text
    assert "/dashboard/api/usage" in response.text


def test_dashboard_typo_redirects_to_dashboard():
    client = _dashboard_client()

    response = client.get("/dashboar", follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == "/dashboard"


def test_dashboard_usage_uses_local_ledger_summary(monkeypatch):
    client = _dashboard_client()
    expected = {
        "totals": {"requestCount": 1, "totalTokens": 12},
        "records": [{"model": "deepseek-3.2", "totalTokens": 12}],
    }
    monkeypatch.setattr(dashboard_module, "get_usage_summary", lambda limit: expected)

    response = client.get("/dashboard/api/usage?limit=10")

    assert response.status_code == 200
    assert response.json() == expected


def test_dashboard_settings_reads_and_writes_temp_files(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    rs_config_file = tmp_path / "config.local.json"
    env_file.write_text(
        "\n".join(
            [
                'PROXY_API_KEY="old-proxy-key"',
                'SERVER_HOST="127.0.0.1"',
                'SERVER_PORT="9011"',
                'KIRO_BALANCE_CACHE_TTL_SECONDS="1800"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    rs_config_file.write_text(
        json.dumps({"host": "127.0.0.1", "port": 8990, "adminApiKey": "old-admin"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(dashboard_module, "ENV_FILE", env_file)
    monkeypatch.setattr(dashboard_module, "KIRO_RS_CONFIG_FILE", rs_config_file)
    client = _dashboard_client()

    get_response = client.get("/dashboard/api/settings")
    assert get_response.status_code == 200
    assert get_response.json()["gateway"]["proxyApiKey"]["masked"].startswith("old")

    post_response = client.post(
        "/dashboard/api/settings",
        json={
            "gateway": {
                "serverPort": "9012",
                "balanceCacheTtlSeconds": 900,
                "proxyApiKey": "",
            },
            "accountService": {"port": 8991, "adminApiKey": ""},
        },
    )

    assert post_response.status_code == 200
    payload = post_response.json()
    assert payload["ok"] is True
    assert "SERVER_PORT" in payload["updatedEnvKeys"]
    assert "KIRO_BALANCE_CACHE_TTL_SECONDS" in payload["updatedEnvKeys"]
    assert "PROXY_API_KEY" not in payload["updatedEnvKeys"]
    assert "port" in payload["updatedKiroRsKeys"]
    assert "adminApiKey" not in payload["updatedKiroRsKeys"]
    assert 'SERVER_PORT="9012"' in env_file.read_text(encoding="utf-8")
    assert json.loads(rs_config_file.read_text(encoding="utf-8"))["port"] == 8991


def test_dashboard_routing_update_reaches_account_manager():
    class FakeAccountManager:
        def __init__(self):
            self.calls = []

        async def set_routing_config(self, strategy, fixed_account_id):
            self.calls.append((strategy, fixed_account_id))
            return {"strategy": strategy, "fixedAccountId": fixed_account_id}

    manager = FakeAccountManager()
    client = _dashboard_client(account_manager=manager)

    response = client.post(
        "/dashboard/api/routing",
        json={"strategy": "high_balance", "fixedAccountId": "account-1"},
    )

    assert response.status_code == 200
    assert response.json() == {"strategy": "high_balance", "fixedAccountId": "account-1"}
    assert manager.calls == [("high_balance", "account-1")]


def test_dashboard_accounts_merges_gateway_usage_counts(monkeypatch):
    client = _dashboard_client()
    monkeypatch.setattr(
        dashboard_module,
        "_kiro_get",
        lambda path: {
            "total": 1,
            "available": 1,
            "currentId": 1,
            "credentials": [
                {
                    "id": 1,
                    "email": "User_Example@Example.com",
                    "successCount": 0,
                    "failureCount": 0,
                    "refreshFailureCount": 0,
                }
            ],
        },
    )
    monkeypatch.setattr(
        dashboard_module,
        "get_account_usage_counts",
        lambda: {
            "user_example@example.com": {
                "successCount": 4,
                "failureCount": 1,
                "requestCount": 5,
                "lastUsedAt": "2026-07-04T00:00:00+00:00",
            }
        },
    )

    response = client.get("/dashboard/api/accounts")

    assert response.status_code == 200
    account = response.json()["credentials"][0]
    assert account["successCount"] == 4
    assert account["gatewaySuccessCount"] == 4
    assert account["gatewayFailureCount"] == 1
    assert account["gatewayRequestCount"] == 5
