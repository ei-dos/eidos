"""Shared, presentation-only brightness conversion; never changes raw scores."""
import math

def display_brightness(value: float) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0
    return min(99, max(0, round(100 * value)))
