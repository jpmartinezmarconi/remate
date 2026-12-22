from decimal import Decimal


PAYMENT_METHODS = {
    "brou_transfer": "Transferencia bancaria BROU",
    "mi_dinero": "Mi Dinero / Red Pagos",
}
PAYMENT_PORTALS = {
    "brou_transfer": "https://www.ebanking.brou.com.uy/frontend/",
    "mi_dinero": "https://webapp.midinero.com.uy/",
}
PAYMENT_DETAILS = {
    "brou_transfer": "Cuenta BROU Nº 001901236 · Titular: JUAN MARTINEZ.",
    "mi_dinero": "Cuenta Mi Dinero Red Pagos Nº 9102129.",
}


def auction_payment_breakdown(
    bid_amount: Decimal, quantity: int, sale_mode: str, commission_percent: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    subtotal = Decimal(bid_amount) * (quantity if sale_mode == "units" else 1)
    total = (
        subtotal * (Decimal("1") + Decimal(commission_percent) / Decimal("100"))
    ).quantize(Decimal("0.01"))
    return subtotal, total - subtotal, total
