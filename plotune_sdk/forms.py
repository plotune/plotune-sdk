"""Settings forms.

A fluent form builder with the field set of contract version 2.  An extension describes a form; the app draws it in the extension's
source configuration window.  The extension never draws anything itself.

The builder keeps defaults for :meth:`initial_values`; they are not part of the
schema, because contract version 2 keeps current values in ``values``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from plotune_sdk.contract import LABEL_MAX, SIGNAL_KINDS  # noqa: F401  (re-exported context)

FIELD_TYPES = ("text", "password", "number", "combobox", "checkbox", "file", "button", "switch", "choice", "slider")
# Sent only after the app announced ``panels`` (contract 4.1, 6); else they are
# sent as the field type on the right.
PANEL_FIELD_TYPES = {"switch": "checkbox", "slider": "number", "choice": "combobox"}
_SECTION_TYPES = ("tab", "group")


def _check_label(label: object) -> str:
    if not isinstance(label, str) or not label:
        raise ValueError("a label must be a non-empty string")
    if len(label) > LABEL_MAX:
        raise ValueError(f"a label is at most {LABEL_MAX} characters: {label!r}")
    return label


def _check_key(key: object) -> str:
    if not isinstance(key, str) or not key:
        raise ValueError("a field key must be a non-empty string")
    return key


def _as_number(value: Any) -> int | float:
    if isinstance(value, bool):
        raise ValueError("a number default must be a number")
    if isinstance(value, (int, float)):
        return value
    raise ValueError(f"a number default must be a number: {value!r}")


class SectionBuilder:
    def __init__(self, section: dict[str, Any], form: FormLayout):
        self.section = section
        self.form = form

    def _add(self, key: str, definition: dict[str, Any], default: Any) -> SectionBuilder:
        key = _check_key(key)
        if key in self.form.fields:
            raise ValueError(f"field {key!r} is already defined")
        if key in ("id", "type", "re"):
            raise ValueError(f"field key {key!r} is reserved")
        self.form.fields[key] = definition
        self.form.defaults[key] = default
        self.section["fields"].append(key)
        return self

    def add_text(self, key: str, label: str, default: str = "", required: bool = False):
        return self._add(
            key,
            {"type": "text", "label": _check_label(label), "required": bool(required)},
            "" if default is None else str(default),
        )

    def add_password(self, key: str, label: str, required: bool = False):
        """A password field.  The extension never receives its value back."""
        return self._add(
            key,
            {"type": "password", "label": _check_label(label), "required": bool(required)},
            False,
        )

    def add_number(
        self,
        key: str,
        label: str,
        default: float = 0,
        min: float | None = None,
        max: float | None = None,
        required: bool = False,
        step: float | None = None,
        unit: str | None = None,
    ):
        definition = _number_definition("number", key, label, min, max, step, unit)
        definition["required"] = bool(required)
        return self._add(key, definition, _as_number(default))

    def add_slider(
        self,
        key: str,
        label: str,
        default: float | None = None,
        min: float = 0,
        max: float = 100,
        step: float | None = None,
        unit: str | None = None,
        required: bool = False,
    ):
        """A slider.  Apps without panels draw it as a number field."""
        definition = _number_definition("slider", key, label, min, max, step, unit)
        definition["required"] = bool(required)
        return self._add(key, definition, _as_number(definition["min"] if default is None else default))

    def add_combobox(
        self,
        key: str,
        label: str,
        options: Iterable[str],
        default: str = "",
        required: bool = False,
    ):
        choices = [str(option) for option in options]
        if not choices:
            raise ValueError(f"field {key!r}: a combobox needs options")
        if default is None or default == "" or default not in choices:
            default = choices[0]
        return self._add(
            key,
            {
                "type": "combobox",
                "label": _check_label(label),
                "options": choices,
                "required": bool(required),
            },
            default,
        )

    def add_checkbox(self, key: str, label: str, default: bool = False):
        return self._add(key, {"type": "checkbox", "label": _check_label(label)}, bool(default))

    def add_switch(self, key: str, label: str, default: bool = False):
        """An on/off switch.  Apps without panels draw it as a checkbox."""
        return self._add(key, {"type": "switch", "label": _check_label(label)}, bool(default))

    def add_choice(
        self,
        key: str,
        label: str,
        options: Iterable[Any],
        default: str | float | None = None,
        required: bool = False,
    ):
        """One of *options*: ``(value, label)`` pairs, ``{"value", "label"}``
        dicts or plain values.  Apps without panels draw it as a combobox."""
        choices = normalize_options(options)
        values = [option["value"] for option in choices]
        if default is None or default not in values:
            default = values[0]
        return self._add(
            key,
            {"type": "choice", "label": _check_label(label), "options": choices, "required": bool(required)},
            default,
        )

    def add_file(
        self,
        key: str,
        label: str,
        required: bool = False,
        accept: Iterable[str] | None = None,
    ):
        definition: dict[str, Any] = {
            "type": "file",
            "label": _check_label(label),
            "required": bool(required),
        }
        if accept is not None:
            formats = []
            for item in accept:
                text = str(item).lstrip(".").lower()
                if not text or "." in text:
                    raise ValueError(f"field {key!r}: a file format has no dot")
                formats.append(text)
            definition["accept"] = formats
        return self._add(key, definition, None)

    def add_button(self, key: str, label: str):
        """A button; the app sends ``settings.action`` with its key."""
        return self._add(
            key,
            {"type": "button", "label": _check_label(label)},
            _UNSET_BUTTON,
        )


_UNSET_BUTTON = object()


def _number_definition(kind, key, label, minimum, maximum, step, unit) -> dict[str, Any]:
    definition: dict[str, Any] = {"type": kind, "label": _check_label(label)}
    if minimum is not None:
        definition["min"] = _as_number(minimum)
    if maximum is not None:
        definition["max"] = _as_number(maximum)
    if definition.get("min") is not None and definition.get("max") is not None:
        if definition["min"] > definition["max"]:
            raise ValueError(f"field {key!r}: min is larger than max")
    if step is not None:
        definition["step"] = _as_number(step)
        if definition["step"] <= 0:
            raise ValueError(f"field {key!r}: step is above 0")
    if unit is not None:
        if not isinstance(unit, str) or len(unit) > 32:
            raise ValueError("a unit is at most 32 characters")
        definition["unit"] = unit
    return definition


def normalize_options(options: Iterable[Any]) -> list[dict[str, Any]]:
    """Choice options as ``[{"value", "label"}]``: at most 64, values unique."""
    result: list[dict[str, Any]] = []
    for option in options:
        if isinstance(option, dict):
            value, label = option.get("value"), option.get("label")
        elif isinstance(option, (tuple, list)) and len(option) == 2:
            value, label = option
        else:
            value, label = option, str(option)
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError(f"an option value is a string or a number: {value!r}")
        result.append({"value": value, "label": _check_label(label)})
    if not result or len(result) > 64:
        raise ValueError("a choice has 1 to 64 options")
    values = [option["value"] for option in result]
    if len(set(values)) != len(values):
        raise ValueError("choice option values are unique")
    labels = [option["label"] for option in result]
    if len(set(labels)) != len(labels):
        raise ValueError("choice option labels are unique")
    return result


def downgrade_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """The schema for an app without ``panels``: switch, slider and choice
    become checkbox, number and combobox (whose options are the labels)."""
    fields = {}
    for key, definition in schema["fields"].items():
        kind = definition["type"]
        if kind in PANEL_FIELD_TYPES:
            definition = dict(definition, type=PANEL_FIELD_TYPES[kind])
            if kind == "choice":
                definition["options"] = [option["label"] for option in definition["options"]]
        fields[key] = definition
    return {"layout": schema["layout"], "fields": fields}


class FormLayout:
    """A settings form: sections of fields, plus their defaults."""

    def __init__(self):
        self.sections: list[dict[str, Any]] = []
        self.fields: dict[str, dict[str, Any]] = {}
        self.defaults: dict[str, Any] = {}

    def add_tab(self, label: str) -> SectionBuilder:
        section = {"type": "tab", "label": _check_label(label), "fields": []}
        self.sections.append(section)
        return SectionBuilder(section, self)

    def add_group(self, label: str) -> SectionBuilder:
        section = {"type": "group", "label": _check_label(label), "fields": []}
        self.sections.append(section)
        return SectionBuilder(section, self)

    def to_schema(self) -> dict[str, Any]:
        schema = {
            "layout": [dict(section, fields=list(section["fields"])) for section in self.sections],
            "fields": {key: dict(definition) for key, definition in self.fields.items()},
        }
        validate_schema(schema)
        return schema

    def initial_values(self) -> dict[str, Any]:
        return {key: default for key, default in self.defaults.items() if default is not _UNSET_BUTTON}

    def button_keys(self) -> list[str]:
        return [key for key, default in self.defaults.items() if default is _UNSET_BUTTON]


def validate_schema(schema: Any) -> None:
    """Raise ValueError when *schema* is not a settings schema of version 2."""
    if not isinstance(schema, dict):
        raise ValueError("a settings schema is an object")
    layout = schema.get("layout")
    fields = schema.get("fields")
    if not isinstance(layout, list) or not isinstance(fields, dict):
        raise ValueError("a settings schema has layout and fields")
    seen: dict[str, int] = {}
    for section in layout:
        if not isinstance(section, dict):
            raise ValueError("a layout section is an object")
        if section.get("type") not in _SECTION_TYPES:
            raise ValueError("a layout section is a tab or a group")
        _check_label(section.get("label"))
        names = section.get("fields")
        if not isinstance(names, list):
            raise ValueError("a layout section has a fields list")
        for name in names:
            seen[name] = seen.get(name, 0) + 1
    for name, count in seen.items():
        if name not in fields:
            raise ValueError(f"layout names unknown field {name!r}")
        if count != 1:
            raise ValueError(f"field {name!r} is in more than one section")
    if set(fields) != set(seen):
        missing = sorted(set(fields) - set(seen))
        raise ValueError(f"fields not in a section: {missing}")
    for name, definition in fields.items():
        if not isinstance(definition, dict):
            raise ValueError(f"field {name!r} is an object")
        kind = definition.get("type")
        if kind not in FIELD_TYPES:
            raise ValueError(f"field {name!r} has an unknown type")
        _check_label(definition.get("label"))
        if kind in ("checkbox", "switch", "button"):
            if "required" in definition:
                raise ValueError(f"field {name!r}: required is not allowed here")
        elif not isinstance(definition.get("required", False), bool):
            raise ValueError(f"field {name!r}: required is a boolean")
        if kind in ("number", "slider"):
            for key in ("min", "max", "step"):
                if key in definition and not isinstance(definition[key], (int, float)):
                    raise ValueError(f"field {name!r}: {key} is a number")
            if "unit" in definition and not isinstance(definition["unit"], str):
                raise ValueError(f"field {name!r}: unit is a string")
        if kind == "combobox":
            options = definition.get("options")
            if not isinstance(options, list) or not options or not all(isinstance(o, str) for o in options):
                raise ValueError(f"field {name!r}: options is a non-empty list of strings")
        if kind == "choice":
            normalize_options(definition.get("options") or [])
        if kind == "file":
            accept = definition.get("accept")
            if accept is not None:
                if not isinstance(accept, list) or not all(isinstance(a, str) and "." not in a for a in accept):
                    raise ValueError(f"field {name!r}: accept is a list of formats without a dot")
