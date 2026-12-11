import pytest

from plotune_sdk.forms import FormLayout, validate_schema


def test_the_021_way_of_building_a_form_still_works():
    form = FormLayout()
    form.add_tab("Settings").add_text("host", "Host", default="127.0.0.1", required=True).add_number(
        "port", "Port", default=9000, min_val=1, max_val=65535
    ).add_password("secret", "Secret").add_combobox(
        "mode", "Mode", options=["Slow", "Fast"], default="Fast"
    ).add_checkbox(
        "auto", "Auto", default=True, required=True
    ).add_file(
        "config", "Config", accept=[".json"]
    )
    form.add_group("Tools").add_button("scan", "Scan", action={"url": "/scan"})
    schema = form.to_schema()
    assert schema["layout"][0]["type"] == "tab"
    assert schema["layout"][1]["type"] == "group"
    assert "default" not in schema["fields"]["host"]
    assert schema["fields"]["secret"]["type"] == "password"
    assert schema["fields"]["auto"]["type"] == "checkbox"
    assert "required" not in schema["fields"]["auto"]
    assert schema["fields"]["config"]["accept"] == ["json"]
    assert "action" not in schema["fields"]["scan"]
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
