"""Amount in words - same output as the frontend's spellCurrency() (src/lib/words.ts)."""
from decimal import ROUND_HALF_UP, Decimal

ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"]
TEENS = ["Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]
SCALES = ["", "Thousand", "Million", "Billion", "Trillion", "Quadrillion"]


def _hundreds(value: int, include_and: bool) -> str:
    if value == 0:
        return ""
    hundreds, rest = divmod(value, 100)
    words = []
    if hundreds:
        words.append(f"{ONES[hundreds]} Hundred")
        if include_and and rest:
            words.append("and")
    if 10 <= rest < 20:
        words.append(TEENS[rest - 10])
    else:
        tens, units = divmod(rest, 10)
        if tens:
            words.append(TENS[tens])
        if units:
            words.append(ONES[units])
    return " ".join(words)


def number_to_words(value: int, include_and: bool = False) -> str:
    if value == 0:
        return "Zero"
    chunks, scale = [], 0
    while value > 0:
        value, chunk = divmod(value, 1000)
        if chunk:
            words = _hundreds(chunk, include_and)
            chunks.insert(0, f"{words} {SCALES[scale]}" if SCALES[scale] else words)
        scale += 1
    return ", ".join(chunks)


def spell_currency(amount, main: str, sub: str, prefix: bool = True) -> str:
    minor = int((Decimal(str(amount or 0)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    negative = minor < 0
    major, cents = divmod(abs(minor), 100)
    words = number_to_words(major, include_and=True)
    if negative:
        words = f"Minus {words}"
    text = f"{words} {main}, {number_to_words(cents)} {sub}" if cents else f"{words} {main}"
    result = f"{text} Only."
    return f"Amount in Words: {result}" if prefix else result
