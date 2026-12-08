from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx

from .errors import GmpayApiError
from .models import (
    AssetOption,
    GmpayCheckoutCounter,
    GmpayManualPaymentResult,
    GmpayOrderStatus,
    GmpayPublicConfig,
    GmpayStatus,
    SupportedNetworkAssets,
    TokenDetails,
    normalize_timestamp_ms,
)


def _to_decimal(value: Any, *, field_name: str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    if isinstance(value, str) and value.strip():
        return Decimal(value.strip())
    if isinstance(value, float):
        return Decimal(str(value))
    if value is None:
        return Decimal("0")
    raise ValueError(f"Invalid decimal value for {field_name}: {value!r}")


def _parse_counter(data: dict[str, Any]) -> GmpayCheckoutCounter:
    return GmpayCheckoutCounter(
        trade_id=str(data["trade_id"]),
        amount=_to_decimal(data.get("amount", 0), field_name="amount"),
        actual_amount=_to_decimal(data.get("actual_amount", 0), field_name="actual_amount"),
        token=str(data.get("token", "") or "").upper(),
        currency=str(data.get("currency", "") or "").upper(),
        receive_address=str(data.get("receive_address", "") or ""),
        network=str(data.get("network", "") or "").lower(),
        status=GmpayOrderStatus(int(data["status"])),
        payment_type=str(data.get("payment_type", "") or "").lower(),
        expiration_time_ms=normalize_timestamp_ms(int(data.get("expiration_time", 0) or 0)),
        redirect_url=str(data.get("redirect_url", "") or ""),
        merchant_home_url=str(data.get("merchant_home_url", "") or ""),
        payment_url=str(data.get("payment_url", "") or ""),
        created_at_ms=normalize_timestamp_ms(int(data.get("created_at", 0) or 0)),
        server_time_ms=normalize_timestamp_ms(int(data.get("server_time", 0) or 0)),
        is_selected=bool(data.get("is_selected", False)),
    )


class GmpayCashierClient:
    """HTTP client for GMPay / EPUSDT's public cashier endpoints.

    Endpoints implemented against https://github.com/GMWalletApp/epusdt:
    - GET  /payments/gmpay/v1/config[?trade_id={trade_id}]
    - GET  /pay/checkout-counter-resp/{trade_id}
    - POST /pay/switch-network
    - GET  /pay/check-status/{trade_id}[?checkout=true]
    - POST /pay/submit-tx-hash/{trade_id}
    """

    def __init__(
        self,
        origin: str,
        *,
        timeout: float = 15.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        normalized = origin.strip().rstrip("/")
        if not normalized:
            raise ValueError("GMPay origin must not be empty")
        self.origin = normalized
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=timeout)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> GmpayCashierClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _request_data(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.origin}{path}"
        headers = {"Accept": "application/json"}
        if json_body is not None:
            headers["Content-Type"] = "application/json"

        response = self._client.request(
            method,
            url,
            params=params,
            json=json_body,
            headers=headers,
        )
        try:
            # Preserve exact decimal representation for actual_amount / amount.
            payload = json.loads(response.text, parse_float=Decimal)
        except ValueError:
            payload = None

        if not isinstance(payload, dict):
            raise GmpayApiError(
                f"GMPay API {method} {path} returned invalid JSON (HTTP {response.status_code})",
                http_status=response.status_code,
                request_id=response.headers.get("X-Request-ID"),
                body=response.text,
            )

        raw_code = payload.get("status_code")
        status_code = int(raw_code) if isinstance(raw_code, int) else None
        message = str(payload.get("message") or response.reason_phrase or "GMPay request failed")
        request_id = payload.get("request_id") or response.headers.get("X-Request-ID")

        if response.status_code >= 400 or status_code != 200:
            raise GmpayApiError(
                f"GMPay API {method} {path} failed (http={response.status_code}, status_code={status_code}): {message}",
                http_status=response.status_code,
                status_code=status_code,
                request_id=str(request_id) if request_id is not None else None,
                body=payload,
            )

        data = payload.get("data")
        if not isinstance(data, dict):
            raise GmpayApiError(
                f"GMPay API {method} {path} returned non-object data payload",
                http_status=response.status_code,
                status_code=status_code,
                request_id=str(request_id) if request_id is not None else None,
                body=payload,
            )
        return data

    def get_public_config(self, trade_id: str | None = None) -> GmpayPublicConfig:
        """Fetch supported on-chain assets and hosted payment config.

        Passing ``trade_id`` filters ``supported_assets`` to those payable for the
        specific order's currency and amount (matching EPUSDT's cashier behavior).
        """
        params = {"trade_id": trade_id.strip()} if trade_id and trade_id.strip() else None
        data = self._request_data("GET", "/payments/gmpay/v1/config", params=params)

        supported_assets: list[SupportedNetworkAssets] = []
        for entry in data.get("supported_assets") or []:
            if not isinstance(entry, dict):
                continue
            network = str(entry.get("network", "") or "").lower().strip()
            if not network:
                continue
            display_name = str(entry.get("display_name") or network).strip()
            tokens = tuple(
                str(sym).upper().strip()
                for sym in (entry.get("tokens") or [])
                if str(sym).strip()
            )
            raw_details = entry.get("token_details") or {}
            token_details: dict[str, TokenDetails] = {}
            if isinstance(raw_details, dict):
                for sym, detail in raw_details.items():
                    if not isinstance(detail, dict):
                        continue
                    token_details[str(sym).upper().strip()] = TokenDetails(
                        contract_address=str(detail.get("contract_address", "") or ""),
                        decimals=int(detail.get("decimals", 0) or 0),
                    )
            supported_assets.append(
                SupportedNetworkAssets(
                    network=network,
                    display_name=display_name,
                    tokens=tokens,
                    token_details=token_details,
                )
            )

        okpay = data.get("okpay") if isinstance(data.get("okpay"), dict) else {}
        xlayer = data.get("xlayer") if isinstance(data.get("xlayer"), dict) else {}

        return GmpayPublicConfig(
            supported_assets=tuple(supported_assets),
            okpay_enabled=bool(okpay.get("enabled", False)),
            okpay_allow_tokens=tuple(
                str(sym).upper().strip()
                for sym in (okpay.get("allow_tokens") or [])
                if str(sym).strip()
            ),
            xlayer_enabled=bool(xlayer.get("enabled", False)),
            xlayer_allow_tokens=tuple(
                str(sym).upper().strip()
                for sym in (xlayer.get("allow_tokens") or [])
                if str(sym).strip()
            ),
            version=str(data.get("version", "") or ""),
            raw=data,
        )

    def list_supported_assets(
        self,
        trade_id: str | None = None,
        *,
        include_hosted: bool = False,
    ) -> list[AssetOption]:
        """Return a flat list of selectable assets for the cashier or a specific trade_id."""
        return self.get_public_config(trade_id=trade_id).list_assets(
            include_hosted=include_hosted
        )

    def get_checkout_counter(self, trade_id: str) -> GmpayCheckoutCounter:
        """Fetch checkout counter details via GET /pay/checkout-counter-resp/{trade_id}."""
        safe_id = quote(trade_id.strip(), safe="")
        data = self._request_data("GET", f"/pay/checkout-counter-resp/{safe_id}")
        return _parse_counter(data)

    def switch_network(
        self,
        parent_trade_id: str,
        *,
        network: str,
        token: str,
    ) -> GmpayCheckoutCounter:
        """Select or switch the payment asset via POST /pay/switch-network.

        Important: ``parent_trade_id`` must be the parent order's ``trade_id``
        (parsed from Misebako's ``checkoutUrl``), not a sub-order ``trade_id``.
        """
        data = self._request_data(
            "POST",
            "/pay/switch-network",
            json_body={
                "trade_id": parent_trade_id.strip(),
                "token": token.strip().upper(),
                "network": network.strip().lower(),
            },
        )
        return _parse_counter(data)

    def check_status(self, trade_id: str, *, checkout: bool = True) -> GmpayStatus:
        """Check current payment status via GET /pay/check-status/{trade_id}."""
        safe_id = quote(trade_id.strip(), safe="")
        params = {"checkout": "true"} if checkout else None
        data = self._request_data("GET", f"/pay/check-status/{safe_id}", params=params)
        return GmpayStatus(
            trade_id=str(data["trade_id"]),
            status=GmpayOrderStatus(int(data["status"])),
            redirect_url=str(data.get("redirect_url", "") or ""),
        )

    def submit_tx_hash(
        self,
        trade_id: str,
        block_transaction_id: str,
    ) -> GmpayManualPaymentResult:
        """Submit an on-chain transaction hash via POST /pay/submit-tx-hash/{trade_id}."""
        tx_hash = block_transaction_id.strip()
        if not tx_hash:
            raise ValueError("block_transaction_id must not be empty")
        safe_id = quote(trade_id.strip(), safe="")
        data = self._request_data(
            "POST",
            f"/pay/submit-tx-hash/{safe_id}",
            json_body={"block_transaction_id": tx_hash},
        )
        return GmpayManualPaymentResult(
            trade_id=str(data["trade_id"]),
            status=GmpayOrderStatus(int(data["status"])),
            block_transaction_id=str(data.get("block_transaction_id", tx_hash)),
        )
