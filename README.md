# misebako-gmpay-topup

Python library for creating **Misebako** wallet top-ups via Misebako's public `/api/v1/*` API, selecting a payment asset (network + token) through **GMPay ([GMWalletApp/epusdt](https://github.com/GMWalletApp/epusdt))** public cashier endpoints, and returning the **receiving address (`receive_address`)** and **exact payment amount (`actual_amount`, `Decimal`)**.

Actual payment execution (broadcasting an on-chain transfer or completing a hosted payment) is intentionally left unimplemented as a pluggable hook.

## Toolchain (`mise` + `uv` + `.venv`)

```sh
mise trust
uv sync
```

## Public APIs Used

### Misebako (`/api/v1`)
- `GET /api/v1/wallet` — Read wallet balances (`wallet:read`)
- `GET /api/v1/payment-methods?scene=topup` — List active top-up channels (supports auto-discovering `gmpay` / `gmpay_*`)
- `POST /api/v1/topups` — Create a top-up checkout with `Idempotency-Key` and receive the GMPay `checkoutUrl` (`wallet:topup`)
- `GET /api/v1/topups` — List top-up history and credit status (`wallet:history`)

### GMPay / EPUSDT Cashier
- `GET /pay/checkout-counter-resp/{trade_id}` — Read checkout state (Misebako omits `token`/`network` on creation, so EPUSDT creates a `status=4` placeholder waiting for asset selection)
- `GET /payments/gmpay/v1/config?trade_id={trade_id}` — Fetch supported networks, tokens, contract addresses, and decimals payable for this order
- `POST /pay/switch-network` — Select or switch the payment network/token using `parent_trade_id` and lock the receiving address and exact required payment amount
- `GET /pay/check-status/{trade_id}?checkout=true` — Poll order payment status
- `POST /pay/submit-tx-hash/{trade_id}` — Optional: submit an on-chain transaction hash after payment

## Usage

### 1. One-step top-up creation and asset selection

```python
from misebako_gmpay_topup import prepare_gmpay_topup

instruction = prepare_gmpay_topup(
    misebako_base_url="https://shop.example.com",
    api_key="mbk_live_...",
    amount_minor=1000,  # e.g. 10.00 USD in minor units
    provider="gmpay",   # pass None to auto-discover an active GMPay channel
    network="tron",     # or use preferred=[("arbitrum", "USDT"), ("tron", "USDT")] or selector=...
    token="USDT",
)

print("Receive address:", instruction.receive_address)
print("Actual amount  :", instruction.actual_amount)      # exact Decimal from GMPay
print("Amount string  :", instruction.actual_amount_str)  # plain decimal string
print("Asset          :", instruction.network, instruction.token)
print("Contract/Dec   :", instruction.contract_address, instruction.decimals)
print("GMPay trade_id :", instruction.trade_id)
print("Expires at     :", instruction.expires_at)
```

### 2. Step-by-step flow with custom asset selection

```python
from misebako_gmpay_topup import (
    create_topup_checkout,
    list_available_assets,
    select_asset_and_get_payment_instruction,
)

checkout = create_topup_checkout(
    "https://shop.example.com",
    "mbk_live_...",
    amount_minor=1000,
    provider="gmpay",
)

counter, assets = list_available_assets(checkout)
for asset in assets:
    print(asset.network, asset.token, asset.contract_address, asset.decimals)

instruction = select_asset_and_get_payment_instruction(
    checkout,
    selector=lambda options, _counter: next(
        a for a in options if a.network == "arbitrum" and a.token == "USDT"
    ),
)

print(instruction.receive_address, instruction.actual_amount)
```

### 3. Payment execution placeholder hook

`execute_payment(instruction)` is intentionally unimplemented and raises `PaymentExecutionNotImplementedError`. Plug in your own payment sender via `run_gmpay_topup(..., pay=...)`:

```python
from misebako_gmpay_topup import PaymentInstruction, run_gmpay_topup


def my_onchain_payer(instruction: PaymentInstruction) -> str:
    # TODO: send instruction.actual_amount of instruction.token on instruction.network
    # to instruction.receive_address (using instruction.contract_address / instruction.decimals)
    # and return the transaction hash.
    raise NotImplementedError


# Calling without `pay` invokes the empty `execute_payment` stub.
result = run_gmpay_topup(
    "https://shop.example.com",
    "mbk_live_...",
    amount_minor=1000,
    preferred=[("tron", "USDT"), ("bsc", "USDT")],
    pay=my_onchain_payer,
)
```

## Running the Example

Run the self-contained local mock demo (no credentials required):

```sh
uv run python examples/topup_example.py --demo
```

Run against a live Misebako store and GMPay cashier (omit `--network`/`--token` for interactive asset selection):

```sh
MISEBAKO_BASE_URL=https://shop.example.com \
MISEBAKO_API_KEY=mbk_live_... \
uv run python examples/topup_example.py --amount-minor 1000 --provider gmpay --network tron --token USDT
```

## Testing

```sh
uv run pytest
```

## License

[MIT](LICENSE)
