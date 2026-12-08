from __future__ import annotations

from collections.abc import Sequence

import httpx

from .errors import AssetSelectionError, CheckoutUrlError
from .gmpay import GmpayCashierClient
from .misebako import MisebakoClient, parse_checkout_url
from .models import (
    AssetOption,
    GmpayCheckoutCounter,
    GmpayManualPaymentResult,
    GmpayOrderStatus,
    GmpayStatus,
    PaymentInstruction,
    TopUpCheckout,
    TopUpExecutionResult,
)
from .payment import PaymentExecutor, execute_payment
from .selection import AssetSelector, select_asset


def discover_gmpay_provider(
    client: MisebakoClient,
    *,
    preferred_provider: str | None = None,
) -> str:
    """Find an active GMPay top-up channel provider ID from Misebako."""
    methods = client.list_gmpay_methods(scene="topup")
    if not methods:
        raise AssetSelectionError("No active GMPay top-up payment channel found on Misebako")

    if preferred_provider is not None:
        target = preferred_provider.strip()
        for method in methods:
            if method.id == target:
                return method.id
        available = ", ".join(method.id for method in methods)
        raise AssetSelectionError(
            f"Requested GMPay provider {target!r} is not available for top-up (available: {available})"
        )

    for method in methods:
        if method.id == "gmpay":
            return method.id
    return methods[0].id


def create_topup_checkout(
    misebako_base_url: str,
    api_key: str,
    amount_minor: int | str,
    *,
    provider: str | None = "gmpay",
    idempotency_key: str | None = None,
    timeout: float = 15.0,
    http_client: httpx.Client | None = None,
) -> TopUpCheckout:
    """Create a Misebako wallet top-up and return its parsed GMPay checkout handle.

    Pass ``provider=None`` to automatically discover an active GMPay top-up channel
    via ``GET /api/v1/payment-methods?scene=topup``.
    """
    with MisebakoClient(
        misebako_base_url,
        api_key,
        timeout=timeout,
        http_client=http_client,
    ) as client:
        resolved_provider = (
            discover_gmpay_provider(client) if provider is None else provider
        )
        return client.create_topup(
            amount_minor,
            provider=resolved_provider,
            idempotency_key=idempotency_key,
        )


def _resolve_origin_and_trade_id(
    checkout_or_url: TopUpCheckout | PaymentInstruction | str,
) -> tuple[str, str]:
    if isinstance(checkout_or_url, PaymentInstruction):
        return checkout_or_url.gmpay_origin, checkout_or_url.parent_trade_id
    if isinstance(checkout_or_url, TopUpCheckout):
        if checkout_or_url.credited:
            raise CheckoutUrlError(
                f"Misebako top-up {checkout_or_url.topup_id} is already credited"
            )
        if not checkout_or_url.checkout_url:
            raise CheckoutUrlError(
                f"Misebako top-up {checkout_or_url.topup_id} did not return a checkoutUrl"
            )
        if checkout_or_url.gmpay_origin and checkout_or_url.parent_trade_id:
            return checkout_or_url.gmpay_origin, checkout_or_url.parent_trade_id
        return parse_checkout_url(checkout_or_url.checkout_url)
    return parse_checkout_url(checkout_or_url)


def list_available_assets(
    checkout_or_url: TopUpCheckout | PaymentInstruction | str,
    *,
    include_hosted: bool = False,
    timeout: float = 15.0,
    http_client: httpx.Client | None = None,
) -> tuple[GmpayCheckoutCounter, list[AssetOption]]:
    """Query GMPay for the current checkout counter and selectable assets for this order."""
    origin, parent_trade_id = _resolve_origin_and_trade_id(checkout_or_url)
    with GmpayCashierClient(origin, timeout=timeout, http_client=http_client) as gmpay:
        counter = gmpay.get_checkout_counter(parent_trade_id)
        assets = gmpay.list_supported_assets(
            parent_trade_id,
            include_hosted=include_hosted,
        )
        return counter, assets


def _counter_matches_asset(counter: GmpayCheckoutCounter, asset: AssetOption) -> bool:
    if counter.status != GmpayOrderStatus.WAIT_PAY:
        return False
    if counter.network.lower() != asset.network.lower():
        return False
    if counter.token.upper() != asset.token.upper():
        return False
    if counter.actual_amount <= 0:
        return False
    if asset.is_onchain:
        return bool(counter.receive_address)
    return bool(counter.payment_url)


