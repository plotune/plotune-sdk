"""The Sandbox extension on SDK 1.0.

It generates live signals with configurable shape, noise and anomalies.  The
settings form is the same shape as the sandbox of SDK 0.1.21.
"""

from __future__ import annotations

import asyncio
import time

from random_signal import AdvancedSignalGenerator, NoiseType, SignalConfig, SignalType

from plotune_sdk import FormLayout, InvalidSettings, PlotuneRuntime
from plotune_sdk.log import get_logger

logger = get_logger("sandbox")
runtime = PlotuneRuntime(ext_name="plotune-sandbox", persist_settings=True)

SIGNALS: dict[str, AdvancedSignalGenerator] = {}

SETTINGS = {
    "prefix": "Sandbox",
    "num_signals": 4,
    "min_val": 0.0,
    "max_val": 100.0,
    "seed": 42,
    "signal_type": SignalType.RANDOM_WALK.value,
    "frequency": 1.0,
    "amplitude": 50.0,
    "offset": 50.0,
    "drift_rate": 0.0,
    "noise_type": NoiseType.GAUSSIAN.value,
    "noise_level": 5.0,
    "anomaly_prob": 0.001,
    "anomaly_mult": 3.0,
    "spike_prob": 0.0005,
    "data_quality": 1.0,
    "missing_prob": 0.0,
    "custom_function": "",
    "enable_stats": True,
}

_producer_started = False


def _default(key):
    return SETTINGS.get(key)


def _unique_key(base: str) -> str:
    if base not in SIGNALS:
        return base
    index = 1
    while f"{base}_{index}" in SIGNALS:
        index += 1
    return f"{base}_{index}"


def _new_generator(values) -> AdvancedSignalGenerator:
    config = SignalConfig(
        signal_type=SignalType(values["signal_type"]),
        min_val=float(values["min_val"]),
        max_val=float(values["max_val"]),
        frequency=float(values["frequency"]),
        amplitude=float(values["amplitude"]),
        offset=float(values["offset"]),
        drift_rate=float(values["drift_rate"]),
        noise_type=NoiseType(values["noise_type"]),
        noise_level=float(values["noise_level"]),
        seed=int(values["seed"]) if values.get("seed") not in (None, "") else None,
        anomaly_probability=float(values["anomaly_prob"]),
        anomaly_multiplier=float(values["anomaly_mult"]),
        spike_probability=float(values["spike_prob"]),
        data_quality=float(values["data_quality"]),
        missing_data_prob=float(values["missing_prob"]),
        custom_function=values.get("custom_function") or None,
    )
    return AdvancedSignalGenerator(config)


@runtime.on_settings
def form(_data=None):
    layout = FormLayout()
    layout.add_tab("Basic").add_text("prefix", "Prefix", default=str(_default("prefix")), required=True).add_number(
        "num_signals",
        "Signals",
        default=int(_default("num_signals")),
        min_val=1,
        max_val=50,
        required=True,
    ).add_number("min_val", "Minimum", default=float(_default("min_val")), required=True).add_number(
        "max_val", "Maximum", default=float(_default("max_val")), required=True
    ).add_number(
        "seed", "Seed", default=int(_default("seed"))
    )
    layout.add_tab("Type").add_combobox(
        "signal_type",
        "Type",
        options=[item.value for item in SignalType],
        default=_default("signal_type"),
    ).add_number("frequency", "Frequency", default=float(_default("frequency")), min_val=0.01, max_val=100).add_number(
        "amplitude", "Amplitude", default=float(_default("amplitude")), min_val=0, max_val=1000
    ).add_number(
        "offset", "Offset", default=float(_default("offset")), min_val=-1000, max_val=1000
    ).add_number(
        "drift_rate", "Drift", default=float(_default("drift_rate")), min_val=-10, max_val=10
    )
    layout.add_tab("Noise").add_combobox(
        "noise_type",
        "Noise",
        options=[item.value for item in NoiseType],
        default=_default("noise_type"),
    ).add_number("noise_level", "Level", default=float(_default("noise_level")), min_val=0, max_val=100).add_number(
        "anomaly_prob", "Anomaly rate", default=float(_default("anomaly_prob")), min_val=0, max_val=1
    ).add_number(
        "anomaly_mult", "Anomaly gain", default=float(_default("anomaly_mult")), min_val=1, max_val=20
    ).add_number(
        "spike_prob", "Spike rate", default=float(_default("spike_prob")), min_val=0, max_val=1
    )
    layout.add_tab("Advanced").add_text(
        "custom_function", "Function", default=str(_default("custom_function"))
    ).add_number("data_quality", "Quality", default=float(_default("data_quality")), min_val=0, max_val=1).add_number(
        "missing_prob", "Missing rate", default=float(_default("missing_prob")), min_val=0, max_val=0.5
    ).add_checkbox(
        "enable_stats", "Stats", default=bool(_default("enable_stats"))
    )
    layout.add_tab("Manage").add_button("clear", "Clear")
    return layout


@runtime.on_settings_apply
def apply(values):
    if float(values["min_val"]) > float(values["max_val"]):
        raise InvalidSettings({"min_val": "Minimum is above maximum"})
    SETTINGS.update(values)
    for index in range(int(values["num_signals"])):
        base = f"{values['prefix']}_{index + 1:03d}"
        key = _unique_key(base)
        runtime.signal(key, name=key, group=["sandbox"], unit="", kind="number")
        SIGNALS[key] = _new_generator(values)
    runtime.set_status("running" if SIGNALS else "idle")


@runtime.on_settings_action
def action(values, button):
    if button == "clear":
        for key in list(SIGNALS):
            runtime.remove_signal(key)
            SIGNALS.pop(key, None)
        runtime.set_status("idle")
        return values
    raise InvalidSettings({button: "No such button"})


@runtime.on_sink
def open_sink(sink):
    if sink.mode == "events":
        return

    async def on_batch(batch):
        logger.debug("live sink %s: %d blocks", sink.id, len(batch))

    sink.on_batch = on_batch
    sink.on_close = lambda: None


@runtime.on_event
def log_event(event):
    logger.info("event %s at %.3f: %s", event.name, event.time, event.values)


@runtime.on_connect
async def start_producer(_session):
    global _producer_started
    runtime.set_status("running" if SIGNALS else "idle")
    if _producer_started:
        return
    _producer_started = True
    asyncio.create_task(_produce())


async def _produce():
    while True:
        now = time.time()
        for key, generator in list(SIGNALS.items()):
            signal = runtime.signal_get(key)
            if signal is None:
                continue
            value = generator.generate_value(now)
            if value is not None:
                signal.push(value, now)
        await asyncio.sleep(0.02)


runtime.load_settings()
SETTINGS.update(runtime.settings_values)
runtime.set_status("idle")

if __name__ == "__main__":
    runtime.start()
