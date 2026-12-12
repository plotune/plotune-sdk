import pytest

from plotune_sdk.forms import FormLayout, validate_schema


def test_a_form_is_built_fluently():
    form = FormLayout()
    form.add_tab("Settings").add_text("host", "Host", default="127.0.0.1", required=True).add_number(
        "port", "Port", default=9000, min=1, max=65535
    ).add_password("secret", "Secret").add_combobox(
        "mode", "Mode", options=["Slow", "Fast"], default="Fast"
    ).add_checkbox(
        "auto", "Auto", default=True
    ).add_file(
        "config", "Config", accept=[".json"]
    )
    form.add_group("Tools").add_button("scan", "Scan")
    schema = form.to_schema()
    assert schema["layout"][0]["type"] == "tab"
    assert schema["layout"][1]["type"] == "group"
    assert "default" not in schema["fields"]["host"]
    assert schema["fields"]["secret"]["type"] == "password"
    assert schema["fields"]["auto"]["type"] == "checkbox"
    assert "required" not in schema["fields"]["auto"]
    assert schema["fields"]["config"]["accept"] == ["json"]
    assert schema["fields"]["scan"] == {"type": "button", "label": "Scan"}
    values = form.initial_values()
    assert values["host"] == "127.0.0.1"
    assert values["port"] == 9000
    assert values["secret"] is False
    assert values["config"] is None
    assert "scan" not in values


def test_a_label_over_40_characters_is_refused():
    form = FormLayout()
    with pytest.raises(ValueError):
        form.add_tab("x" * 41)


def test_a_field_can_only_be_defined_once():
    form = FormLayout()
    section = form.add_tab("A")
    section.add_text("x", "X")
    with pytest.raises(ValueError):
        section.add_text("x", "X")


def test_a_file_format_is_stored_without_a_dot():
    form = FormLayout()
    form.add_tab("A").add_file("f", "F", accept=[".csv"])
    assert form.to_schema()["fields"]["f"]["accept"] == ["csv"]


def test_a_combobox_needs_options():
    form = FormLayout()
    with pytest.raises(ValueError):
        form.add_tab("A").add_combobox("c", "C", options=[])


def test_validate_schema_refuses_a_field_outside_a_section():
    schema = {
        "layout": [{"type": "tab", "label": "A", "fields": ["x"]}],
        "fields": {
            "x": {"type": "text", "label": "X"},
            "y": {"type": "text", "label": "Y"},
        },
    }
    with pytest.raises(ValueError):
        validate_schema(schema)


def test_validate_schema_refuses_required_on_a_button():
    schema = {
        "layout": [{"type": "tab", "label": "A", "fields": ["b"]}],
        "fields": {"b": {"type": "button", "label": "B", "required": True}},
    }
    with pytest.raises(ValueError):
        validate_schema(schema)


def test_the_removed_021_arguments_are_refused():
    section = FormLayout().add_tab("Settings")
    with pytest.raises(TypeError):
        section.add_number("port", "Port", min_val=1)
    with pytest.raises(TypeError):
        section.add_checkbox("auto", "Auto", required=True)
    with pytest.raises(TypeError):
        section.add_button("scan", "Scan", action={"url": "/scan"})


def test_switch_choice_and_slider_fields():
    form = FormLayout()
    form.add_tab("Motor").add_switch("enable", "Enable", default=True).add_choice(
        "mode", "Mode", options=[("pid", "PID"), ("open", "Open loop")], default="open"
    ).add_slider("target", "Target", min=0, max=3000, step=10, unit="rpm")
    schema = form.to_schema()
    assert schema["fields"]["enable"] == {"type": "switch", "label": "Enable"}
    assert schema["fields"]["mode"]["options"] == [
        {"value": "pid", "label": "PID"},
        {"value": "open", "label": "Open loop"},
    ]
    assert schema["fields"]["target"]["type"] == "slider"
    assert form.initial_values() == {"enable": True, "mode": "open", "target": 0}


def test_downgrade_schema_uses_the_old_names():
    from plotune_sdk.forms import downgrade_schema

    form = FormLayout()
    form.add_tab("Motor").add_switch("enable", "Enable").add_choice(
        "mode", "Mode", options=[("pid", "PID")]
    ).add_slider("target", "Target")
    fields = downgrade_schema(form.to_schema())["fields"]
    assert fields["enable"]["type"] == "checkbox"
    assert fields["mode"] == {"type": "combobox", "label": "Mode", "options": ["PID"], "required": False}
    assert fields["target"]["type"] == "number"
    validate_schema({"layout": form.to_schema()["layout"], "fields": fields})
