from __future__ import annotations

from typing import Any, NoReturn, Protocol

from .errors import PaymentExecutionNotImplementedError
from .models import PaymentInstruction


class PaymentExecutor(Protocol):
    """Callable hook for executing the actual payment using a prepared PaymentInstruction."""

    def __call__(self, instruction: PaymentInstruction) -> Any: ...


def execute_payment(instruction: PaymentInstruction) -> NoReturn:
    """Placeholder for the actual on-chain / hosted payment execution.

    Intentionally left unimplemented: callers should either consume the
    ``PaymentInstruction`` returned by ``prepare_gmpay_topup(...)`` directly,
    or pass their own ``pay`` callback to ``run_gmpay_topup(..., pay=...)``.
    """
    raise PaymentExecutionNotImplementedError(
        "Actual payment execution is intentionally not implemented. "
        f"Ready to pay {instruction.actual_amount_str} {instruction.token} "
        f"on {instruction.network} to {instruction.receive_address or instruction.payment_url} "
        f"(trade_id={instruction.trade_id})."
    )