def select_asset_and_get_payment_instruction(
    checkout: TopUpCheckout,
    *,
    network: str | None = None,
    token: str | None = None,
    preferred: Sequence[tuple[str, str]] | None = None,
    selector: AssetSelector | None = None,
    include_hosted: bool = False,
    timeout: float = 15.0,
    http_client: httpx.Client | None = None,
) -> PaymentInstruction:
    """Select an asset on GMPay for an existing Misebako top-up checkout and return
    the receiving address and exact required payment amount.
    """
    origin, parent_trade_id = _resolve_origin_and_trade_id(checkout)
    assert checkout.checkout_url is not None

    with GmpayCashierClient(origin, timeout=timeout, http_client=http_client) as gmpay:
        counter = gmpay.get_checkout_counter(parent_trade_id)
        if counter.status not in {
            GmpayOrderStatus.WAIT_SELECT,
            GmpayOrderStatus.WAIT_PAY,
        }:
            raise AssetSelectionError(
                f"GMPay order {counter.trade_id} cannot select an asset in status "
                f"{counter.status.name} ({int(counter.status)})"
            )

        assets = gmpay.list_supported_assets(
            parent_trade_id,
            include_hosted=include_hosted,
        )
        chosen = select_asset(
            assets,
            network=network,
            token=token,
            preferred=preferred,
            selector=selector,
            counter=counter,
        )

        if not _counter_matches_asset(counter, chosen):
            counter = gmpay.switch_network(
                parent_trade_id,
                network=chosen.network,
                token=chosen.token,
            )

    if counter.status != GmpayOrderStatus.WAIT_PAY:
        raise AssetSelectionError(
            f"Expected GMPay order {counter.trade_id} to enter WAIT_PAY after selecting "
            f"{chosen.network}/{chosen.token}, got {counter.status.name} ({int(counter.status)})"
        )
    if counter.actual_amount <= 0:
        raise AssetSelectionError(
            f"GMPay returned non-positive actual_amount ({counter.actual_amount}) "
            f"for {chosen.network}/{chosen.token}"
        )
    if chosen.is_onchain and not counter.receive_address:
        raise AssetSelectionError(
            f"GMPay did not return a receive_address for on-chain asset {chosen.network}/{chosen.token}"
        )
    if not chosen.is_onchain and not counter.payment_url:
        raise AssetSelectionError(
            f"GMPay did not return a payment_url for hosted asset {chosen.network}/{chosen.token}"
        )

    return PaymentInstruction(
        topup_id=checkout.topup_id,
        idempotency_key=checkout.idempotency_key,
        provider=checkout.provider,
        requested_amount_minor=checkout.amount_minor,
        checkout_url=checkout.checkout_url,
        gmpay_origin=origin,
        parent_trade_id=parent_trade_id,
        trade_id=counter.trade_id,
        network=counter.network or chosen.network,
        token=counter.token or chosen.token,
        receive_address=counter.receive_address,
        actual_amount=counter.actual_amount,
        fiat_amount=counter.amount,
        fiat_currency=counter.currency,
        status=counter.status,
        expiration_time_ms=counter.expiration_time_ms,
        contract_address=chosen.contract_address,
        decimals=chosen.decimals,
        provider_kind=chosen.provider_kind,
        payment_url=counter.payment_url,
        raw_counter=counter,
    )


def select_asset_from_checkout_url(
    checkout_url: str,
    *,
    network: str | None = None,
    token: str | None = None,
    preferred: Sequence[tuple[str, str]] | None = None,
    selector: AssetSelector | None = None,
    include_hosted: bool = False,
    topup_id: str = "",
    idempotency_key: str = "",
    provider: str = "gmpay",
    requested_amount_minor: int = 0,
    timeout: float = 15.0,
    http_client: httpx.Client | None = None,
) -> PaymentInstruction:
    """Select an asset directly from an existing GMPay checkout URL and return payment details."""
    origin, parent_trade_id = parse_checkout_url(checkout_url)
    synthetic_checkout = TopUpCheckout(
        topup_id=topup_id,
        checkout_url=checkout_url,
        credited=False,
        idempotency_key=idempotency_key,
        provider=provider,
        amount_minor=requested_amount_minor,
        gmpay_origin=origin,
        parent_trade_id=parent_trade_id,
    )
    return select_asset_and_get_payment_instruction(
        synthetic_checkout,
        network=network,
        token=token,
        preferred=preferred,
        selector=selector,
        include_hosted=include_hosted,
        timeout=timeout,
        http_client=http_client,
    )


