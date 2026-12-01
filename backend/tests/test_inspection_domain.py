"""开班抽样与加权区间估算的纯函数测试。"""
import math

import pytest

from src.domain.inspection.estimation import estimate_box, estimate_shift
from src.domain.inspection.sampling import box_seed, draw_box, draw_manifest


def test_draw_is_reproducible_and_without_replacement():
    codes = [f"s{i:03d}" for i in range(20)]
    first = draw_box("box-a", codes, 7, rng_seed=42)
    second = draw_box("box-a", codes, 7, rng_seed=42)
    assert first == second
    assert len({sample.slip_code for sample in first}) == 7
    assert [sample.sample_index for sample in first] == list(range(7))
    assert all(0 <= int(sample.slip_code[1:]) < 20 for sample in first)


def test_inclusion_probability_is_sample_size_over_population():
    codes = [f"s{i:03d}" for i in range(40)]
    samples = draw_box("box-b", codes, 10, rng_seed=7)
    assert all(math.isclose(s.inclusion_probability, 0.25) for s in samples)


def test_box_seed_depends_on_both_seed_and_box():
    assert box_seed(1, "a") != box_seed(2, "a")
    assert box_seed(1, "a") != box_seed(1, "b")
    assert box_seed(1, "a") == box_seed(1, "a")


def test_draw_rejects_sample_size_outside_population():
    with pytest.raises(ValueError):
        draw_box("box", ["x", "y"], 3, rng_seed=1)


def test_estimate_bounds_place_unreached_as_all_correct_or_all_wrong():
    slips = [
        {"inclusion_probability": 0.5, "outcome": "wrong", "unreached_reason": None},
        {"inclusion_probability": 0.5, "outcome": "correct", "unreached_reason": None},
        {"inclusion_probability": 0.5, "outcome": None, "unreached_reason": "disconnected"},
        {"inclusion_probability": 0.5, "outcome": None, "unreached_reason": "no_answer"},
    ]
    result = estimate_box(slips)
    # 每张权重 2，总权重 8；错箱权重 2，未核权重 4
    assert result["total_weight"] == 8.0
    assert result["wrong_weight"] == 2.0
    assert result["unreached_weight"] == 4.0
    assert result["lower_bound"] == 0.25
    assert result["upper_bound"] == 0.75
    assert result["point_estimate"] == 0.5
    assert result["unreached_count"] == 2
    assert result["unreached_by_reason"]["disconnected"] == 2.0
    assert result["unreached_by_reason"]["no_answer"] == 2.0


def test_estimate_weights_must_match_design_probabilities():
    slips = [
        {"inclusion_probability": 0.2, "outcome": "wrong", "unreached_reason": None},
        {"inclusion_probability": 1.0, "outcome": None, "unreached_reason": "bumped"},
    ]
    result = estimate_box(slips)
    # 权重 5 与 1，总权重 6；下界 5/6，上界 6/6
    assert math.isclose(result["lower_bound"], 5 / 6, abs_tol=1e-6)
    assert result["upper_bound"] == 1.0
    assert result["point_estimate"] == 1.0


def test_estimate_without_verified_returns_null_point_but_finite_bounds():
    slips = [
        {"inclusion_probability": 0.5, "outcome": None, "unreached_reason": "bumped"},
        {"inclusion_probability": 0.5, "outcome": None, "unreached_reason": "unseated"},
    ]
    result = estimate_box(slips)
    assert result["point_estimate"] is None
    assert result["lower_bound"] == 0.0
    assert result["upper_bound"] == 1.0


def test_estimate_shift_pools_boxes_with_design_weights():
    boxes = {
        "box-a": [
            {"inclusion_probability": 0.5, "outcome": "wrong", "unreached_reason": None},
            {"inclusion_probability": 0.5, "outcome": "correct", "unreached_reason": None},
        ],
        "box-b": [
            {"inclusion_probability": 1.0, "outcome": "wrong", "unreached_reason": None},
        ],
    }
    result = estimate_shift(boxes)
    assert set(result["per_box"]) == {"box-a", "box-b"}
    # box-a 两张权重各 2（总 4），box-b 权重 1；合计总权重 5，错箱权重 2+1=3
    assert math.isclose(result["shift"]["lower_bound"], 3 / 5, abs_tol=1e-6)
    assert math.isclose(result["shift"]["upper_bound"], 3 / 5, abs_tol=1e-6)
    assert math.isclose(result["shift"]["point_estimate"], 3 / 5, abs_tol=1e-6)


def test_draw_manifest_keeps_box_order_and_indices():
    manifest = draw_manifest([
        {"box_id": "a", "slip_codes": [f"a{i}" for i in range(5)], "sample_size": 2},
        {"box_id": "b", "slip_codes": [f"b{i}" for i in range(8)], "sample_size": 3},
    ], rng_seed=11)
    assert [s.box_id for s in manifest[:2]] == ["a", "a"]
    assert [s.box_id for s in manifest[2:]] == ["b", "b", "b"]
    assert all(s.inclusion_probability == 0.4 for s in manifest[:2])
    assert all(math.isclose(s.inclusion_probability, 3 / 8) for s in manifest[2:])
