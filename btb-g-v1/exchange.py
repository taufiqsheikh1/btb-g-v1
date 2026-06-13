"""
exchange.py — Shared module for Bybit API wrappers with retries and error handling.
"""

import requests
import time

BASE_URL = "https://api.bybit.com"

def get_klines(symbol, interval, limit=50, retries=3):
    for attempt in range(retries):
        try:
            r = requests.get(f"{BASE_URL}/v5/market/kline", params={
                "category": "linear", "symbol": symbol,
                "interval": interval, "limit": limit,
            }, timeout=10)
            r.raise_for_status()
            data = r.json()
            if data.get("retCode", 0) != 0:
                raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
            raw = data["result"]["list"]
            candles = []
            for row in reversed(raw):
                candles.append({
                    "time": int(row[0]), "open": float(row[1]),
                    "high": float(row[2]), "low": float(row[3]),
                    "close": float(row[4]), "volume": float(row[5]),
                })
            return candles
        except Exception as e:
            print(f"  ⚠️ get_klines attempt {attempt + 1} failed for {symbol}/{interval}: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"get_klines failed for {symbol}/{interval} after {retries} attempts.")


def get_orderbook(symbol, limit=20, retries=3):
    for attempt in range(retries):
        try:
            r = requests.get(f"{BASE_URL}/v5/market/orderbook", params={
                "category": "linear", "symbol": symbol, "limit": limit,
            }, timeout=10)
            r.raise_for_status()
            data = r.json()
            if data.get("retCode", 0) != 0:
                raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
            return data["result"]
        except Exception as e:
            print(f"  ⚠️ get_orderbook attempt {attempt + 1} failed for {symbol}: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"get_orderbook failed for {symbol} after {retries} attempts.")


def get_ticker(symbol, retries=3):
    for attempt in range(retries):
        try:
            r = requests.get(f"{BASE_URL}/v5/market/tickers", params={
                "category": "linear", "symbol": symbol,
            }, timeout=10)
            r.raise_for_status()
            data = r.json()
            if data.get("retCode", 0) != 0:
                raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
            return data["result"]["list"][0]
        except Exception as e:
            print(f"  ⚠️ get_ticker attempt {attempt + 1} failed for {symbol}: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"get_ticker failed for {symbol} after {retries} attempts.")


def get_recent_trades(symbol, limit=30, retries=3):
    for attempt in range(retries):
        try:
            r = requests.get(f"{BASE_URL}/v5/market/recent-trade", params={
                "category": "linear", "symbol": symbol, "limit": limit,
            }, timeout=10)
            r.raise_for_status()
            data = r.json()
            if data.get("retCode", 0) != 0:
                raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
            return data["result"]["list"]
        except Exception as e:
            print(f"  ⚠️ get_recent_trades attempt {attempt + 1} failed for {symbol}: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"get_recent_trades failed for {symbol} after {retries} attempts.")


def get_all_tickers(retries=3):
    for attempt in range(retries):
        try:
            r = requests.get(f"{BASE_URL}/v5/market/tickers",
                             params={"category": "linear"}, timeout=10)
            r.raise_for_status()
            data = r.json()
            if data.get("retCode", 0) != 0:
                raise ValueError(f"Bybit error {data.get('retCode')}: {data.get('retMsg')}")
            return data["result"]["list"]
        except Exception as e:
            print(f"  ⚠️ get_all_tickers attempt {attempt + 1} failed: {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"get_all_tickers failed after {retries} attempts.")


def get_instrument_info(symbol, session):
    r = session.get_instruments_info(category="linear", symbol=symbol)
    info = r["result"]["list"][0]
    lot = info["lotSizeFilter"]
    price_filter = info["priceFilter"]
    return {
        "min_qty": float(lot["minOrderQty"]),
        "qty_step": float(lot["qtyStep"]),
        "tick_size": float(price_filter["tickSize"])
    }


def get_wallet_balance_usdt(session):
    """Fetches real-time available and total wallet balance defensively from Unified Trading Account."""
    def safe_float(val, default=0.0):
        if val is None:
            return default
        val_str = str(val).strip()
        if not val_str or val_str == "":
            return default
        try:
            return float(val_str)
        except ValueError:
            return default

    try:
        r = session.get_wallet_balance(accountType="UNIFIED", coin="USDT")
        result_list = r.get("result", {}).get("list", [])
        if not result_list:
            return {"total_wallet_balance": 0.0, "available_balance": 0.0}

        account_data = result_list[0]
        coin_list = account_data.get("coin", [])
        
        total_balance = safe_float(account_data.get("totalWalletBalance"))
        avail_balance = safe_float(account_data.get("totalAvailableBalance", total_balance))
        
        if coin_list:
            coin_data = coin_list[0]
            coin_wallet = safe_float(coin_data.get("walletBalance"), total_balance)
            coin_avail = safe_float(coin_data.get("availableToWithdraw"), coin_wallet)
            
            if coin_wallet > 0.0:
                total_balance = coin_wallet
            if coin_avail > 0.0:
                avail_balance = coin_avail

        return {
            "total_wallet_balance": round(total_balance, 2),
            "available_balance": round(avail_balance, 2)
        }
    except Exception as e:
        print(f"⚠️ Failed to parse Unified wallet balance defensively: {e}")
        return {"total_wallet_balance": 0.0, "available_balance": 0.0}
