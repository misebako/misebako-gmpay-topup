from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest

from misebako_gmpay_topup import (
    AssetOption,
    AssetSelectionError,
    CheckoutUrlError,
    GmpayApiError,
    GmpayCashierClient,
    GmpayOrderStatus,
    MisebakoApiError,
    MisebakoClient,
    PaymentExecutionNotImplementedError,
    PaymentInstruction,
    check_gmpay_status,
    execute_payment,
    parse_checkout_url,
    prepare_gmpay_topup,
    run_gmpay_topup,
    select_asset,
    select_asset_from_checkout_url,
    submit_gmpay_tx_hash,
)


def _json_response(
    payload: Any,
    *,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return httpx.Response(
        status_code=status_code,
        content=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
    )


def _sample_gmpay_config() -> dict[str, Any]:
    return {
        "status_code": 200,
        "message": "success",
        "data": {
            "supported_assets": [
                {
                    "network": "tron",
                    "display_name": "TRON",
                    "tokens": ["USDC", "USDT"],
                    "token_details": {
                        "USDT": {
                            "contract_address": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
                            "decimals": 6,
                        },
                        "USDC": {
                            "contract_address": "TEkxiTehnzSmSe2XqrBj4w32RUN966rdz8",
                            "decimals": 6,
                        },
                    },
                },
                {
                    "network": "arbitrum",
                    "display_name": "Arbitrum One",
                    "tokens": ["ETH", "USDT"],
                    "token_details": {
                        "ETH": {
                            "contract_address": "",
                            "decimals": 18,
                        },
                        "USDT": {
                            "contract_address": "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9",
                            "decimals": 6,
                        },
                    },
                },
            ],
            "okpay": {"enabled": True, "allow_tokens": ["USDT", "TRX"]},
            "xlayer": {"enabled": False, "allow_tokens": []},
            "site": {"cashier_name": "GMPay"},
            "epay": {"default_token": "", "default_currency": "cny", "default_network": ""},
            "version": "v1.4.0",
        },
        "request_id": "req-cfg-1",
    }


class TestCheckoutUrlAndMisebakoClient:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (
                "https://pay.example.com/pay/checkout-counter/3nQ9pL2xV7sK1mR8",
                ("https://pay.example.com", "3nQ9pL2xV7sK1mR8"),
            ),
            (
                "https://pay.example.com:8443/cashier/trade_abc-123",
                ("https://pay.example.com:8443", "trade_abc-123"),
            ),
            (
                "https://edge.example.com/checkout/edge_trade_99",
                ("https://edge.example.com", "edge_trade_99"),
            ),
        ],
    )
    def test_parse_checkout_url_variants(self, url: str, expected: tuple[str, str]) -> None:
        assert parse_checkout_url(url) == expected

    @pytest.mark.parametrize(
        "bad_url",
        [
            "ftp://pay.example.com/pay/checkout-counter/abc",
            "https://user:pass@pay.example.com/pay/checkout-counter/abc",
            "https://pay.example.com/unknown/abc",
            "not-a-url",
        ],
    )
    def test_parse_checkout_url_rejects_invalid(self, bad_url: str) -> None:
        with pytest.raises(CheckoutUrlError):
            parse_checkout_url(bad_url)

    def test_misebako_client_wallet_methods_topups(self) -> None:
        seen: list[tuple[str, str, dict[str, str], Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8")) if request.content else None
            seen.append((request.method, str(request.url), dict(request.headers), body))
            assert request.headers["authorization"] == "Bearer mbk_test_key"

            if request.url.path == "/api/v1/wallet":
                return _json_response(
                    {
                        "currency": "USD",
                        "available": "2500",
                        "frozen": "100",
                        "balances": [{"currency": "USD", "available": "2500", "frozen": "100"}],
                    }
                )
            if request.url.path == "/api/v1/payment-methods":
                assert request.url.params.get("scene") == "topup"
                return _json_response(
                    {
                        "methods": [
                            {
                                "id": "stripe",
                                "name": "Stripe",
                                "presentation": "redirect",
                                "allowTopUp": True,
                            },
                            {
                                "id": "gmpay_crypto",
                                "name": "Crypto (GMPay)",
                                "presentation": "redirect",
                                "allowTopUp": True,
                                "minAmountMinor": "100",
                                "maxAmountMinor": "500000",
                            },
                        ]
                    }
                )
            if request.url.path == "/api/v1/topups" and request.method == "POST":
                assert request.headers["idempotency-key"] == "topup-custom-0001"
                assert body == {"amountMinor": "1000", "provider": "gmpay_crypto"}
                return _json_response(
                    {
                        "id": "11111111-2222-3333-4444-555555555555",
                        "checkoutUrl": "https://pay.example.com/pay/checkout-counter/tradeParent01",
                        "credited": False,
                    }
                )
            if request.url.path == "/api/v1/topups" and request.method == "GET":
                return _json_response(
                    {
                        "items": [
                            {
                                "id": "11111111-2222-3333-4444-555555555555",
                                "provider": "gmpay_crypto",
                                "method": "Crypto (GMPay)",
                                "amountMinor": "1000",
                                "currency": "USD",
                                "createdAt": "2026-12-08T05:00:00.000Z",
                                "expiresAt": "2026-12-08T05:15:00.000Z",
                                "status": "PENDING",
                            }
                        ],
                        "older": None,
                        "newer": None,
                    }
                )
            raise AssertionError(f"Unexpected request: {request.method} {request.url}")

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        with MisebakoClient("https://shop.example.com/", "mbk_test_key", http_client=http_client) as client:
            wallet = client.get_wallet()
            assert wallet.currency == "USD"
            assert wallet.available_minor == 2500
            assert wallet.frozen_minor == 100

            gmpay_methods = client.list_gmpay_methods()
            assert [m.id for m in gmpay_methods] == ["gmpay_crypto"]
            assert gmpay_methods[0].min_amount_minor == 100

            checkout = client.create_topup(
                1000,
                provider="gmpay_crypto",
                idempotency_key="topup-custom-0001",
            )
            assert checkout.topup_id == "11111111-2222-3333-4444-555555555555"
            assert checkout.gmpay_origin == "https://pay.example.com"
            assert checkout.parent_trade_id == "tradeParent01"

            history = client.list_topups(status="UNCREDITED")
            assert len(history.items) == 1
            assert history.items[0].status == "PENDING"
        http_client.close()

    def test_misebako_problem_error_and_validation(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return _json_response(
                {
                    "type": "about:blank",
                    "title": "Payment amount below minimum",
                    "status": 422,
                    "code": "payment_amount_below_min",
                    "requestId": "req-mbk-422",
                },
                status_code=422,
            )

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        with MisebakoClient("https://shop.example.com", "mbk_key", http_client=http_client) as client:
            with pytest.raises(ValueError, match="direct"):
                client.create_topup(1000, idempotency_key="direct:12345678")
            with pytest.raises(ValueError, match="amount_minor"):
                client.create_topup(0)
            with pytest.raises(MisebakoApiError) as exc_info:
                client.create_topup(50)
            assert exc_info.value.http_status == 422
            assert exc_info.value.code == "payment_amount_below_min"
            assert exc_info.value.request_id == "req-mbk-422"
        http_client.close()


class TestAssetSelection:
    def _assets(self) -> list[AssetOption]:
        return [
            AssetOption(
                network="tron",
                token="USDT",
                display_name="TRON",
                contract_address="TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
                decimals=6,
            ),
            AssetOption(
                network="tron",
                token="USDC",
                display_name="TRON",
                contract_address="TEkxiTehnzSmSe2XqrBj4w32RUN966rdz8",
                decimals=6,
            ),
            AssetOption(
                network="arbitrum",
                token="USDT",
                display_name="Arbitrum One",
                contract_address="0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9",
                decimals=6,
            ),
        ]

    def test_exact_case_insensitive_selection(self) -> None:
        chosen = select_asset(self._assets(), network="TRON", token="usdt")
        assert chosen.network == "tron"
        assert chosen.token == "USDT"
        assert chosen.decimals == 6

    def test_preferred_fallback_order(self) -> None:
        chosen = select_asset(
            self._assets(),
            preferred=[("solana", "USDC"), ("arbitrum", "USDT"), ("tron", "USDT")],
        )
        assert chosen.network == "arbitrum"
        assert chosen.token == "USDT"

    def test_ambiguous_filter_raises(self) -> None:
        with pytest.raises(AssetSelectionError, match="ambiguous"):
            select_asset(self._assets(), token="USDT")

    def test_custom_selector_canonicalizes_and_validates(self) -> None:
        chosen = select_asset(
            self._assets(),
            selector=lambda opts, _counter: AssetOption(
                network="tron", token="usdc", display_name="ignored"
            ),
        )
        assert chosen.contract_address == "TEkxiTehnzSmSe2XqrBj4w32RUN966rdz8"

        with pytest.raises(AssetSelectionError, match="not available"):
            select_asset(
                self._assets(),
                selector=lambda _opts, _counter: AssetOption(
                    network="solana", token="SOL", display_name="Solana"
                ),
            )


class TestEndToEndTopupWorkflow:
    def test_prepare_gmpay_topup_wait_select_returns_address_and_exact_decimal_amount(
        self,
    ) -> None:
        calls: list[str] = []

        def misebako_handler(request: httpx.Request) -> httpx.Response:
            calls.append(f"misebako:{request.method}:{request.url.path}")
            if request.url.path == "/api/v1/payment-methods":
                return _json_response(
                    {
                        "methods": [
                            {
                                "id": "gmpay",
                                "name": "GMPay",
                                "presentation": "redirect",
                                "allowTopUp": True,
                            }
                        ]
                    }
                )
            if request.url.path == "/api/v1/topups" and request.method == "POST":
                body = json.loads(request.content.decode("utf-8"))
                assert body == {"amountMinor": "1000", "provider": "gmpay"}
                return _json_response(
                    {
                        "id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                        "checkoutUrl": "https://pay.example.com/pay/checkout-counter/tradeWaitSelect1",
                        "credited": False,
                    }
                )
            raise AssertionError(f"Unexpected Misebako call: {request.url}")

        def gmpay_handler(request: httpx.Request) -> httpx.Response:
            calls.append(f"gmpay:{request.method}:{request.url.path}")
            if request.url.path == "/pay/checkout-counter-resp/tradeWaitSelect1":
                return _json_response(
                    {
                        "status_code": 200,
                        "message": "success",
                        "data": {
                            "trade_id": "tradeWaitSelect1",
                            "amount": 10.0,
                            "actual_amount": 0,
                            "token": "",
                            "currency": "USD",
                            "receive_address": "",
                            "network": "",
                            "status": 4,
                            "payment_type": "gmpay",
                            "expiration_time": 1765173600000,
                            "redirect_url": "https://shop.example.com/workspace",
                            "payment_url": "",
                            "created_at": 1765172700000,
                            "server_time": 1765172705000,
                            "is_selected": False,
                        },
                        "request_id": "req-counter-1",
                    }
                )
            if request.url.path == "/payments/gmpay/v1/config":
                assert request.url.params.get("trade_id") == "tradeWaitSelect1"
                return _json_response(_sample_gmpay_config())
            if request.url.path == "/pay/switch-network":
                body = json.loads(request.content.decode("utf-8"))
                assert body == {
                    "trade_id": "tradeWaitSelect1",
                    "token": "USDT",
                    "network": "tron",
                }
                # Raw JSON string with exact decimal actual_amount (10.0017)
                raw = (
                    '{"status_code":200,"message":"success","data":{'
                    '"trade_id":"tradeWaitSelect1",'
                    '"amount":10.00,'
                    '"actual_amount":10.0017,'
                    '"token":"USDT",'
                    '"currency":"USD",'
                    '"receive_address":"TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE",'
                    '"network":"tron",'
                    '"status":1,'
                    '"payment_type":"gmpay",'
                    '"expiration_time":1765173600000,'
                    '"redirect_url":"https://shop.example.com/workspace",'
                    '"payment_url":"",'
                    '"created_at":1765172700000,'
                    '"server_time":1765172706000,'
                    '"is_selected":false'
                    '},"request_id":"req-switch-1"}'
                )
                return httpx.Response(
                    200,
                    content=raw.encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
            raise AssertionError(f"Unexpected GMPay call: {request.url}")

        mbk_http = httpx.Client(transport=httpx.MockTransport(misebako_handler))
        gm_http = httpx.Client(transport=httpx.MockTransport(gmpay_handler))
        try:
            instruction = prepare_gmpay_topup(
                "https://shop.example.com",
                "mbk_secret_key",
                1000,
                provider=None,  # auto-discover GMPay provider
                network="tron",
                token="USDT",
                misebako_http_client=mbk_http,
                gmpay_http_client=gm_http,
            )
        finally:
            mbk_http.close()
            gm_http.close()

        assert instruction.topup_id == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        assert instruction.parent_trade_id == "tradeWaitSelect1"
        assert instruction.trade_id == "tradeWaitSelect1"
        assert instruction.network == "tron"
        assert instruction.token == "USDT"
        assert instruction.receive_address == "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE"
        assert instruction.payment_address == "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE"
        assert instruction.actual_amount == Decimal("10.0017")
        assert instruction.actual_amount_str == "10.0017"
        assert instruction.fiat_amount == Decimal("10.00")
        assert instruction.fiat_currency == "USD"
        assert instruction.contract_address == "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
        assert instruction.decimals == 6
        assert instruction.is_native_token is False
        assert instruction.status == GmpayOrderStatus.WAIT_PAY
        assert calls == [
            "misebako:GET:/api/v1/payment-methods",
            "misebako:POST:/api/v1/topups",
            "gmpay:GET:/pay/checkout-counter-resp/tradeWaitSelect1",
            "gmpay:GET:/payments/gmpay/v1/config",
            "gmpay:POST:/pay/switch-network",
        ]

    def test_switch_from_existing_wait_pay_creates_sub_order_preserving_parent_trade_id(
        self,
    ) -> None:
        def gmpay_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/pay/checkout-counter-resp/parentTrade99":
                return _json_response(
                    {
                        "status_code": 200,
                        "message": "success",
                        "data": {
                            "trade_id": "parentTrade99",
                            "amount": 50.0,
                            "actual_amount": 50.01,
                            "token": "USDT",
                            "currency": "USD",
                            "receive_address": "TExistingTronAddr",
                            "network": "tron",
                            "status": 1,
                            "payment_type": "gmpay",
                            "expiration_time": 1765173600000,
                            "is_selected": True,
                        },
                    }
                )
            if request.url.path == "/payments/gmpay/v1/config":
                return _json_response(_sample_gmpay_config())
            if request.url.path == "/pay/switch-network":
                body = json.loads(request.content.decode("utf-8"))
                assert body == {
                    "trade_id": "parentTrade99",
                    "token": "ETH",
                    "network": "arbitrum",
                }
                return _json_response(
                    {
                        "status_code": 200,
                        "message": "success",
                        "data": {
                            "trade_id": "subOrder77",
                            "amount": 50.0,
                            "actual_amount": 0.015432,
                            "token": "ETH",
                            "currency": "USD",
                            "receive_address": "0x1234567890abcdef1234567890abcdef12345678",
                            "network": "arbitrum",
                            "status": 1,
                            "payment_type": "gmpay",
                            "expiration_time": 1765173600000,
                            "is_selected": True,
                        },
                    }
                )
            raise AssertionError(f"Unexpected call: {request.url}")

        gm_http = httpx.Client(transport=httpx.MockTransport(gmpay_handler))
        try:
            instruction = select_asset_from_checkout_url(
                "https://pay.example.com/pay/checkout-counter/parentTrade99",
                network="arbitrum",
                token="ETH",
                http_client=gm_http,
            )
        finally:
            gm_http.close()

        assert instruction.parent_trade_id == "parentTrade99"
        assert instruction.trade_id == "subOrder77"
        assert instruction.receive_address == "0x1234567890abcdef1234567890abcdef12345678"
        assert instruction.actual_amount == Decimal("0.015432")
        assert instruction.is_native_token is True
        assert instruction.decimals == 18

    def test_already_selected_matching_asset_skips_switch_network(self) -> None:
        switched = False

        def gmpay_handler(request: httpx.Request) -> httpx.Response:
            nonlocal switched
            if request.url.path == "/pay/checkout-counter-resp/parentTrade10":
                return _json_response(
                    {
                        "status_code": 200,
                        "message": "success",
                        "data": {
                            "trade_id": "parentTrade10",
                            "amount": 20.0,
                            "actual_amount": 20.0025,
                            "token": "USDT",
                            "currency": "USD",
                            "receive_address": "TAlreadyAssignedAddr",
                            "network": "tron",
                            "status": 1,
                            "payment_type": "gmpay",
                            "expiration_time": 1765173600000,
                            "is_selected": True,
                        },
                    }
                )
            if request.url.path == "/payments/gmpay/v1/config":
                return _json_response(_sample_gmpay_config())
            if request.url.path == "/pay/switch-network":
                switched = True
                raise AssertionError("switch-network should not be called")
            raise AssertionError(f"Unexpected call: {request.url}")

        gm_http = httpx.Client(transport=httpx.MockTransport(gmpay_handler))
        try:
            instruction = select_asset_from_checkout_url(
                "https://pay.example.com/pay/checkout-counter/parentTrade10",
                network="tron",
                token="USDT",
                http_client=gm_http,
            )
        finally:
            gm_http.close()

        assert switched is False
        assert instruction.receive_address == "TAlreadyAssignedAddr"
        assert instruction.actual_amount == Decimal("20.0025")

    def test_run_gmpay_topup_default_payment_placeholder_and_custom_executor(self) -> None:
        def misebako_handler(_request: httpx.Request) -> httpx.Response:
            return _json_response(
                {
                    "id": "99999999-8888-7777-6666-555555555555",
                    "checkoutUrl": "https://pay.example.com/pay/checkout-counter/tradeHook1",
                    "credited": False,
                }
            )

        def gmpay_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/pay/checkout-counter-resp/tradeHook1":
                return _json_response(
                    {
                        "status_code": 200,
                        "message": "success",
                        "data": {
                            "trade_id": "tradeHook1",
                            "amount": 15.0,
                            "actual_amount": 0,
                            "token": "",
                            "currency": "USD",
                            "receive_address": "",
                            "network": "",
                            "status": 4,
                            "payment_type": "gmpay",
                            "expiration_time": 1765173600000,
                            "is_selected": False,
                        },
                    }
                )
            if request.url.path == "/payments/gmpay/v1/config":
                return _json_response(_sample_gmpay_config())
            if request.url.path == "/pay/switch-network":
                return _json_response(
                    {
                        "status_code": 200,
                        "message": "success",
                        "data": {
                            "trade_id": "tradeHook1",
                            "amount": 15.0,
                            "actual_amount": 15.0042,
                            "token": "USDT",
                            "currency": "USD",
                            "receive_address": "TReceiverAddress999",
                            "network": "tron",
                            "status": 1,
                            "payment_type": "gmpay",
                            "expiration_time": 1765173600000,
                            "is_selected": False,
                        },
                    }
                )
            raise AssertionError(f"Unexpected call: {request.url}")

        # 1) Default behavior: actual payment logic is left unimplemented
        mbk_http = httpx.Client(transport=httpx.MockTransport(misebako_handler))
        gm_http = httpx.Client(transport=httpx.MockTransport(gmpay_handler))
        try:
            with pytest.raises(PaymentExecutionNotImplementedError) as exc_info:
                run_gmpay_topup(
                    "https://shop.example.com",
                    "mbk_key",
                    1500,
                    network="tron",
                    token="USDT",
                    misebako_http_client=mbk_http,
                    gmpay_http_client=gm_http,
                )
            assert "TReceiverAddress999" in str(exc_info.value)
            assert "15.0042" in str(exc_info.value)
        finally:
            mbk_http.close()
            gm_http.close()

        # 2) Plugging in a custom payment executor receives the prepared instruction
        captured: list[PaymentInstruction] = []

        def fake_payer(instruction: PaymentInstruction) -> dict[str, str]:
            captured.append(instruction)
            return {"tx_hash": "0xdeadbeef"}

        mbk_http = httpx.Client(transport=httpx.MockTransport(misebako_handler))
        gm_http = httpx.Client(transport=httpx.MockTransport(gmpay_handler))
        try:
            result = run_gmpay_topup(
                "https://shop.example.com",
                "mbk_key",
                1500,
                network="tron",
                token="USDT",
                pay=fake_payer,
                misebako_http_client=mbk_http,
                gmpay_http_client=gm_http,
            )
        finally:
            mbk_http.close()
            gm_http.close()

        assert len(captured) == 1
        assert result.instruction.receive_address == "TReceiverAddress999"
        assert result.instruction.actual_amount == Decimal("15.0042")
        assert result.payment_result == {"tx_hash": "0xdeadbeef"}

    def test_status_check_tx_submit_and_gmpay_errors(self) -> None:
        def gmpay_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/pay/check-status/tradeStatus1":
                assert request.url.params.get("checkout") == "true"
                return _json_response(
                    {
                        "status_code": 200,
                        "message": "success",
                        "data": {
                            "trade_id": "tradeStatus1",
                            "status": 2,
                            "redirect_url": "https://shop.example.com/workspace",
                        },
                    }
                )
            if request.url.path == "/pay/submit-tx-hash/tradeStatus1":
                body = json.loads(request.content.decode("utf-8"))
                assert body == {"block_transaction_id": "0xabc123"}
                return _json_response(
                    {
                        "status_code": 200,
                        "message": "success",
                        "data": {
                            "trade_id": "tradeStatus1",
                            "status": 2,
                            "block_transaction_id": "0xabc123",
                        },
                    }
                )
            if request.url.path == "/pay/switch-network":
                return _json_response(
                    {
                        "status_code": 10016,
                        "message": "supported asset not found",
                        "data": None,
                        "request_id": "req-err-10016",
                    },
                    status_code=400,
                )
            raise AssertionError(f"Unexpected call: {request.url}")

        gm_http = httpx.Client(transport=httpx.MockTransport(gmpay_handler))
        try:
            url = "https://pay.example.com/pay/checkout-counter/tradeStatus1"
            status = check_gmpay_status(url, http_client=gm_http)
            assert status.status == GmpayOrderStatus.PAID
            assert status.redirect_url == "https://shop.example.com/workspace"

            submitted = submit_gmpay_tx_hash(url, "0xabc123", http_client=gm_http)
            assert submitted.status == GmpayOrderStatus.PAID
            assert submitted.block_transaction_id == "0xabc123"

            with GmpayCashierClient("https://pay.example.com", http_client=gm_http) as gmpay:
                with pytest.raises(GmpayApiError) as exc_info:
                    gmpay.switch_network("tradeStatus1", network="tron", token="DOGE")
                assert exc_info.value.status_code == 10016
                assert exc_info.value.http_status == 400
                assert exc_info.value.request_id == "req-err-10016"
        finally:
            gm_http.close()

    def test_execute_payment_placeholder_raises(self) -> None:
        instruction = PaymentInstruction(
            topup_id="topup-1",
            idempotency_key="topup-key-1234",
            provider="gmpay",
            requested_amount_minor=1000,
            checkout_url="https://pay.example.com/pay/checkout-counter/trade1",
            gmpay_origin="https://pay.example.com",
            parent_trade_id="trade1",
            trade_id="trade1",
            network="tron",
            token="USDT",
            receive_address="TTestAddr",
            actual_amount=Decimal("10.01"),
            fiat_amount=Decimal("10.00"),
            fiat_currency="USD",
            status=GmpayOrderStatus.WAIT_PAY,
            expiration_time_ms=1765173600000,
        )
        with pytest.raises(PaymentExecutionNotImplementedError):
            execute_payment(instruction)
