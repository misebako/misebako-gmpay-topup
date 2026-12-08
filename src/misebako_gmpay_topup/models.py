from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import IntEnum
from typing import Any, Literal


def _format_decimal_plain(value: Decimal) -> str:
    """Format a Decimal without scientific notation and without trailing zero noise."""
    normalized = value.normalize()
    if normalized == 0:
        return "0"
    return format(normalized, "f")


def normalize_timestamp_ms(raw: int) -> int:
    """Normalize Unix timestamps that may be expressed in seconds or milliseconds to ms."""
    if raw <= 0:
        return 0
    if raw < 100_000_000_000:
        return raw * 1000
    return raw


def ms_to_datetime(timestamp_ms: int) -> datetime | None:
    """Convert a millisecond Unix timestamp into a UTC datetime, or None if unset."""
    if timestamp_ms <= 0:
        return None
    return datetime.fromtimestamp(timestamp_ms / 1000.0, tz=timezone.utc)


class GmpayOrderStatus(IntEnum):
    """EPUSDT / GMPay order statuses from src/model/mdb/orders_mdb.go."""

    WAIT_PAY = 1
    PAID = 2
    EXPIRED = 3
    WAIT_SELECT = 4
    CONFIRMING = 5
    MANUAL_REVIEW = 6


@dataclass(frozen=True, slots=True)
class WalletBalance:
    currency: str
    available_minor: int
    frozen_minor: int


@dataclass(frozen=True, slots=True)
class WalletSnapshot:
    currency: str
    available_minor: int
    frozen_minor: int
    balances: tuple[WalletBalance, ...]


@dataclass(frozen=True, slots=True)
class PaymentMethod:
    id: str
    name: str
    presentation: str
    allow_top_up: bool = True
    fee_rate_bps: int = 0
    fee_fixed_minor: int = 0
    fee_bearer: str = "MERCHANT"
    min_amount_minor: int | None = None
    max_amount_minor: int | None = None
    display_names: dict[str, str] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_gmpay(self) -> bool:
        return self.id == "gmpay" or self.id.startswith(("gmpay_", "gmpay-"))


@dataclass(frozen=True, slots=True)
class TopUpRecord:
    id: str
    provider: str
    method: str
    amount_minor: int
    currency: str
    created_at: str
    expires_at: str
    status: str


@dataclass(frozen=True, slots=True)
class TopUpHistoryPage:
    items: tuple[TopUpRecord, ...]
    older: str | None
    newer: str | None


@dataclass(frozen=True, slots=True)
class TopUpCheckout:
    """Result of POST /api/v1/topups parsed for GMPay cashier interaction."""

    topup_id: str
    checkout_url: str | None
    credited: bool
    idempotency_key: str
    provider: str
    amount_minor: int
    gmpay_origin: str | None = None
    parent_trade_id: str | None = None


@dataclass(frozen=True, slots=True)
class TokenDetails:
    contract_address: str
    decimals: int

    @property
    def is_native(self) -> bool:
        return self.contract_address == ""


@dataclass(frozen=True, slots=True)
class SupportedNetworkAssets:
    network: str
    display_name: str
    tokens: tuple[str, ...]
    token_details: dict[str, TokenDetails] = field(default_factory=dict)


AssetProviderKind = Literal["onchain", "okpay", "xlayer"]


@dataclass(frozen=True, slots=True)
class AssetOption:
    """A single selectable (network, token) asset offered by GMPay."""

    network: str
    token: str
    display_name: str
    contract_address: str | None = None
    decimals: int | None = None
    provider_kind: AssetProviderKind = "onchain"

    @property
    def is_onchain(self) -> bool:
        return self.provider_kind == "onchain"

    @property
    def is_native(self) -> bool:
        return self.is_onchain and self.contract_address == ""

    @property
    def key(self) -> str:
        return f"{self.network}:{self.token}"