def prepare_gmpay_topup(
    misebako_base_url: str,
    api_key: str,
    amount_minor: int | str,
    *,
    provider: str | None = "gmpay",
    idempotency_key: str | None = None,
    network: str | None = None,
    token: str | None = None,
    preferred: Sequence[tuple[str, str]] | None = None,
    selector: AssetSelector | None = None,
    include_hosted: bool = False,
    timeout: float = 15.0,
    misebako_http_client: httpx.Client | None = None,
    gmpay_http_client: httpx.Client | None = None,
) -> PaymentInstruction:
    """End-to-end helper: create a Misebako top-up, choose an asset on GMPay,
    and return the payment instruction (receive_address + exact actual_amount).

    Actual on-chain payment is intentionally NOT executed by this function.
    """
    checkout = create_topup_checkout(
        misebako_base_url,
        api_key,
        amount_minor,
        provider=provider,
        idempotency_key=idempotency_key,
        timeout=timeout,
        http_client=misebako_http_client,
    )
    return select_asset_and_get_payment_instruction(
        checkout,
        network=network,
        token=token,
        preferred=preferred,
        selector=selector,
        include_hosted=include_hosted,
        timeout=timeout,
        http_client=gmpay_http_client,
    )


def run_gmpay_topup(
    misebako_base_url: str,
    api_key: str,
    amount_minor: int | str,
    *,
    provider: str | None = "gmpay",
    idempotency_key: str | None = None,
    network: str | None = None,
    token: str | None = None,
    preferred: Sequence[tuple[str, str]] | None = None,
    selector: AssetSelector | None = None,
    include_hosted: bool = False,
    pay: PaymentExecutor | None = None,
    timeout: float = 15.0,
    misebako_http_client: httpx.Client | None = None,
    gmpay_http_client: httpx.Client | None = None,
) -> TopUpExecutionResult:
    """Prepare GMPay payment details, then delegate actual payment to ``pay``.

    If ``pay`` is omitted, invokes the empty ``execute_payment`` stub which raises
    ``PaymentExecutionNotImplementedError``.
    """
    instruction = prepare_gmpay_topup(
        misebako_base_url,
        api_key,
        amount_minor,
        provider=provider,
        idempotency_key=idempotency_key,
        network=network,
        token=token,
        preferred=preferred,
        selector=selector,
        include_hosted=include_hosted,
        timeout=timeout,
        misebako_http_client=misebako_http_client,
        gmpay_http_client=gmpay_http_client,
    )
    executor = pay if pay is not None else execute_payment
    payment_result = executor(instruction)
    return TopUpExecutionResult(instruction=instruction, payment_result=payment_result)


def check_gmpay_status(
    target: PaymentInstruction | TopUpCheckout | str,
    *,
    trade_id: str | None = None,
    checkout: bool = True,
    timeout: float = 15.0,
    http_client: httpx.Client | None = None,
) -> GmpayStatus:
    """Check payment status on GMPay via GET /pay/check-status/{trade_id}."""
    if isinstance(target, PaymentInstruction):
        origin = target.gmpay_origin
        resolved_trade_id = trade_id or target.trade_id
    else:
        origin, parsed_trade_id = _resolve_origin_and_trade_id(target)
        resolved_trade_id = trade_id or parsed_trade_id

    with GmpayCashierClient(origin, timeout=timeout, http_client=http_client) as gmpay:
        return gmpay.check_status(resolved_trade_id, checkout=checkout)


def submit_gmpay_tx_hash(
    target: PaymentInstruction | TopUpCheckout | str,
    block_transaction_id: str,
    *,
    trade_id: str | None = None,
    timeout: float = 15.0,
    http_client: httpx.Client | None = None,
) -> GmpayManualPaymentResult:
    """Submit an on-chain transaction hash to GMPay via POST /pay/submit-tx-hash/{trade_id}."""
    if isinstance(target, PaymentInstruction):
        origin = target.gmpay_origin
        resolved_trade_id = trade_id or target.trade_id
    else:
        origin, parsed_trade_id = _resolve_origin_and_trade_id(target)
        resolved_trade_id = trade_id or parsed_trade_id

    with GmpayCashierClient(origin, timeout=timeout, http_client=http_client) as gmpay:
        return gmpay.submit_tx_hash(resolved_trade_id, block_transaction_id)
