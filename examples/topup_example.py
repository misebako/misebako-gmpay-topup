from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

import httpx

from misebako_gmpay_topup import (
    AssetOption,
    GmpayCheckoutCounter,
    PaymentExecutionNotImplementedError,
    PaymentInstruction,
    create_topup_checkout,
    execute_payment,
    select_asset_and_get_payment_instruction,
)


def _interactive_select(
    assets: tuple[AssetOption, ...] | list[AssetOption],
    counter: GmpayCheckoutCounter | None,
) -> AssetOption:
    if counter is not None:
        print(
            f"\nGMPay order {counter.trade_id} "
            f"({counter.amount} {counter.currency}, status={counter.status.name})"
        )
    print("Available GMPay assets:")
    for idx, asset in enumerate(assets, start=1):
        contract = asset.contract_address or "native"
        decimals = asset.decimals if asset.decimals is not None else "-"
        print(
            f"  [{idx}] {asset.display_name} ({asset.network}) / {asset.token} "
            f"[contract={contract}, decimals={decimals}]"
        )

    while True:
        raw = input(f"Select asset [1-{len(assets)}]: ").strip()
        if raw.isdigit():
            choice = int(raw)
            if 1 <= choice <= len(assets):
                return assets[choice - 1]
        print("Invalid selection, please enter a valid number.")


def _build_demo_clients() -> tuple[httpx.Client, httpx.Client]:
    def misebako_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/topups" and request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "id": "demo-topup-0000-0000-000000000001",
                    "checkoutUrl": "https://pay.demo.invalid/pay/checkout-counter/demoTrade2026",
                    "credited": False,
                },
            )
        return httpx.Response(404, json={"code": "not_found"})

    def gmpay_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/pay/checkout-counter-resp/demoTrade2026":
            return httpx.Response(
                200,
                json={
                    "status_code": 200,
                    "message": "success",
                    "data": {
                        "trade_id": "demoTrade2026",
                        "amount": 10.0,
                        "actual_amount": 0,
                        "token": "",
                        "currency": "USD",
                        "receive_address": "",
                        "network": "",
                        "status": 4,
                        "payment_type": "gmpay",
                        "expiration_time": 1765173600000,
                        "redirect_url": "https://shop.demo.invalid/workspace",
                        "payment_url": "",
                        "created_at": 1765172700000,
                        "server_time": 1765172702000,
                        "is_selected": False,
                    },
                },
            )
        if request.url.path == "/payments/gmpay/v1/config":
            return httpx.Response(
                200,
                json={
                    "status_code": 200,
                    "message": "success",
                    "data": {
                        "supported_assets": [
                            {
                                "network": "tron",
                                "display_name": "TRON",
                                "tokens": ["USDT"],
                                "token_details": {
                                    "USDT": {
                                        "contract_address": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
                                        "decimals": 6,
                                    }
                                },
                            },
                            {
                                "network": "arbitrum",
                                "display_name": "Arbitrum One",
                                "tokens": ["USDT", "ETH"],
                                "token_details": {
                                    "USDT": {
                                        "contract_address": "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9",
                                        "decimals": 6,
                                    },
                                    "ETH": {
                                        "contract_address": "",
                                        "decimals": 18,
                                    },
                                },
                            },
                        ],
                        "okpay": {"enabled": False, "allow_tokens": []},
                        "xlayer": {"enabled": False, "allow_tokens": []},
                        "version": "v1.4.0",
                    },
                },
            )
        if request.url.path == "/pay/switch-network":
            body: dict[str, Any] = json.loads(request.content.decode("utf-8"))
            network = str(body["network"]).lower()
            token = str(body["token"]).upper()
            demo_targets = {
                ("tron", "USDT"): ("TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE", 10.0017),
                ("arbitrum", "USDT"): ("0x71C7656EC7ab88b098defB751B7401B5f6d8976F", 10.0023),
                ("arbitrum", "ETH"): ("0x71C7656EC7ab88b098defB751B7401B5f6d8976F", 0.003142),
            }
            address, actual_amount = demo_targets[(network, token)]
            return httpx.Response(
                200,
                json={
                    "status_code": 200,
                    "message": "success",
                    "data": {
                        "trade_id": "demoTrade2026",
                        "amount": 10.0,
                        "actual_amount": actual_amount,
                        "token": token,
                        "currency": "USD",
                        "receive_address": address,
                        "network": network,
                        "status": 1,
                        "payment_type": "gmpay",
                        "expiration_time": 1765173600000,
                        "redirect_url": "https://shop.demo.invalid/workspace",
                        "payment_url": "",
                        "created_at": 1765172700000,
                        "server_time": 1765172703000,
                        "is_selected": False,
                    },
                },
            )
        return httpx.Response(404, json={"status_code": 10008, "message": "order does not exist"})

    return (
        httpx.Client(transport=httpx.MockTransport(misebako_handler)),
        httpx.Client(transport=httpx.MockTransport(gmpay_handler)),
    )


