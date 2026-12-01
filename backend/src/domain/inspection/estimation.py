"""按箱加权估算错箱率。

抽样设计为箱内简单随机无放回抽样，第 i 张抽中便笺的抽中机会为 pi_i，
权重为 w_i = 1/pi_i。未核件（空号、没接通、被挤下、关班未占席）
按全对计入下界、按全错计入上界。
"""
from __future__ import annotations

from collections import defaultdict

from src.domain.numeric import number
from src.enums import SlipOutcome, UnreachedReason

UNREACHED_REASONS = tuple(reason.value for reason in UnreachedReason)


def _ratio(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        raise ValueError("加权样本总量必须为正。")
    return number(min(1.0, max(0.0, numerator / denominator)))


def estimate_box(slips: list[dict]) -> dict:
    """slips 至少包含 inclusion_probability、state、outcome、unreached_reason。"""
    total_weight = 0.0
    wrong_weight = 0.0
    correct_weight = 0.0
    unreached_weight = 0.0
    reason_weights: dict[str, float] = defaultdict(float)
    verified = 0
    wrong_count = 0
    correct_count = 0
    unreached_count = 0
    for slip in slips:
        weight = 1.0 / float(slip["inclusion_probability"])
        total_weight += weight
        if slip["outcome"] == SlipOutcome.WRONG:
            wrong_weight += weight
            wrong_count += 1
            verified += 1
        elif slip["outcome"] == SlipOutcome.CORRECT:
            correct_weight += weight
            correct_count += 1
            verified += 1
        elif slip["unreached_reason"] in UNREACHED_REASONS:
            unreached_weight += weight
            unreached_count += 1
            reason_weights[slip["unreached_reason"]] += weight
    if abs(wrong_weight + correct_weight + unreached_weight - total_weight) > 1e-6:
        raise ValueError("样本状态不完整，无法闭合加权总量。")
    point = (
        _ratio(wrong_weight, wrong_weight + correct_weight)
        if wrong_weight + correct_weight > 0
        else None
    )
    return {
        "sample_size": len(slips),
        "verified_count": verified,
        "wrong_count": wrong_count,
        "correct_count": correct_count,
        "unreached_count": unreached_count,
        "unreached_by_reason": {
            reason: round(reason_weights.get(reason, 0.0), 6) for reason in UNREACHED_REASONS
        },
        "total_weight": number(total_weight),
        "wrong_weight": number(wrong_weight),
        "unreached_weight": number(unreached_weight),
        "point_estimate": point,
        "lower_bound": _ratio(wrong_weight, total_weight),
        "upper_bound": _ratio(wrong_weight + unreached_weight, total_weight),
    }


def estimate_shift(boxes: dict[str, list[dict]]) -> dict:
    per_box = {box_id: estimate_box(slips) for box_id, slips in sorted(boxes.items())}
    pooled = estimate_box([slip for slips in boxes.values() for slip in slips])
    return {"per_box": per_box, "shift": pooled}
