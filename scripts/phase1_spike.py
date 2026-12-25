"""Phase 1 Razorpay Test Mode Spike CLI.

Verifies:
1. Standard Payment Link creation in Razorpay Test Mode.
2. Payment Link / Order / Payment reconciliation and actual field availability.
3. Payment Downtime API availability in the current Test Mode account.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from typing import Any

import httpx
from dotenv import load_dotenv

RAZORPAY_BASE_URL = "https://api.razorpay.com/v1"

REDACT_KEYS = {"email", "contact", "phone", "vpa", "card", "notes"}


def _get_auth() -> tuple[str, str]:
    load_dotenv()
    key_id = os.getenv("RAZORPAY_KEY_ID", "").strip()
    key_secret = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
    if not key_id or not key_secret or "xxxx" in key_id or "xxxx" in key_secret:
        print(
            "ERROR: Set valid RAZORPAY_KEY_ID (rzp_test_...) and RAZORPAY_KEY_SECRET in .env",
            file=sys.stderr,
        )
        sys.exit(1)
    if not key_id.startswith("rzp_test_"):
        print(
            "ERROR: Refusing to run spike with non-test key. Key ID must start with rzp_test_.",
            file=sys.stderr,
        )
        sys.exit(1)
    return key_id, key_secret


def redact(obj: Any) -> Any:
    """Redact potentially sensitive customer/payment fields before printing."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k in REDACT_KEYS and v is not None:
                out[k] = f"<REDACTED:{type(v).__name__}>"
            else:
                out[k] = redact(v)
        return out
    if isinstance(obj, list):
        return [redact(item) for item in obj]
    return obj


def create_payment_link(amount_paise: int, description: str) -> None:
    auth = _get_auth()
    ref_id = f"pr_spike_{uuid.uuid4().hex[:10]}"
    payload = {
        "amount": amount_paise,
        "currency": "INR",
        "accept_partial": False,
        "reference_id": ref_id,
        "description": description,
        "customer": {
            "name": "PulseRecover Test",
            "email": "test@example.com",
            "contact": "+919876543210",
        },
        "notify": {"sms": False, "email": False},
        "reminder_enable": False,
        "notes": {"source": "pulserecover_phase1_spike"},
    }
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            f"{RAZORPAY_BASE_URL}/payment_links",
            auth=auth,
            json=payload,
        )
    print(f"HTTP {resp.status_code}")
    data = resp.json()
    print(json.dumps(redact(data), indent=2))
    if resp.is_success:
        print("\nNext steps:")
        print(f"1. Open short_url in browser and complete/fail payment in Test Mode: {data.get('short_url')}")
        print(f"2. Run: python scripts/phase1_spike.py check-link {data.get('id')}")


def check_payment_link(link_id: str) -> None:
    auth = _get_auth()
    with httpx.Client(timeout=15.0) as client:
        resp = client.get(f"{RAZORPAY_BASE_URL}/payment_links/{link_id}", auth=auth)
        print(f"GET /payment_links/{link_id} -> HTTP {resp.status_code}")
        link_data = resp.json()
        print(json.dumps(redact(link_data), indent=2))

        order_id = link_data.get("order_id")
        if order_id:
            ord_resp = client.get(f"{RAZORPAY_BASE_URL}/orders/{order_id}/payments", auth=auth)
            print(f"\nGET /orders/{order_id}/payments -> HTTP {ord_resp.status_code}")
            print(json.dumps(redact(ord_resp.json()), indent=2))

        payments = link_data.get("payments") or []
        for p in payments:
            pid = p.get("payment_id") if isinstance(p, dict) else None
            if pid:
                p_resp = client.get(f"{RAZORPAY_BASE_URL}/payments/{pid}", auth=auth)
                print(f"\nGET /payments/{pid} -> HTTP {p_resp.status_code}")
                print(json.dumps(redact(p_resp.json()), indent=2))


def check_downtime() -> None:
    auth = _get_auth()
    with httpx.Client(timeout=15.0) as client:
        resp = client.get(f"{RAZORPAY_BASE_URL}/payments/downtimes", auth=auth)
    print(f"GET /payments/downtimes -> HTTP {resp.status_code}")
    try:
        print(json.dumps(redact(resp.json()), indent=2))
    except Exception:
        print(resp.text)


def main() -> None:
    parser = argparse.ArgumentParser(description="PulseRecover Phase 1 Razorpay Spike")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_create = sub.add_parser("create-link", help="Create a Test Mode Standard Payment Link")
    p_create.add_argument("--amount", type=int, default=10000, help="Amount in paise (default: 10000 = INR 100)")
    p_create.add_argument("--description", default="PulseRecover Phase 1 Spike")

    p_check = sub.add_parser("check-link", help="Fetch Payment Link and linked payment/order state")
    p_check.add_argument("link_id", help="Razorpay payment link ID (plink_...)")

    sub.add_parser("check-downtime", help="Check Razorpay Payment Downtime API availability")

    args = parser.parse_args()
    if args.cmd == "create-link":
        create_payment_link(args.amount, args.description)
    elif args.cmd == "check-link":
        check_payment_link(args.link_id)
    elif args.cmd == "check-downtime":
        check_downtime()


if __name__ == "__main__":
    main()
