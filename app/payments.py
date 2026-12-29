from decimal import Decimal


PAYMENT_METHODS = {
    "brou_transfer": "Transferencia bancaria BROU",
    "prex": "Cuenta Prex",
}
PAYMENT_PORTALS = {
    "brou_transfer": "https://www.ebanking.brou.com.uy/frontend/",
    "prex": "https://www.prex.com.uy/",
}
PAYMENT_DETAILS = {
    "brou_transfer": "Cuenta BROU Nº 001901236 · Titular: JUAN MARTINEZ.",
    "prex": "Cuenta Prex Nº 1224579.",
}


def awarded_units(quantity: int, sale_mode: str, chosen: int | None) -> int | None:
    """Units to charge, or None while the winner still has to choose."""
    if sale_mode != "units" or quantity == 1:
        return 1
    return chosen


def auction_payment_breakdown(
    bid_amount: Decimal, quantity: int, sale_mode: str, commission_percent: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    subtotal = Decimal(bid_amount) * (quantity if sale_mode == "units" else 1)
    total = (
        subtotal * (Decimal("1") + Decimal(commission_percent) / Decimal("100"))
    ).quantize(Decimal("0.01"))
    return subtotal, total - subtotal, total
