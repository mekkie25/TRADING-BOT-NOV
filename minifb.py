"""Minimal temporary cTrader Web API client for STEP 2 diagnostics.

Purpose: confirm whether the live cTrader account is reachable with the
credentials in trading-engine/.env, and return account facts + symbol specs
for EURUSD and the test pair (XAUUSD).

This is diagnostic-only: it is the smallest client I can write that hits the
same account/symbol endpoints the backtest route depends on. It is NOT used by
the project; the real connection path is in data/live_feed*.py.

cTrader Web API reference (for the endpoints used here):
- OAuth token: POST https://<host>/connect/v1/oauth/authorize
- Accounts: GET https://<host>/trading/v1/accounts
- Account: GET https://<host>/trading/v1/accounts/<id>
- Symbols: GET https://<host>/trading/v1/accounts/<id>/symbols
- Symbol: GET https://<host>/trading/v1/accounts/<id>/symbols/<name>
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomllib  # type: ignore[no-redef]


# ---------------------------------------------------------------------------
# Env / credentials (read from the same .env the project uses)
# ---------------------------------------------------------------------------
ENV = os.environ.get("CTRADER_ENV", "demo").strip()
ACCESS_TOKEN = os.environ.get("CTRADER_ACCESS_TOKEN")
ACCOUNT_ID = os.environ.get("CTRADER_ACCOUNT_ID")
CLIENT_ID = os.environ.get("CTRADER_CLIENT_ID")
SECRET = os.environ.get("CTRADER_SECRET")


# cTrader Web API host for the common cloud demo/live environments.
CTRADER_HOSTS = {
    "demo": "demo-api.ctrader.com",
    "live": "api.ctrader.com",
}


def _host() -> str:
    return CTRADER_HOSTS.get(ENV.lower(), CTRADER_HOSTS["demo"])


def _base_url() -> str:
    return f"https://{_host()}"


# ---------------------------------------------------------------------------
# OAuth token
# ---------------------------------------------------------------------------
def get_oauth_token() -> str:
    if ACCESS_TOKEN:
        return ACCESS_TOKEN
    if not (CLIENT_ID and SECRET):
        raise RuntimeError("CTRADER_CLIENT_ID and CTRADER_SECRET are required for OAuth.")
    url = f"{_base_url()}/connect/v1/oauth/authorize"
    payload = json.dumps({
        "clientId": CLIENT_ID,
        "secret": SECRET,
        "expiresIn": 3600,
        "grantType": "client_credentials",
        "scope": "",
    }).encode("utf-8")
    req = Request(url, data=payload, headers={
        "Content-Type": "application/json",
    })
    with urlopen(req, timeout=20) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    token = body.get("accessToken") or body.get("access_token")
    if not token:
        raise RuntimeError(f"Unexpected OAuth response: {body}")
    return token


# ---------------------------------------------------------------------------
# Accounts + account
# ---------------------------------------------------------------------------
def list_accounts(token: str) -> List[Dict[str, Any]]:
    url = f"{_base_url()}/trading/v1/accounts"
    req = Request(url, headers={"Authorization": f"Bearer {token}"})
    with urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_account(token: str, account_id: str) -> Dict[str, Any]:
    url = f"{_base_url()}/trading/v1/accounts/{account_id}"
    req = Request(url, headers={"Authorization": f"Bearer {token}"})
    with urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# Symbols
# ---------------------------------------------------------------------------
def list_symbols(token: str, account_id: str) -> List[Dict[str, Any]]:
    url = f"{_base_url()}/trading/v1/accounts/{account_id}/symbols"
    req = Request(url, headers={"Authorization": f"Bearer {token}"})
    with urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_symbol(token: str, account_id: str, name: str) -> Dict[str, Any]:
    url = f"{_base_url()}/trading/v1/accounts/{account_id}/symbols/{name}"
    req = Request(url, headers={"Authorization": f"Bearer {token}"})
    with urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------
def to_symbol_info(sym: Dict[str, Any], asset_map: Optional[Dict[str, int]]) -> Dict[str, Any]:
    """Shape a cTrader symbol payload the way the project's symbol-info object
    is checked in api.py (_validate_backtest_currency_asset_ids)."""
    quote_name = (sym.get("marginAsset") or {}).get("name")
    base_name = (sym.get("baseAsset") or {}).get("name")
    return {
        "symbol": sym.get("name"),
        "description": sym.get("description"),
        "bid": sym.get("bid"),
        "ask": sym.get("ask"),
        "digits": sym.get("digits"),
        "pointSize": sym.get("pointSize"),
        "pipPosition": sym.get("pipPosition"),
        "contractSize": sym.get("contractSize"),
        "lotSize": sym.get("lotSize"),
        "marginAssetName": quote_name,
        "baseAssetName": base_name,
        "base_asset_id": asset_map.get(base_name) if asset_map else None,
        "quote_asset_id": asset_map.get(quote_name) if asset_map else None,
    }


def to_asset_map(assets: List[Dict[str, Any]]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for a in assets:
        name = a.get("name")
        if name:
            out[name] = int(a.get("id", 0))
    return out


def main() -> None:
    print("=== cTrader diagnostics (minifb.py) ===")
    print("ENV:", ENV)
    print("host:", _host())
    print("CLIENT_ID present:", bool(CLIENT_ID), "ACCOUNT_ID present:", bool(ACCOUNT_ID))

    token = get_oauth_token()
    print("oauth token ok:", bool(token))

    accounts = list_accounts(token)
    print("accounts:", accounts[:3] if isinstance(accounts, list) else accounts)

    if not isinstance(accounts, list):
        print("ABORT: accounts endpoint did not return a list.")
        return

    if ACCOUNT_ID:
        account_id = ACCOUNT_ID
    else:
        match = next((a for a in accounts if str(a.get("id")) == ACCOUNT_ID or a.get("name") == ACCOUNT_ID), None)
        if match is None and accounts:
            match = accounts[0]
        account_id = str(match.get("id")) if match else None
    print("selected account_id:", account_id)

    account = get_account(token, account_id) if account_id else None
    print("account:", account)

    assets = account.get("assets") if isinstance(account, dict) else []
    asset_map = to_asset_map(assets)
    print("asset_map:", asset_map)

    symbols = list_symbols(token, account_id) if account_id else []
    print("symbols count:", len(symbols) if isinstance(symbols, list) else symbols)

    for name in ("EURUSD", "XAUUSD"):
        sym = get_symbol(token, account_id, name) if account_id else None
        info = to_symbol_info(sym, asset_map) if isinstance(sym, dict) else None
        print(name, "symbol_info:", info)


if __name__ == "__main__":
    main()
