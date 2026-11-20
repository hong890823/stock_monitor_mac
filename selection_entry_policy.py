"""候选最终买入确认的短线时机门控，不替代上游资格和风险判断。"""

from decimal import Decimal
import math


MAX_MA5_BIAS_PCT = 8.0


def ma5_bias_pct(price, ma5):
    try:
        price, ma5 = float(price), float(ma5)
    except (ValueError, TypeError):
        return None
    if not all(math.isfinite(value) and value > 0 for value in (price, ma5)):
        return None
    return float((Decimal(str(price)) / Decimal(str(ma5)) - 1) * 100)


def entry_timing_blocker(price, ma5, *, strong_state=None, confirmed_pullback=False):
    bias = ma5_bias_pct(price, ma5)
    if bias is not None and bias > MAX_MA5_BIAS_PCT:
        return f"MA5乖离{bias:.2f}%超过8%，短线过度延伸，等待回踩后重新确认"
    if strong_state in {'EXTENDED', 'EXTENDED_CONTINUATION'} and not confirmed_pullback:
        return '短线延伸仅观察，不能仅凭强势趋势确认买入，等待独立合格回踩'
    return None

