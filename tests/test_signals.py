import pytest

from plotune_sdk.signals import Signal, SignalRegistry, validate_definition


def test_a_definition_is_validated_and_normalized():
    definition = validate_definition(
        "motor/speed",
        name="speed",
        group=["motor"],
        unit="rpm",
        kind="enum",
        values={0: "Off", 1: "On"},
    )
    assert definition["group"] == ["motor"]
    assert definition["values"] == {"0": "Off", "1": "On"}
    assert definition["kind"] == "enum"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"key": ""},
        {"key": "x" * 257},
        {"key": "a", "kind": "text"},
        {"key": "a", "group": ["1", "2", "3", "4", "5", "6", "7", "8", "9"]},
        {"key": "a", "unit": "x" * 33},
        {"key": "a", "values": {"1.5": "x"}},
        {"key": "a", "values": {"a": "x"}},
    ],
)
def test_bad_definitions_are_refused(kwargs):
    with pytest.raises(ValueError):
        validate_definition(**kwargs)


def test_a_signal_drops_a_time_that_goes_back():
    signal = Signal(validate_definition("a"))
    assert signal._append(2.0, 1.0)
    assert not signal._append(1.0, 2.0)
    assert signal._append(2.0, 3.0)


def test_values_are_coerced_by_kind():
    boolean = Signal(validate_definition("b", kind="boolean"))
    boolean._runtime = None
    # Without a runtime push does nothing; the coercion is checked through the
    # private helper path used by push.
    from plotune_sdk.signals import _coerce_value

    assert _coerce_value(True, "boolean") == 1.0
    assert _coerce_value(False, "boolean") == 0.0
    with pytest.raises(ValueError):
        _coerce_value(2, "boolean")
    assert _coerce_value(None, "number") != _coerce_value(None, "number")  # NaN


def test_the_registry_refuses_a_duplicate_key():
    registry = SignalRegistry()
    registry.add(validate_definition("a"))
    with pytest.raises(ValueError):
        registry.add(validate_definition("a"))
    assert registry.get("a") is not None
    assert registry.remove("a") is not None
    assert registry.get("a") is None


def test_push_many_stores_arrays_and_drops_an_older_prefix():
    from array import array

    from plotune_sdk.runtime import PlotuneRuntime

    class Session:
        closed = False
        subscribed_keys = {"batch"}  # noqa: RUF012 - a test double

    runtime = PlotuneRuntime(ext_name="batch-test")
    signal = runtime.signal("batch")
    runtime._active_session = Session()
    times = array("d", [1.0, 1.001, 1.002])
    values = array("d", [1.0, 2.0, 3.0])
    signal.push_many(times, values)
    assert signal.pending_count() == 3
    assert runtime._pending_total == 3
    # A batch that starts before the last time keeps only the newer part.
    signal.push_many(array("d", [1.0015, 1.002, 1.003]), array("d", [4.0, 5.0, 6.0]))
    assert signal.pending_count() == 5
    taken_times, taken_values = signal._take_pending()
    assert list(taken_times) == [1.0, 1.001, 1.002, 1.002, 1.003]
    assert list(taken_values) == [1.0, 2.0, 3.0, 5.0, 6.0]
    assert runtime._pending_total == 5
    runtime._took_pending(5)
    assert runtime._pending_total == 0


def test_push_many_refuses_a_time_that_goes_back_inside_the_batch():
    from array import array

    from plotune_sdk.runtime import PlotuneRuntime

    class Session:
        closed = False
        subscribed_keys = {"batch"}  # noqa: RUF012 - a test double

    runtime = PlotuneRuntime(ext_name="batch-test")
    signal = runtime.signal("batch")
    runtime._active_session = Session()
    with pytest.raises(ValueError):
        signal.push_many(array("d", [2.0, 1.0]), array("d", [1.0, 2.0]))


def test_push_many_accepts_numpy_arrays():
    numpy = pytest.importorskip("numpy")
    from plotune_sdk.runtime import PlotuneRuntime

    class Session:
        closed = False
        subscribed_keys = {"batch"}  # noqa: RUF012 - a test double

    runtime = PlotuneRuntime(ext_name="batch-test")
    signal = runtime.signal("batch")
    runtime._active_session = Session()
    times = numpy.array([1.0, 1.001, 1.002], dtype=numpy.float64)
    values = numpy.array([1.0, 2.0, 3.0], dtype=numpy.float64)
    signal.push_many(times, values)
    assert signal.pending_count() == 3
    taken_times, taken_values = signal._take_pending()
    assert list(taken_times) == [1.0, 1.001, 1.002]
    assert list(taken_values) == [1.0, 2.0, 3.0]
