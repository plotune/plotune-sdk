# random_signal.py
"""Signal generators for the Sandbox extension.

This is a port of the 0.1.21 sandbox to SDK 1.0. The generators use only the
Python standard library, so the example has no dependency beyond the SDK.
"""

from __future__ import annotations

import math
import random
from collections import deque
from dataclasses import dataclass, field
from enum import Enum


class SignalType(Enum):
    RANDOM_WALK = "random_walk"
    SINUSOIDAL = "sinusoidal"
    SAWTOOTH = "sawtooth"
    SQUARE = "square"
    TRIANGULAR = "triangular"
    EXPONENTIAL = "exponential"
    LOGARITHMIC = "logarithmic"
    GAUSSIAN = "gaussian"
    POISSON = "poisson"
    MARKOV = "markov"
    CHAOTIC = "chaotic"


class NoiseType(Enum):
    GAUSSIAN = "gaussian"
    UNIFORM = "uniform"
    EXPONENTIAL = "exponential"
    POISSON = "poisson"
    RAYLEIGH = "rayleigh"
    SALT_PEPPER = "salt_pepper"


@dataclass
class SignalConfig:
    signal_type: SignalType = SignalType.RANDOM_WALK
    min_val: float = 0.0
    max_val: float = 100.0
    frequency: float = 1.0
    amplitude: float = 50.0
    offset: float = 50.0
    phase: float = 0.0
    drift_rate: float = 0.0
    noise_type: NoiseType = NoiseType.GAUSSIAN
    noise_level: float = 5.0
    seed: int | None = None
    anomaly_probability: float = 0.001
    anomaly_multiplier: float = 3.0
    spike_probability: float = 0.0005
    spike_duration: int = 3
    spike_multiplier: float = 5.0
    data_quality: float = 1.0
    missing_data_prob: float = 0.0
    markov_states: list[float] = field(default_factory=lambda: [0, 25, 50, 75, 100])
    transition_matrix: list[list[float]] = field(default_factory=list)
    chaotic_param: float = 3.7
    custom_function: str | None = None


def _poisson(mean: float) -> float:
    if mean <= 0:
        return 0.0
    if mean > 30:
        return max(0.0, random.gauss(mean, math.sqrt(mean)))
    limit = math.exp(-mean)
    count = 0
    product = 1.0
    while product > limit:
        count += 1
        product *= random.random()
    return float(count - 1)


