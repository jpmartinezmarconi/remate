from decimal import Decimal


CURRENCY_SYMBOLS = {
    "UYU": "$U",
    "USD": "US$",
}


def format_money(value: Decimal, currency: str = "UYU") -> str:
    try:
        symbol = CURRENCY_SYMBOLS[currency]
    except KeyError as error:
        raise ValueError(f"Unsupported currency: {currency}") from error
    return f"{symbol} {value:,.2f}"
