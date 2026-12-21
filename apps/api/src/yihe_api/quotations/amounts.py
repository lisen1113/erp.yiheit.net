"""Calculate the entered side first and allocate the document tax residual once."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction

CENT = Decimal("0.01")


@dataclass(frozen=True)
class Amount:
    net: Decimal
    tax: Decimal
    gross: Decimal
    adjustment: Decimal


def calculate(lines: list[tuple[Decimal, Decimal, Decimal]], inclusive: bool) -> list[Amount]:
    if not lines:
        raise ValueError("empty quote")
    result = []
    # Rational accumulator keeps recurring inclusive divisions exact at half-cent ties.
    exact = Fraction()
    with localcontext() as ctx:
        ctx.prec = 48
        for qty, price, rate in lines:
            if qty <= 0 or price < 0 or not 0 <= rate <= 1:
                raise ValueError("invalid line")
            entered = (qty * price).quantize(CENT, ROUND_HALF_UP)
            base = 1 + rate if inclusive else Decimal(1)
            exact += Fraction(entered * rate) / Fraction(base)
            tax = (entered * rate / base).quantize(CENT, ROUND_HALF_UP)
            result.append(
                Amount(
                    entered - tax if inclusive else entered,
                    tax,
                    entered if inclusive else entered + tax,
                    Decimal("0.00"),
                )
            )
        cents = (200 * exact.numerator + exact.denominator) // (2 * exact.denominator)
        delta = Decimal(cents) * CENT - sum(x.tax for x in result)
        last = result[-1]
        if delta and not lines[-1][2]:
            raise ValueError("zero-rate residual")
        corrected = Amount(
            last.net - delta if inclusive else last.net,
            last.tax + delta,
            last.gross if inclusive else last.gross + delta,
            delta,
        )
        if min(corrected.net, corrected.tax, corrected.gross) < 0:
            raise ValueError("negative residual")
        result[-1] = corrected
        if sum(x.gross for x in result) >= 10**16:
            raise ValueError("total overflow")
        return result
