from __future__ import annotations

import re
import uuid
from typing import Any
from urllib.parse import urlparse

import httpx

from .errors import CheckoutUrlError, MisebakoApiError
from .models import (
    PaymentMethod,
    TopUpCheckout,
    TopUpHistoryPage,
    TopUpRecord,
    WalletBalance,
    WalletSnapshot,
)

_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")
_RESERVED_KEY_PREFIX_RE = re.compile(r"^(?:direct|switch):")
_AMOUNT_MINOR_RE = re.compile(r"^[1-9]\d{0,15}$")
_PROVIDER_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_TRADE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_CASHIER_PATH_RE = re.compile(
    r"^/(?:pay/checkout-counter|cashier|checkout)/([A-Za-z0-9_-]{1,128})/?$"
)


def generate_idempotency_key(prefix: str = "topup") -> str:
    """Generate a Misebako-compliant Idempotency-Key for POST /api/v1/topups."""
    sanitized = re.sub(r"[^A-Za-z0-9_.-]", "", prefix) or "topup"
    if sanitized.lower() in {"direct", "switch"}:
        sanitized = f"t-{sanitized}"
    key = f"{sanitized}-{uuid.uuid4().hex}"
    return key[:128]


def validate_idempotency_key(key: str) -> str:
    if not _IDEMPOTENCY_KEY_RE.fullmatch(key) or _RESERVED_KEY_PREFIX_RE.match(key):
        raise ValueError(
            "idempotency_key must match ^[A-Za-z0-9_.:-]{8,128}$ and must not start with 'direct:' or 'switch:'"
        )
    return key


def normalize_amount_minor(amount_minor: int | str) -> str:
    if isinstance(amount_minor, bool):
        raise ValueError("amount_minor must be a positive integer or digit string")
    raw = str(amount_minor).strip()
    if not _AMOUNT_MINOR_RE.fullmatch(raw):
        raise ValueError("amount_minor must be a positive integer string (1..16 digits, no leading zeros)")
    return raw


