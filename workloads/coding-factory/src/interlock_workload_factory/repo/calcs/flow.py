"""Pipe flow helpers. Units: SI."""

import math


def reynolds(density: float, velocity: float, diameter: float, viscosity: float) -> float:
    """Reynolds number for flow in a round pipe."""
    return density * velocity * diameter / viscosity


def friction_factor(re: float, roughness: float = 0.0, diameter: float = 1.0) -> float:
    """Darcy friction factor: laminar below Re 2300, Swamee-Jain above."""
    if re <= 0:
        raise ValueError("Reynolds number must be positive")
    if re < 2300:
        return 32 / re
    term = roughness / (3.7 * diameter) + 5.74 / re**0.9
    return 0.25 / math.log10(term) ** 2


def pressure_drop(f: float, length: float, diameter: float, density: float, velocity: float) -> float:
    """Darcy-Weisbach pressure drop in pascals."""
    return f * (length / diameter) * density * velocity**2 / 2
