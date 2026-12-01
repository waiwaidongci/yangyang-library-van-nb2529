"""开班抽样：箱内简单随机无放回抽样，锁定样本与各张便笺的抽中机会。"""
from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass


@dataclass(frozen=True)
class SampledSlip:
    box_id: str
    slip_code: str
    sample_index: int
    inclusion_probability: float


def box_seed(rng_seed: int, box_id: str) -> int:
    digest = hashlib.sha256(f"{rng_seed}:{box_id}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def draw_box(box_id: str, slip_codes: list[str], sample_size: int, rng_seed: int) -> list[SampledSlip]:
    population = len(slip_codes)
    if not 1 <= sample_size <= population:
        raise ValueError(f"箱 {box_id} 的样本量必须介于 1 与箱内件数之间。")
    rng = random.Random(box_seed(rng_seed, box_id))
    drawn = sorted(rng.sample(range(population), sample_size))
    inclusion_probability = sample_size / population
    return [
        SampledSlip(
            box_id=box_id,
            slip_code=slip_codes[position],
            sample_index=index,
            inclusion_probability=inclusion_probability,
        )
        for index, position in enumerate(drawn)
    ]


def draw_manifest(boxes: list[dict], rng_seed: int) -> list[SampledSlip]:
    samples: list[SampledSlip] = []
    for box in boxes:
        samples.extend(draw_box(box["box_id"], box["slip_codes"], box["sample_size"], rng_seed))
    return samples