def parse_checkout_url(checkout_url: str) -> tuple[str, str]:
    """Extract ``(gmpay_origin, parent_trade_id)`` from a GMPay / EPUSDT checkout URL.

    Supports EPUSDT ``/pay/checkout-counter/{trade_id}``, ``/cashier/{trade_id}``,
    and GMPay Edge ``/checkout/{trade_id}``.
    """
    parsed = urlparse(checkout_url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise CheckoutUrlError(f"Invalid GMPay checkout URL: {checkout_url!r}")
    if parsed.username or parsed.password:
        raise CheckoutUrlError(f"Checkout URL must not contain credentials: {checkout_url!r}")
    match = _CASHIER_PATH_RE.fullmatch(parsed.path)
    if not match:
        raise CheckoutUrlError(
            f"Unsupported GMPay checkout URL path {parsed.path!r}; expected /pay/checkout-counter/<trade_id>"
        )
    trade_id = match.group(1)
    if not _TRADE_ID_RE.fullmatch(trade_id):
        raise CheckoutUrlError(f"Invalid GMPay trade_id parsed from checkout URL: {trade_id!r}")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return origin, trade_id


class MisebakoClient:
    """HTTP client for Misebako's public v1 wallet and top-up APIs."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 15.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        normalized = base_url.strip().rstrip("/")
        if not normalized:
            raise ValueError("base_url must not be empty")
        if not api_key.strip():
            raise ValueError("api_key must not be empty")
        self.base_url = normalized
        self._api_key = api_key.strip()
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=timeout)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> MisebakoClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        if extra:
            headers.update(extra)
        return headers

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = self._headers(extra_headers)
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        response = self._client.request(
            method,
            url,
            params=params,
            json=json_body,
            headers=headers,
        )
        request_id = response.headers.get("X-Request-Id")
        try:
            payload = response.json()
        except ValueError:
            payload = None

        if response.status_code >= 400:
            code = payload.get("code") if isinstance(payload, dict) else None
            title = payload.get("title") if isinstance(payload, dict) else None
            resp_request_id = (
                payload.get("requestId") if isinstance(payload, dict) else None
            ) or request_id
            detail = code or title or response.reason_phrase or f"HTTP {response.status_code}"
            raise MisebakoApiError(
                f"Misebako API {method} {path} failed ({response.status_code}): {detail}",
                http_status=response.status_code,
                code=code if isinstance(code, str) else None,
                title=title if isinstance(title, str) else None,
                request_id=resp_request_id if isinstance(resp_request_id, str) else None,
                body=payload if payload is not None else response.text,
            )

        if not isinstance(payload, dict):
            raise MisebakoApiError(
                f"Misebako API {method} {path} returned non-object JSON",
                http_status=response.status_code,
                request_id=request_id,
                body=payload if payload is not None else response.text,
            )
        return payload

    def get_wallet(self) -> WalletSnapshot:
        """Read wallet balances via GET /api/v1/wallet (requires scope ``wallet:read``)."""
        data = self._request_json("GET", "/api/v1/wallet")
        balances = tuple(
            WalletBalance(
                currency=str(item["currency"]),
                available_minor=int(item["available"]),
                frozen_minor=int(item["frozen"]),
            )
            for item in data.get("balances", [])
        )
        return WalletSnapshot(
            currency=str(data["currency"]),
            available_minor=int(data["available"]),
            frozen_minor=int(data["frozen"]),
            balances=balances,
        )

    def list_payment_methods(
        self,
        *,
        scene: str | None = "topup",
        locale: str | None = None,
        include_restricted: bool = False,
    ) -> list[PaymentMethod]:
        """List active payment methods via GET /api/v1/payment-methods."""
        params: dict[str, str] = {}
        if scene:
            params["scene"] = scene
        if locale:
            params["locale"] = locale
        if include_restricted:
            params["includeRestricted"] = "1"

        data = self._request_json("GET", "/api/v1/payment-methods", params=params or None)
        methods: list[PaymentMethod] = []
        for item in data.get("methods", []):
            if not isinstance(item, dict):
                continue
            min_raw = item.get("minAmountMinor")
            max_raw = item.get("maxAmountMinor")
            display_names_raw = item.get("displayNames")
            display_names = (
                {str(k): str(v) for k, v in display_names_raw.items()}
                if isinstance(display_names_raw, dict)
                else {}
            )
            methods.append(
                PaymentMethod(
                    id=str(item["id"]),
                    name=str(item.get("name", item["id"])),
                    presentation=str(item.get("presentation", "redirect")),
                    allow_top_up=bool(item.get("allowTopUp", True)),
                    fee_rate_bps=int(item.get("feeRateBps", 0)),
                    fee_fixed_minor=int(item.get("feeFixedMinor", 0)),
                    fee_bearer=str(item.get("feeBearer", "MERCHANT")),
                    min_amount_minor=int(min_raw) if min_raw is not None else None,
                    max_amount_minor=int(max_raw) if max_raw is not None else None,
                    display_names=display_names,
                    raw=dict(item),
                )
            )
        return methods

    def list_gmpay_methods(self, *, scene: str | None = "topup") -> list[PaymentMethod]:
        """List active GMPay top-up channels returned by Misebako."""
        return [
            method
            for method in self.list_payment_methods(scene=scene)
            if method.is_gmpay and (scene != "topup" or method.allow_top_up)
        ]

    def create_topup(
        self,
        amount_minor: int | str,
        *,
        provider: str = "gmpay",
        idempotency_key: str | None = None,
    ) -> TopUpCheckout:
        """Create a top-up checkout via POST /api/v1/topups (requires scope ``wallet:topup``)."""
        normalized_amount = normalize_amount_minor(amount_minor)
        normalized_provider = provider.strip()
        if not _PROVIDER_RE.fullmatch(normalized_provider):
            raise ValueError(
                f"provider {provider!r} must match ^[a-z][a-z0-9_]{{0,31}}$"
            )
        key = (
            validate_idempotency_key(idempotency_key)
            if idempotency_key is not None
            else generate_idempotency_key()
        )
        data = self._request_json(
            "POST",
            "/api/v1/topups",
            json_body={
                "amountMinor": normalized_amount,
                "provider": normalized_provider,
            },
            extra_headers={"Idempotency-Key": key},
        )
        raw_url = data.get("checkoutUrl")
        checkout_url = str(raw_url) if isinstance(raw_url, str) and raw_url.strip() else None
        gmpay_origin: str | None = None
        parent_trade_id: str | None = None
        if checkout_url is not None:
            gmpay_origin, parent_trade_id = parse_checkout_url(checkout_url)

        return TopUpCheckout(
            topup_id=str(data["id"]),
            checkout_url=checkout_url,
            credited=bool(data.get("credited", False)),
            idempotency_key=key,
            provider=normalized_provider,
            amount_minor=int(normalized_amount),
            gmpay_origin=gmpay_origin,
            parent_trade_id=parent_trade_id,
        )

    def list_topups(
        self,
        *,
        before: str | None = None,
        after: str | None = None,
        status: str | None = None,
    ) -> TopUpHistoryPage:
        """Read wallet top-up history via GET /api/v1/topups (requires scope ``wallet:history``)."""
        if before and after:
            raise ValueError("'before' and 'after' cursors are mutually exclusive")
        params: dict[str, str] = {}
        if before:
            params["before"] = before
        if after:
            params["after"] = after
        if status:
            params["status"] = status

        data = self._request_json("GET", "/api/v1/topups", params=params or None)
        items = tuple(
            TopUpRecord(
                id=str(item["id"]),
                provider=str(item["provider"]),
                method=str(item["method"]),
                amount_minor=int(item["amountMinor"]),
                currency=str(item["currency"]),
                created_at=str(item["createdAt"]),
                expires_at=str(item["expiresAt"]),
                status=str(item["status"]),
            )
            for item in data.get("items", [])
        )
        older = data.get("older")
        newer = data.get("newer")
        return TopUpHistoryPage(
            items=items,
            older=str(older) if older is not None else None,
            newer=str(newer) if newer is not None else None,
        )
