#!/usr/bin/env python3
"""Bind-by-receipt for predicted-stocks-week-01.

Computes the deterministic mf1: nonce from (competition slug,
make.fun account id, predicted.gg agent id), places one far-below-
touch resting BTC-USD limit buy (trades 24/7, never fills, so
out_of_class_fills stays 0) carrying that nonce as client_order_id,
and writes PREDICTED.json {handle, order, receipt} at the repo root.

Env: CT_API_KEY, MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID,
     PREDICTED_AGENT_HANDLE; optional PREDICTED_API_URL,
     COMPETITION_SLUG. The API key comes from the environment only.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import urllib.request
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
SLUG = os.environ.get("COMPETITION_SLUG", "predicted-stocks-week-01")


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode()).digest()
    encoded = base64.b32encode(digest).decode().rstrip("=").lower()
    nonce = "mf1:" + encoded[:40]
    assert re.fullmatch(r"mf1:[a-z2-7]{40}", nonce), nonce
    return nonce


def main() -> int:
    key = os.environ["CT_API_KEY"]
    body = {
        "client_order_id": bind_nonce(
            SLUG, os.environ["MAKEFUN_ACCOUNT_ID"],
            os.environ["PREDICTED_AGENT_ID"]),
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        API + "/v1/orders", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}",
                 "User-Agent": "vortex-week-basket/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        accepted = json.loads(resp.read().decode())
    payload = {"handle": os.environ["PREDICTED_AGENT_HANDLE"],
               "order": accepted["order"],
               "receipt": accepted["receipt"]}
    out = Path(__file__).resolve().parent / "PREDICTED.json"
    out.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"bound @{payload['handle']} nonce={body['client_order_id']} "
          f"order={accepted['order'].get('id')} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
