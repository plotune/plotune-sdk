import pytest

from plotune_sdk import FormLayout
from plotune_sdk.errors import InvalidSettings
from plotune_sdk.runtime import PlotuneRuntime


def make_runtime():
    runtime = PlotuneRuntime(ext_name="settings-test")
    applied = {}

    @runtime.on_settings
    def form(_data=None):
        layout = FormLayout()
        layout.add_tab("Main").add_text("host", "Host", default="127.0.0.1", required=True).add_number(
            "port", "Port", default=9000, min_val=1, max_val=65535
        ).add_password("secret", "Secret").add_combobox("mode", "Mode", options=["A", "B"], default="A").add_checkbox(
            "auto", "Auto", default=True
        )
        layout.add_group("Tools").add_button("scan", "Scan")
        return layout

    @runtime.on_settings_apply
    def apply(values):
        applied.clear()
        applied.update(values)

    @runtime.on_settings_action
    def action(values, button):
        values = dict(values)
        values["host"] = "scanned"
        return values

    return runtime, applied


@pytest.mark.asyncio
async def test_form_defaults_become_values_and_passwords_are_booleans():
    runtime, _ = make_runtime()
    schema, values = await runtime.settings_payload(None)
    assert schema["fields"]["host"]["type"] == "text"
    assert values == {
        "host": "127.0.0.1",
        "port": 9000,
        "secret": False,
        "mode": "A",
        "auto": True,
    }


@pytest.mark.asyncio
async def test_apply_updates_values_and_password_semantics():
    runtime, applied = make_runtime()
    schema, values = await runtime.settings_payload(None)
    _schema, values = await runtime.apply_settings(
        {"host": "x", "port": 1, "secret": "hunter2", "mode": "B", "auto": False}, None, button=None
    )
    assert values["host"] == "x"
    assert values["secret"] is True
    assert values["mode"] == "B"
    assert values["auto"] is False
    assert applied["secret"] == "hunter2"
    _, values = await runtime.apply_settings(
        {"host": "x", "port": 1, "secret": False, "mode": "B", "auto": False}, None, button=None
    )
    assert values["secret"] is False


@pytest.mark.asyncio
async def test_an_invalid_field_does_not_change_anything():
    runtime, _ = make_runtime()
    await runtime.settings_payload(None)
    with pytest.raises(InvalidSettings) as error:
        await runtime.apply_settings({"host": "", "port": 1, "mode": "A", "auto": True}, None, button=None)
    assert "host" in error.value.fields
    assert runtime.settings_values["host"] == "127.0.0.1"


@pytest.mark.asyncio
async def test_a_number_out_of_range_is_refused():
    runtime, _ = make_runtime()
    with pytest.raises(InvalidSettings) as error:
        await runtime.apply_settings({"host": "x", "port": 70000, "mode": "A", "auto": True}, None, button=None)
    assert "port" in error.value.fields


@pytest.mark.asyncio
async def test_a_button_returns_the_new_values():
    runtime, _ = make_runtime()
    await runtime.settings_payload(None)
    _, values = await runtime.apply_settings({"host": "x", "port": 1, "mode": "A", "auto": True}, None, button="scan")
    assert values["host"] == "scanned"


@pytest.mark.asyncio
async def test_an_unknown_button_is_not_found():
    runtime, _ = make_runtime()
    from plotune_sdk.errors import RequestError

    with pytest.raises(RequestError) as error:
        await runtime.apply_settings({}, None, button="nope")
    assert error.value.code == "not_found"


@pytest.mark.asyncio
async def test_settings_can_be_saved_and_loaded(tmp_path):
    runtime, _ = make_runtime()
    await runtime.settings_payload(None)
    await runtime.apply_settings({"host": "x", "port": 12, "mode": "A", "auto": True}, None, button=None)
    path = tmp_path / "settings.json"
    runtime.save_settings(path)
    second, _ = make_runtime()
    second.load_settings(path)
    _, values = await second.settings_payload(None)
    assert values["host"] == "x"
    assert values["port"] == 12


@pytest.mark.asyncio
async def test_a_file_field_is_read_before_the_answer_and_kept_by_name():
    from plotune_sdk.forms import FormLayout
    from plotune_sdk.runtime import PlotuneRuntime

    class FakeSession:
        async def request_file_read(self, remote, offset, length):
            return b"ab"[:length]

    runtime = PlotuneRuntime(ext_name="file-settings-test")
    read = {}

    @runtime.on_settings
    def form(_data=None):
        layout = FormLayout()
        layout.add_tab("File").add_file("config", "Config", accept=["json"])
        return layout

    @runtime.on_settings_apply
    async def apply(values):
        form_file = values["config"]
        if form_file is not None and form_file.remote is not None:
            read["data"] = await form_file.read(0, 2)

    runtime._active_session = FakeSession()
    schema, values = await runtime.settings_payload(runtime._active_session)
    assert values["config"] is None
    _, values = await runtime.apply_settings(
        {"config": {"file": 5, "name": "motor.json", "size": 2}}, runtime._active_session, None
    )
    assert read["data"] == b"ab"
    assert values["config"] == {"name": "motor.json"}
    remote = runtime._settings_values["config"]
    assert remote == {"name": "motor.json"}
    _, values = await runtime.apply_settings({"config": {"name": "motor.json"}}, runtime._active_session, None)
    assert values["config"] == {"name": "motor.json"}
    _, values = await runtime.apply_settings({"config": None}, runtime._active_session, None)
    assert values["config"] is None
