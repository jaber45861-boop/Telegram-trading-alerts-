"""LIVE verification of the real STON.fi / DeDust / TonAPI request formats.

Requires network access — run it MANUALLY (not part of the offline suite):

    python tests/test_live_endpoints.py

It exercises the exact URLs bot.py uses and reports the real HTTP statuses,
so endpoint changes (400/404/shape) are caught immediately:

  * GET https://api.ston.fi/v1/assets/{contract}
  * GET https://api.ston.fi/v1/pools/by_market/{a}/{b}
  * GET https://api.dedust.io/v2/pools
  * GET https://tonapi.io/v2/rates?tokens=ton&currencies=usd
  * TEP-64 checksum validation (VICX valid / FISH corrupt)
"""
import base64
import sys

import requests

STON = "https://api.ston.fi"
DEDUST = "https://api.dedust.io"
TONAPI = "https://tonapi.io"

USDT = "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs"
TON_ZERO = "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c"
VICX = "EQDVeLPpX51gUp-42otm3l0cqUkBsNHEt5Cbuy53CA3pkH76"      # valid checksum
FISH = "EQATcUc96sSGSCmsadSvUKdGwM1BMKS-HKCWGpK60xZGg1Bp"      # known-corrupt

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        failures.append(name)
        print(f"  FAIL {name} {detail}")


def get(url):
    try:
        r = requests.get(url, timeout=15)
        try:
            payload = r.json()
        except Exception:
            payload = None
        return r.status_code, payload, r.text[:200]
    except Exception as e:
        return None, None, type(e).__name__


def crc16(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def checksum_ok(addr: str) -> bool:
    try:
        raw = base64.urlsafe_b64decode(addr + "=" * (-len(addr) % 4))
        return len(raw) == 36 and crc16(raw[0:34]) == int.from_bytes(raw[34:36], "big")
    except Exception:
        return False


print("== 1) STON /v1/assets for a LISTED asset (USDt) ==")
status, payload, body = get(f"{STON}/v1/assets/{USDT}")
check("HTTP 200", status == 200, f"status={status} body={body}")
if isinstance(payload, dict):
    asset = payload.get("asset") or {}
    check("dex_price_usd present", bool(asset.get("dex_price_usd")), asset)
    check("decimals present", asset.get("decimals") is not None, asset)

print("== 2) STON /v1/assets for VICX (reported HTTP 400 in production) ==")
status, payload, body = get(f"{STON}/v1/assets/{VICX}")
print(f"  info real status = {status} body = {body}")
check("endpoint reachable (status in 200/400/404)", status in (200, 400, 404),
      f"status={status}")
if status == 200:
    print("  info VICX IS listed on STON.fi now")

print("== 3) STON /v1/pools/by_market USDT/TON (pair lookup) ==")
status, payload, body = get(f"{STON}/v1/pools/by_market/{USDT}/{TON_ZERO}")
check("HTTP 200", status == 200, f"status={status} body={body}")
pools = (payload or {}).get("pool_list") if isinstance(payload, dict) else None
check("pool_list non-empty", isinstance(pools, list) and len(pools) > 0,
      f"len={len(pools) if isinstance(pools, list) else 'n/a'}")
if isinstance(pools, list) and pools:
    p = pools[0]
    check("pool has reserve0/reserve1 + lp_total_supply_usd",
          "reserve0" in p and "reserve1" in p and "lp_total_supply_usd" in p,
          sorted(p.keys()))

print("== 4) STON /v1/pools/by_market VICX/TON (reported empty pool_list) ==")
status, payload, body = get(f"{STON}/v1/pools/by_market/{VICX}/{TON_ZERO}")
check("HTTP 200", status == 200, f"status={status}")
n = len((payload or {}).get("pool_list") or []) if isinstance(payload, dict) else -1
print(f"  info VICX pools found = {n}")

print("== 5) DeDust /v2/pools (full list) ==")
status, payload, body = get(f"{DEDUST}/v2/pools")
check("HTTP 200", status == 200, f"status={status} body={body}")
check("is a non-empty list", isinstance(payload, list) and len(payload) > 0,
      f"len={len(payload) if isinstance(payload, list) else 'n/a'}")
if isinstance(payload, list) and payload:
    p = payload[0]
    check("pool has assets + reserves", "assets" in p and "reserves" in p, sorted(p.keys()))
    usdt_pools = [
        x for x in payload
        if any(isinstance(a, dict) and a.get("address") == USDT
               for a in (x.get("assets") or []))
    ]
    print(f"  info pools with USDt counter = {len(usdt_pools)}")
    vicx_pools = [
        x for x in payload
        if any(isinstance(a, dict) and a.get("address") == VICX
               for a in (x.get("assets") or []))
    ]
    print(f"  info pools with VICX = {len(vicx_pools)}")

print("== 6) TonAPI /v2/rates (keyless TON/USD) ==")
status, payload, body = get(f"{TONAPI}/v2/rates?tokens=ton&currencies=usd")
check("HTTP 200", status == 200, f"status={status} body={body}")
if isinstance(payload, dict):
    rates = payload.get("rates") or {}
    ok = False
    for key, val in rates.items():
        if isinstance(val, dict) and str(key).lower() == "ton":
            try:
                ok = float((val.get("prices") or {}).get("USD") or 0) > 0
            except Exception:
                ok = False
    check("TON price > 0 under prices.USD", ok, rates)

print("== 7) TEP-64 checksums (offline logic, same as bot.py) ==")
check("VICX accepted", checksum_ok(VICX))
check("FISH rejected (corrupt)", not checksum_ok(FISH))
check("USDt accepted", checksum_ok(USDT))

print()
if failures:
    print(f"LIVE CHECKS FAILED: {len(failures)} -> {failures}")
    sys.exit(1)
print("LIVE ENDPOINT CHECKS PASSED ✅")
