from __future__ import annotations

from collections.abc import Callable, Sequence

from .errors import AssetSelectionError
from .models import AssetOption, GmpayCheckoutCounter

AssetSelector = Callable[[Sequence[AssetOption], GmpayCheckoutCounter | None], AssetOption]


def _format_available(assets: Sequence[AssetOption]) -> str:
    return ", ".join(f"{item.network}/{item.token}" for item in assets)


def _find_exact(
    assets: Sequence[AssetOption],
    network: str,
    token: str,
) -> AssetOption | None:
    target_network = network.strip().lower()
    target_token = token.strip().upper()
    for item in assets:
        if item.network.lower() == target_network and item.token.upper() == target_token:
            return item
    return None


def select_asset(
    assets: Sequence[AssetOption],
    *,
    network: str | None = None,
    token: str | None = None,
    preferred: Sequence[tuple[str, str]] | None = None,
    selector: AssetSelector | None = None,
    counter: GmpayCheckoutCounter | None = None,
) -> AssetOption:
    """Choose one payment asset from the list advertised by GMPay.

    Selection modes (mutually exclusive):
    1. ``selector``: custom callback receiving ``(assets, counter)`` and returning an ``AssetOption``.
    2. ``preferred``: ordered list of ``(network, token)`` pairs; picks the first supported pair.
    3. ``network`` / ``token``: filter by exact network and/or token (case-insensitive).
       Raises ``AssetSelectionError`` if zero or multiple assets match.
    4. None specified: succeeds only when GMPay advertises exactly one asset.
    """
    if not assets:
        raise AssetSelectionError("No supported payment assets are available on GMPay for this order")

    has_direct = network is not None or token is not None
    mode_count = int(selector is not None) + int(preferred is not None) + int(has_direct)
    if mode_count > 1:
        raise ValueError(
            "Specify at most one asset selection strategy: 'selector', 'preferred', or 'network'/'token'"
        )

    if selector is not None:
        chosen = selector(tuple(assets), counter)
        if not isinstance(chosen, AssetOption):
            raise AssetSelectionError(
                f"Asset selector must return an AssetOption, got {type(chosen).__name__}"
            )
        canonical = _find_exact(assets, chosen.network, chosen.token)
        if canonical is None:
            raise AssetSelectionError(
                f"Selected asset {chosen.network}/{chosen.token} is not available for this order "
                f"(available: {_format_available(assets)})"
            )
        return canonical

    if preferred is not None:
        if not preferred:
            raise ValueError("'preferred' must contain at least one (network, token) pair")
        for pref_network, pref_token in preferred:
            matched = _find_exact(assets, pref_network, pref_token)
            if matched is not None:
                return matched
        wanted = ", ".join(f"{n.strip().lower()}/{t.strip().upper()}" for n, t in preferred)
        raise AssetSelectionError(
            f"None of preferred assets [{wanted}] are available for this order "
            f"(available: {_format_available(assets)})"
        )

    if has_direct:
        norm_network = network.strip().lower() if network is not None else None
        norm_token = token.strip().upper() if token is not None else None
        matches = [
            item
            for item in assets
            if (norm_network is None or item.network.lower() == norm_network)
            and (norm_token is None or item.token.upper() == norm_token)
        ]
        if not matches:
            raise AssetSelectionError(
                f"No asset matches network={network!r}, token={token!r} "
                f"(available: {_format_available(assets)})"
            )
        if len(matches) > 1:
            raise AssetSelectionError(
                f"Asset filter network={network!r}, token={token!r} is ambiguous "
                f"(matched: {_format_available(matches)}). Specify both network and token, "
                "or pass 'preferred' / 'selector'."
            )
        return matches[0]

    if len(assets) == 1:
        return assets[0]

    raise AssetSelectionError(
        "Multiple GMPay assets are available; specify 'network'+'token', 'preferred', or 'selector' "
        f"(available: {_format_available(assets)})"
    )