class AdvancedSignalGenerator:
    def __init__(self, config: SignalConfig, name: str | None = None):
        self.config = config
        self.name = name or "signal"
        self.history: deque[dict[str, object]] = deque(maxlen=1000)
        self.value = self._initialize_value()
        self.markov_state = 0
        self.chaotic_value = random.random()
        self.spike_counter = 0
        if config.seed is not None:
            random.seed(config.seed)
        if not config.transition_matrix and config.signal_type == SignalType.MARKOV:
            self._initialize_markov_matrix()

    def _initialize_value(self) -> float:
        if self.config.signal_type == SignalType.MARKOV:
            return random.choice(self.config.markov_states)
        return random.uniform(self.config.min_val, self.config.max_val)

    def _initialize_markov_matrix(self) -> None:
        count = len(self.config.markov_states)
        self.config.transition_matrix = []
        for _ in range(count):
            weights = [random.random() for _ in range(count)]
            total = sum(weights) or 1.0
            self.config.transition_matrix.append([weight / total for weight in weights])

    def _add_noise(self, value: float) -> float:
        noise_type = self.config.noise_type
        level = self.config.noise_level
        if noise_type == NoiseType.GAUSSIAN:
            noise = random.gauss(0, level)
        elif noise_type == NoiseType.UNIFORM:
            noise = random.uniform(-level, level)
        elif noise_type == NoiseType.EXPONENTIAL:
            noise = random.expovariate(1.0 / level) * random.choice([-1, 1]) if level else 0.0
        elif noise_type == NoiseType.POISSON:
            noise = _poisson(level)
        elif noise_type == NoiseType.RAYLEIGH:
            noise = (
                random.rayleigh(level)
                if hasattr(random, "rayleigh")
                else level * math.sqrt(-2 * math.log(max(random.random(), 1e-9)))
            )
        elif noise_type == NoiseType.SALT_PEPPER:
            noise = level * random.choice([-1, 1]) * 10 if random.random() < 0.001 else 0.0
        else:
            noise = 0.0
        return value + noise

    def _add_anomaly(self, value: float) -> float:
        if random.random() < self.config.anomaly_probability:
            return value + random.choice([-1, 1]) * self.config.anomaly_multiplier * self.config.noise_level
        return value

    def _add_spike(self, value: float) -> float:
        if self.spike_counter > 0:
            self.spike_counter -= 1
            return value * self.config.spike_multiplier
        if random.random() < self.config.spike_probability:
            self.spike_counter = self.config.spike_duration
            return value * self.config.spike_multiplier
        return value

    def _update_markov_state(self) -> float:
        probabilities = self.config.transition_matrix[self.markov_state]
        next_state = random.choices(range(len(probabilities)), weights=probabilities)[0]
        self.markov_state = next_state
        return self.config.markov_states[next_state]

    def _update_chaotic_value(self) -> float:
        self.chaotic_value = self.config.chaotic_param * self.chaotic_value * (1 - self.chaotic_value)
        return self.chaotic_value * (self.config.max_val - self.config.min_val) + self.config.min_val

    def _base_value(self, t: float) -> float:
        config = self.config
        signal_type = config.signal_type
        if signal_type == SignalType.RANDOM_WALK:
            self.value += random.uniform(-1, 1) * config.noise_level
            return self.value
        if signal_type == SignalType.SINUSOIDAL:
            return config.offset + config.amplitude * math.sin(2 * math.pi * config.frequency * t + config.phase)
        if signal_type == SignalType.SAWTOOTH:
            period = 1.0 / max(config.frequency, 1e-9)
            phase = (t % period) / period
            return config.offset + config.amplitude * (2 * phase - 1)
        if signal_type == SignalType.SQUARE:
            period = 1.0 / max(config.frequency, 1e-9)
            phase = (t % period) / period
            return config.offset + (config.amplitude if phase < 0.5 else -config.amplitude)
        if signal_type == SignalType.TRIANGULAR:
            period = 1.0 / max(config.frequency, 1e-9)
            phase = (t % period) / period
            if phase < 0.5:
                return config.offset + config.amplitude * (4 * phase - 1)
            return config.offset + config.amplitude * (3 - 4 * phase)
        if signal_type == SignalType.EXPONENTIAL:
            return config.offset + config.amplitude * math.exp(-config.frequency * (t % 10))
        if signal_type == SignalType.LOGARITHMIC:
            return config.offset + config.amplitude * math.log1p(t % 10)
        if signal_type == SignalType.GAUSSIAN:
            middle = (config.min_val + config.max_val) / 2
            spread = (config.max_val - config.min_val) / 6 or 1.0
            return random.gauss(middle, spread)
        if signal_type == SignalType.POISSON:
            return _poisson((config.min_val + config.max_val) / 2)
        if signal_type == SignalType.MARKOV:
            return self._update_markov_state()
        if signal_type == SignalType.CHAOTIC:
            return self._update_chaotic_value()
        if config.custom_function:
            return self._custom(t)
        return self.value

    def _custom(self, t: float) -> float:
        allowed = {
            "t": t,
            "sin": math.sin,
            "cos": math.cos,
            "tan": math.tan,
            "exp": math.exp,
            "log": math.log,
            "sqrt": math.sqrt,
            "pi": math.pi,
            "abs": abs,
            "min": min,
            "max": max,
        }
        try:
            return float(eval(self.config.custom_function, {"__builtins__": {}}, allowed))
        except Exception:
            return self.value

    def generate_value(self, t: float | None = None) -> float | None:
        if t is None:
            t = 0.0
        base = self._base_value(t)
        base += self.config.drift_rate * t / 3600
        base = max(self.config.min_val, min(self.config.max_val, base))
        noisy = self._add_noise(base)
        anomalous = self._add_anomaly(noisy)
        spiked = self._add_spike(anomalous)
        missing = random.random() < self.config.missing_data_prob
        final = None if missing else spiked
        self.value = base if final is None else final
        self.history.append(
            {"value": final, "anomaly": anomalous != noisy, "spike": spiked != anomalous, "missing": missing}
        )
        return final

    def statistics(self) -> dict[str, float]:
        values = [entry["value"] for entry in self.history if entry["value"] is not None]
        if not values:
            return {}
        return {
            "count": float(len(values)),
            "mean": sum(values) / len(values),
            "min": min(values),
            "max": max(values),
            "anomalies": float(sum(1 for entry in self.history if entry["anomaly"])),
            "spikes": float(sum(1 for entry in self.history if entry["spike"])),
            "missing": float(sum(1 for entry in self.history if entry["missing"])),
        }
