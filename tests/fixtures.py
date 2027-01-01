"""Synthetic AI4I-format test fixtures. Generated numbers; not the UCI dataset and not evidence of anything."""

from __future__ import annotations

import io

import numpy as np

HEADER = (
    "UDI,Product ID,Type,Air temperature [K],Process temperature [K],Rotational speed [rpm],Torque [Nm],"
    "Tool wear [min],Machine failure,TWF,HDF,PWF,OSF,RNF"
)


def synthetic_ai4i_csv(n: int, seed: int = 0, positive_rate: float = 0.05) -> bytes:
    rng = np.random.default_rng(seed)
    buf = io.StringIO()
    buf.write(HEADER + "\n")
    for i in range(n):
        t = rng.choice(["L", "M", "H"], p=[0.6, 0.3, 0.1])
        air = round(float(rng.normal(300, 2)), 1)
        proc = round(air + 10 + float(rng.normal(0, 1)), 1)
        rpm = int(rng.normal(1540, 170))
        torque = round(float(rng.normal(40, 10)), 1)
        wear = int(rng.integers(0, 250))
        risk = (torque - 40) / 10 + (wear - 125) / 60
        y = int(rng.random() < positive_rate * (1 + max(0.0, risk) * 3))
        buf.write(f"{i + 1},X{i},{t},{air},{proc},{max(rpm, 1000)},{max(torque, 3.0)},{wear},{y},0,0,0,0,0\n")
    return buf.getvalue().encode()
