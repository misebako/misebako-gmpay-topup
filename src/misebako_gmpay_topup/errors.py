from __future__ import annotations

from typing import Any


class MisebakoGmpayError(Exception):
    """Base exception for misebako-gmpay-topup."""


class MisebakoApiError(MisebakoGmpayError):
    """Raised when a Misebako HTTP API request fails."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int,
        code: str | None = None,
        title: str | None = None,
        request_id: str | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.code = code
        self.title = title
        self.request_id = request_id
        self.body = body


class GmpayApiError(MisebakoGmpayError):
    """Raised when a GMPay / EPUSDT cashier API request fails."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int,
        status_code: int | None = None,
        request_id: str | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.status_code = status_code
        self.request_id = request_id
        self.body = body


class CheckoutUrlError(MisebakoGmpayError):
    """Raised when Misebako does not return a valid GMPay cashier checkout URL."""


class AssetSelectionError(MisebakoGmpayError):
    """Raised when selecting a GMPay payment asset fails or returns incomplete payment details."""


class PaymentExecutionNotImplementedError(NotImplementedError, MisebakoGmpayError):
    """Raised by the placeholder payment executor when actual payment logic is not implemented."""