def _print_instruction(instruction: PaymentInstruction) -> None:
    print("\n=== GMPay Payment Instruction ===")
    print(f"Misebako TopUp ID : {instruction.topup_id}")
    print(f"GMPay Trade ID    : {instruction.trade_id} (parent={instruction.parent_trade_id})")
    print(f"Network / Token   : {instruction.network} / {instruction.token}")
    print(f"Contract Address  : {instruction.contract_address or '(native)'}")
    print(f"Token Decimals    : {instruction.decimals}")
    print(f"Fiat Amount       : {instruction.fiat_amount} {instruction.fiat_currency}")
    print(f"Receive Address   : {instruction.receive_address}")
    print(f"Actual Pay Amount : {instruction.actual_amount_str} {instruction.token}")
    print(f"Expires At (UTC)  : {instruction.expires_at}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Example: create a Misebako GMPay top-up, choose an asset, and print payment address & amount."
    )
    parser.add_argument("--base-url", default=os.environ.get("MISEBAKO_BASE_URL"))
    parser.add_argument("--api-key", default=os.environ.get("MISEBAKO_API_KEY"))
    parser.add_argument("--amount-minor", type=int, default=1000, help="Amount in base-currency minor units")
    parser.add_argument("--provider", default="gmpay", help="Misebako payment provider id (or 'auto')")
    parser.add_argument("--network", help="Target GMPay network, e.g. tron, arbitrum")
    parser.add_argument("--token", help="Target GMPay token, e.g. USDT, ETH")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run locally against mocked Misebako + GMPay responses without live credentials",
    )
    args = parser.parse_args(argv)

    misebako_http: httpx.Client | None = None
    gmpay_http: httpx.Client | None = None
    try:
        if args.demo:
            base_url = "https://shop.demo.invalid"
            api_key = "mbk_demo_key"
            misebako_http, gmpay_http = _build_demo_clients()
            if not args.network and not args.token:
                args.network = "tron"
                args.token = "USDT"
        else:
            if not args.base_url or not args.api_key:
                parser.error(
                    "Pass --base-url and --api-key (or set MISEBAKO_BASE_URL / MISEBAKO_API_KEY), "
                    "or use --demo."
                )
            base_url = args.base_url
            api_key = args.api_key

        provider = None if args.provider == "auto" else args.provider

        # 1. Create Misebako top-up order via POST /api/v1/topups
        checkout = create_topup_checkout(
            base_url,
            api_key,
            args.amount_minor,
            provider=provider,
            http_client=misebako_http,
        )
        print(
            f"Created top-up {checkout.topup_id} -> GMPay checkout {checkout.checkout_url}"
        )

        # 2. Fetch GMPay assets, select one, and retrieve receive_address + exact actual_amount
        if args.network or args.token:
            instruction = select_asset_and_get_payment_instruction(
                checkout,
                network=args.network,
                token=args.token,
                http_client=gmpay_http,
            )
        else:
            instruction = select_asset_and_get_payment_instruction(
                checkout,
                selector=_interactive_select,
                http_client=gmpay_http,
            )

        _print_instruction(instruction)

        # 3. Actual payment execution is intentionally left unimplemented
        try:
            execute_payment(instruction)
        except PaymentExecutionNotImplementedError as exc:
            print(f"\n[Payment stub] {exc}")
        return 0
    finally:
        if misebako_http is not None:
            misebako_http.close()
        if gmpay_http is not None:
            gmpay_http.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