@dataclass(frozen=True, slots=True)
class GmpayPublicConfig:
    supported_assets: tuple[SupportedNetworkAssets, ...]
    okpay_enabled: bool = False
    okpay_allow_tokens: tuple[str, ...] = ()
    xlayer_enabled: bool = False
    xlayer_allow_tokens: tuple[str, ...] = ()
    version: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def list_assets(self, *, include_hosted: bool = False) -> list[AssetOption]:
        options: list[AssetOption] = []
        for net in self.supported_assets:
            for symbol in net.tokens:
                detail = net.token_details.get(symbol)
                options.append(
                    AssetOption(
                        network=net.network,
                        token=symbol,
                        display_name=net.display_name,
                        contract_address=detail.contract_address if detail is not None else None,
                        decimals=detail.decimals if detail is not None else None,
                        provider_kind="onchain",
                    )
                )
        if include_hosted:
            if self.okpay_enabled:
                for symbol in self.okpay_allow_tokens:
                    options.append(
                        AssetOption(
                            network="okpay",
                            token=symbol.upper(),
                            display_name="OkPay",
                            provider_kind="okpay",
                        )
                    )
            if self.xlayer_enabled:
                for symbol in self.xlayer_allow_tokens:
                    options.append(
                        AssetOption(
                            network="xlayer",
                            token=symbol.upper(),
                            display_name="X Layer",
                            provider_kind="xlayer",
                        )
                    )
        return options


@dataclass(frozen=True, slots=True)
class GmpayCheckoutCounter:
    """Parsed response from GET /pay/checkout-counter-resp/{trade_id} or POST /pay/switch-network."""

    trade_id: str
    amount: Decimal
    actual_amount: Decimal
    token: str
    currency: str
    receive_address: str
    network: str
    status: GmpayOrderStatus
    payment_type: str
    expiration_time_ms: int
    redirect_url: str = ""
    merchant_home_url: str = ""
    payment_url: str = ""
    created_at_ms: int = 0
    server_time_ms: int = 0
    is_selected: bool = False

    @property
    def expires_at(self) -> datetime | None:
        return ms_to_datetime(self.expiration_time_ms)

    @property
    def created_at(self) -> datetime | None:
        return ms_to_datetime(self.created_at_ms)

    @property
    def server_time(self) -> datetime | None:
        return ms_to_datetime(self.server_time_ms)

    @property
    def actual_amount_str(self) -> str:
        return _format_decimal_plain(self.actual_amount)


@dataclass(frozen=True, slots=True)
class GmpayStatus:
    """Parsed response from GET /pay/check-status/{trade_id}."""

    trade_id: str
    status: GmpayOrderStatus
    redirect_url: str = ""


@dataclass(frozen=True, slots=True)
class GmpayManualPaymentResult:
    """Parsed response from POST /pay/submit-tx-hash/{trade_id}."""

    trade_id: str
    status: GmpayOrderStatus
    block_transaction_id: str


@dataclass(frozen=True, slots=True)
class PaymentInstruction:
    """Resolved GMPay payment details after creating a Misebako top-up and selecting an asset.

    Key payment fields returned from GMPay:
    - ``receive_address`` (alias ``payment_address``): receiving wallet address to transfer to
    - ``actual_amount`` (and ``actual_amount_str``): exact crypto amount required by GMPay
    """

    topup_id: str
    idempotency_key: str
    provider: str
    requested_amount_minor: int
    checkout_url: str
    gmpay_origin: str
    parent_trade_id: str
    trade_id: str
    network: str
    token: str
    receive_address: str
    actual_amount: Decimal
    fiat_amount: Decimal
    fiat_currency: str
    status: GmpayOrderStatus
    expiration_time_ms: int
    contract_address: str | None = None
    decimals: int | None = None
    provider_kind: AssetProviderKind = "onchain"
    payment_url: str = ""
    raw_counter: GmpayCheckoutCounter | None = None

    @property
    def payment_address(self) -> str:
        """Alias for ``receive_address``."""
        return self.receive_address

    @property
    def actual_amount_str(self) -> str:
        """Exact decimal string for ``actual_amount`` without scientific notation."""
        return _format_decimal_plain(self.actual_amount)

    @property
    def is_native_token(self) -> bool:
        return self.provider_kind == "onchain" and self.contract_address == ""

    @property
    def expires_at(self) -> datetime | None:
        return ms_to_datetime(self.expiration_time_ms)


@dataclass(frozen=True, slots=True)
class TopUpExecutionResult:
    """Combined result of preparing payment details and invoking a payment executor."""

    instruction: PaymentInstruction
    payment_result: Any = None
