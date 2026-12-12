"""Panels (contract section 14): live forms the extension describes and the app draws.

An extension declares a :class:`Panel` with pages, sections and items, much like
a :class:`~plotune_sdk.forms.FormLayout`.  Each copy the app opens is a
:class:`View` with its own values; the extension changes them with
:meth:`View.update` (or :meth:`Panel.update` for every view of the panel).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterable
from typing import Any

from plotune_sdk.contract import (
    LABEL_MAX,
    NOTIFY_ACTIONS_MAX,
    NOTIFY_TEXT_MAX,
    PANEL_DESCRIPTION_BYTES,
    PANEL_ITEMS_MAX,
    PANEL_PAGES_MAX,
    PANEL_SECTIONS_MAX,
    PANEL_TEXT_FIELD_MAX,
    PANEL_TEXT_MAX,
    SIGNAL_KINDS,
)
from plotune_sdk.forms import normalize_options

_KEY_RE = re.compile(r"^[a-z0-9-]{1,40}$")
_CONFIRM = ("none", "ask", "arm")
_TONES = ("good", "warning", "bad", "neutral")
INPUT_TYPES = ("number", "slider", "switch", "choice", "text")
DISPLAY_TYPES = ("value", "indicator", "meter", "pie")
UNSET: Any = object()


def check_key(key: object, what: str = "key") -> str:
    if not isinstance(key, str) or not _KEY_RE.match(key):
        raise ValueError(f"a {what} is 1 to 40 of a-z, 0-9 and -: {key!r}")
    return key


def _check_label(label: object, maximum: int = LABEL_MAX) -> str:
    if not isinstance(label, str) or not label:
        raise ValueError("a label is a non-empty string")
    if len(label) > maximum:
        raise ValueError(f"a label is at most {maximum} characters: {label!r}")
    return label


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} is a finite number: {value!r}")
    return value


def _span(item: dict[str, Any], span: int | None) -> dict[str, Any]:
    if span is not None:
        if isinstance(span, bool) or not isinstance(span, int) or not 1 <= span <= 4:
            raise ValueError("span is 1 to 4")
        item["span"] = span
    return item


def _confirm(item: dict[str, Any], confirm: str | None) -> dict[str, Any]:
    if confirm is not None:
        if confirm not in _CONFIRM:
            raise ValueError(f"confirm is one of {_CONFIRM}")
        item["confirm"] = confirm
    return item


def _clip(text: str, maximum: int) -> str:
    return text if len(text) <= maximum else text[: maximum - 1] + "…"


class _Items:
    """Items shared by pages and sections.  Every ``add_*`` returns ``self``."""

    def __init__(self, panel: Panel, node: dict[str, Any]):
        self.panel = panel
        self.node = node

    def _add(self, item: dict[str, Any], default: Any = UNSET):
        self.panel._register(item, default)
        self.node["items"].append(item)
        return self

    # -------------------------------------------------------------- inputs
    def add_number(
        self,
        key: str,
        label: str,
        default: float | None = None,
        min: float | None = None,
        max: float | None = None,
        step: float | None = None,
        unit: str | None = None,
        presets: Iterable[float] | None = None,
        confirm: str | None = None,
        span: int | None = None,
    ):
        item = self._range({"type": "number", "key": check_key(key), "label": _check_label(label)}, min, max, step)
        if unit is not None:
            item["unit"] = _check_label(unit, 32)
        if presets is not None:
            values = [_number(value, "a preset") for value in presets]
            if len(values) > 8:
                raise ValueError("at most 8 presets")
            item["presets"] = values
        return self._add(_span(_confirm(item, confirm), span), default if default is None else _number(default, key))

    def add_slider(
        self,
        key: str,
        label: str,
        default: float | None = None,
        min: float = 0,
        max: float = 100,
        step: float | None = None,
        unit: str | None = None,
        confirm: str | None = None,
        span: int | None = None,
    ):
        item = self._range({"type": "slider", "key": check_key(key), "label": _check_label(label)}, min, max, step)
        if unit is not None:
            item["unit"] = _check_label(unit, 32)
        return self._add(_span(_confirm(item, confirm), span), default if default is None else _number(default, key))

    def add_switch(
        self, key: str, label: str, default: bool | None = None, confirm: str | None = None, span: int | None = None
    ):
        item = {"type": "switch", "key": check_key(key), "label": _check_label(label)}
        return self._add(_span(_confirm(item, confirm), span), default if default is None else bool(default))

    def add_choice(
        self,
        key: str,
        label: str,
        options: Iterable[Any],
        default: str | float | None = None,
        confirm: str | None = None,
        span: int | None = None,
    ):
        """*options*: ``(value, label)`` pairs, ``{"value", "label"}`` dicts or plain values."""
        item = {
            "type": "choice",
            "key": check_key(key),
            "label": _check_label(label),
            "options": normalize_options(options),
        }
        return self._add(_span(_confirm(item, confirm), span), default)

    def add_text(
        self,
        key: str,
        label: str,
        default: str | None = None,
        max_length: int | None = None,
        confirm: str | None = None,
        span: int | None = None,
    ):
        item = {"type": "text", "key": check_key(key), "label": _check_label(label)}
        if max_length is not None:
            if isinstance(max_length, bool) or not isinstance(max_length, int) or not 1 <= max_length <= 256:
                raise ValueError("max_length is 1 to 256")
            item["maxLength"] = max_length
        return self._add(_span(_confirm(item, confirm), span), default)

    # ------------------------------------------------------------ displays
    def add_value(self, label: str, key: str | None = None, signal: str | None = None, span: int | None = None):
        """A value from ``values[key]``, or the latest sample of one of the extension's own signals."""
        return self._add(_span(self._display("value", label, key, signal), span))

    def add_indicator(self, key: str, label: str, span: int | None = None):
        """Shows ``{"tone": "good|warning|bad|neutral", "text": ...}``; see :func:`indicator`."""
        return self._add(_span(self._display("indicator", label, key, None), span))

    def add_meter(
        self,
        label: str,
        key: str | None = None,
        signal: str | None = None,
        min: float | None = None,
        max: float | None = None,
        span: int | None = None,
    ):
        item = self._range(self._display("meter", label, key, signal), min, max, None)
        return self._add(_span(item, span))

    def add_pie(self, key: str, label: str, span: int | None = None):
        """Shows ``[{"label", "value"}, ...]``."""
        return self._add(_span(self._display("pie", label, key, None), span))

    # ------------------------------------------------------- other items
    def add_button(self, action: str, label: str, confirm: str | None = None, span: int | None = None):
        item = {"type": "button", "action": check_key(action, "button action"), "label": _check_label(label)}
        return self._add(_span(_confirm(item, confirm), span))

    def add_link(self, label: str, url: str, span: int | None = None):
        if not isinstance(url, str) or not url.startswith("https://") or len(url) > 2048:
            raise ValueError(f"a link is an https address: {url!r}")
        return self._add(_span({"type": "link", "label": _check_label(label), "url": url}, span))

    def add_zone(
        self,
        key: str,
        label: str,
        kinds: Iterable[str] = ("number",),
        count: int = 1,
        required: bool = False,
        span: int | None = None,
    ):
        """A drop target for the app's signals; they arrive on a sink (see :meth:`Panel.on_zone`)."""
        kinds = list(dict.fromkeys(kinds))
        if not kinds or any(kind not in SIGNAL_KINDS for kind in kinds):
            raise ValueError(f"kinds are some of {SIGNAL_KINDS}")
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 8:
            raise ValueError("count is 1 to 8")
        item = {
            "type": "zone",
            "key": check_key(key),
            "label": _check_label(label),
            "kinds": kinds,
            "count": count,
            "required": bool(required),
        }
        return self._add(_span(item, span))

    # ------------------------------------------------------------- helpers
    @staticmethod
    def _range(item, minimum, maximum, step):
        if minimum is not None:
            item["min"] = _number(minimum, "min")
        if maximum is not None:
            item["max"] = _number(maximum, "max")
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ValueError(f"{item.get('key', item['label'])!r}: min is larger than max")
        if step is not None:
            if _number(step, "step") <= 0:
                raise ValueError("step is above 0")
            item["step"] = step
        return item

    @staticmethod
    def _display(kind, label, key, signal):
        item: dict[str, Any] = {"type": kind}
        if (key is None) == (signal is None):
            raise ValueError(f"a {kind} display has a key or a signal, not both")
        if key is not None:
            item["key"] = check_key(key)
        else:
            if kind not in ("value", "meter"):
                raise ValueError(f"a {kind} display takes no signal")
            if not isinstance(signal, str) or not 1 <= len(signal) <= 256:
                raise ValueError("a signal key is 1 to 256 characters")
            item["signal"] = signal
        item["label"] = _check_label(label)
        return item


class Section(_Items):
    pass


class Page(_Items):
    def add_section(self, label: str | None = None, columns: int | None = None) -> Section:
        node = _node("section", label, columns)
        self.node["items"].append(node)
        self.panel._sections += 1
        if self.panel._sections > PANEL_SECTIONS_MAX:
            raise ValueError(f"a panel has at most {PANEL_SECTIONS_MAX} sections")
        return Section(self.panel, node)


def _node(kind: str, label: str | None, columns: int | None) -> dict[str, Any]:
    node: dict[str, Any] = {"type": kind}
    if label is not None:
        node["label"] = _check_label(label)
    if columns is not None:
        if isinstance(columns, bool) or not isinstance(columns, int) or not 1 <= columns <= 4:
            raise ValueError("columns is 1 to 4")
        node["columns"] = columns
    node["items"] = []
    return node


class Panel:
    """A panel: its description, its handlers and its open views.

    Create it with :meth:`PlotuneRuntime.panel`.
    """

    def __init__(self, key: str, title: str, description: str | None = None, icon: str | None = None):
        self.key = check_key(key, "panel key")
        self.title = _check_label(title)
        if description is not None:
            _check_label(description, PANEL_TEXT_MAX)
        if icon is not None:
            _check_label(icon)
        self.description = description
        self.icon = icon
        self.rev = 0
        self.pages: list[dict[str, Any]] = []
        self.defaults: dict[str, Any] = {}
        self.inputs: dict[str, dict[str, Any]] = {}
        self.buttons: set[str] = set()
        self.zones: dict[str, dict[str, Any]] = {}
        self._keys: set[str] = set()
        self._items = 0
        self._sections = 0
        self._runtime = None
        self.open_handler: Callable[..., Any] | None = None
        self.set_handler: Callable[..., Any] | None = None
        self.action_handler: Callable[..., Any] | None = None
        self.close_handler: Callable[..., Any] | None = None
        self.zone_handler: Callable[..., Any] | None = None

    # ------------------------------------------------------------ building
    def add_page(self, label: str | None = None, columns: int | None = None) -> Page:
        if len(self.pages) >= PANEL_PAGES_MAX:
            raise ValueError(f"a panel has at most {PANEL_PAGES_MAX} pages")
        node = _node("page", label, columns)
        self.pages.append(node)
        return Page(self, node)

    def _register(self, item: dict[str, Any], default: Any) -> None:
        self._items += 1
        if self._items > PANEL_ITEMS_MAX:
            raise ValueError(f"a panel has at most {PANEL_ITEMS_MAX} items")
        name = item.get("key") or item.get("action")
        if name is not None:
            if name in self._keys:
                raise ValueError(f"{name!r} is used twice in panel {self.key!r}")
            self._keys.add(name)
        kind = item["type"]
        if kind in INPUT_TYPES:
            self.inputs[name] = item
            if default is not UNSET and default is not None:
                check_input(item, default)
                self.defaults[name] = default
        elif kind == "button":
            self.buttons.add(name)
        elif kind == "zone":
            self.zones[name] = item

    def layout(self) -> list[dict[str, Any]]:
        """The description sent in the answer to ``panel.open``."""
        if not self.pages:
            raise ValueError(f"panel {self.key!r} has no page")
        layout = json.loads(json.dumps(self.pages))
        validate_layout(layout)
        return layout

    def components(self) -> set[str]:
        """Every component the description uses, ``page`` and ``section`` included."""
        used: set[str] = set()

        def walk(nodes):
            for node in nodes:
                used.add(node["type"])
                if "items" in node:
                    walk(node["items"])

        walk(self.pages)
        return used

    def summary(self) -> dict[str, Any]:
        entry: dict[str, Any] = {"key": self.key, "title": self.title}
        if self.description is not None:
            entry["description"] = self.description
        if self.icon is not None:
            entry["icon"] = self.icon
        entry["rev"] = self.rev
        return entry

    def changed(self) -> None:
        """Call after changing the description: the app opens the panel again."""
        self.rev = (self.rev + 1) & 0xFFFFFFFF
        if self._runtime is not None:
            self._runtime._panels_changed()

    # ------------------------------------------------------------ handlers
    def on_open(self, func):
        """``func(view)`` starts the view's work.  It may set ``view.values`` or return a dict of values."""
        self.open_handler = func
        return func

    def on_set(self, func):
        """``func(view, key, value)`` returns the value now in effect (``None``: *value*) or raises
        :class:`~plotune_sdk.errors.Refused`."""
        self.set_handler = func
        return func

    def on_action(self, func):
        """``func(view, action)`` for a button; may raise :class:`~plotune_sdk.errors.Refused`."""
        self.action_handler = func
        return func

    def on_close(self, func):
        """``func(view)`` stops the view's work.  Also called when the connection ends."""
        self.close_handler = func
        return func

    def on_zone(self, func):
        """``func(view, key, sink)`` for signals dropped on zone *key*; set ``sink.on_batch`` in it."""
        self.zone_handler = func
        return func

    # --------------------------------------------------------------- views
    @property
    def views(self) -> list[View]:
        session = self._runtime._active_session if self._runtime is not None else None
        if session is None:
            return []
        return [view for view in session.views.values() if view.panel is self and not view.closed]

    def update(self, values: dict[str, Any] | None = None, actions: dict[str, Any] | None = None, message: Any = UNSET):
        """:meth:`View.update` for every open view of this panel."""
        for view in self.views:
            view.update(values, actions, message)


class View:
    """One open copy of a panel.  Its values, actions and message belong to it alone."""

    def __init__(self, panel: Panel, view_id: int, session):
        self.panel = panel
        self.id = view_id
        self.values: dict[str, Any] = dict(panel.defaults)
        self.actions: dict[str, dict[str, Any]] = {}
        self.message: str | None = None
        self.sinks: dict[str, Any] = {}
        self.closed = False
        self._opening = False
        self._session = session

    def update(self, values: dict[str, Any] | None = None, actions: dict[str, Any] | None = None, message: Any = UNSET):
        """Change values, button states or the status message; the app gets only what changed.

        *actions* maps a button's action to ``True``/``False`` or
        ``{"enabled": bool, "reason": str}``.  ``message=None`` clears the message.
        Safe to call from any thread.
        """
        notice: dict[str, Any] = {"type": "panel.update", "view": self.id}
        if values:
            changed = {}
            for key, value in values.items():
                check_value(key, value)
                if key not in self.values or self.values[key] != value or type(self.values[key]) is not type(value):
                    changed[key] = value
            self.values.update(changed)
            if changed:
                notice["values"] = changed
        if actions:
            changed_actions = {}
            for action, state in actions.items():
                state = action_state(self.panel, action, state)
                if self.actions.get(action) != state:
                    changed_actions[action] = state
            self.actions.update(changed_actions)
            if changed_actions:
                notice["actions"] = changed_actions
        if message is not UNSET:
            message = None if message is None else _clip(str(message), PANEL_TEXT_MAX) or None
            if message != self.message:
                self.message = message
                notice["message"] = message
        # While ``panel.open`` is answered, the answer carries the values.
        if len(notice) > 2 and not self.closed and not self._opening:
            self._session.send_soon(notice)


def action_state(panel: Panel, action: str, state: Any) -> dict[str, Any]:
    if action not in panel.buttons:
        raise ValueError(f"panel {panel.key!r} has no button {action!r}")
    if isinstance(state, bool):
        return {"enabled": state}
    if not isinstance(state, dict) or not isinstance(state.get("enabled"), bool):
        raise ValueError("an action state is True, False or {'enabled': bool, 'reason': str}")
    result = {"enabled": state["enabled"]}
    if state.get("reason"):
        result["reason"] = _clip(str(state["reason"]), PANEL_TEXT_MAX)
    return result


def indicator(tone: str, text: str) -> dict[str, str]:
    """A value for an indicator: *tone* is good, warning, bad or neutral."""
    return check_value("indicator", {"tone": tone, "text": text})


def check_value(key: str, value: Any) -> Any:
    """Raise ValueError when *value* is not a panel value (section 14.4)."""
    check_key(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        _number(value, key)
        return value
    if isinstance(value, str):
        if len(value) > PANEL_TEXT_FIELD_MAX:
            raise ValueError(f"{key!r}: a text value is at most 256 characters")
        return value
    if isinstance(value, dict):
        if value.get("tone") not in _TONES or not isinstance(value.get("text"), str) or len(value["text"]) > 64:
            raise ValueError(f"{key!r}: an indicator is {{'tone': good|warning|bad|neutral, 'text': ...}}")
        return value
    if isinstance(value, list):
        for entry in value:
            if not isinstance(entry, dict) or set(entry) != {"label", "value"}:
                raise ValueError(f"{key!r}: a pie is a list of {{'label', 'value'}}")
            _check_label(entry["label"])
            _number(entry["value"], key)
        return value
    raise ValueError(f"{key!r}: not a panel value: {value!r}")


def check_input(item: dict[str, Any], value: Any) -> None:
    """Raise ValueError when *value* is not valid for input *item*."""
    kind = item["type"]
    if kind in ("number", "slider"):
        _number(value, item["key"])
        if "min" in item and value < item["min"]:
            raise ValueError(f"At least {item['min']}")
        if "max" in item and value > item["max"]:
            raise ValueError(f"At most {item['max']}")
    elif kind == "switch":
        if not isinstance(value, bool):
            raise ValueError("On or off")
    elif kind == "choice":
        if isinstance(value, bool) or value not in [option["value"] for option in item["options"]]:
            raise ValueError("Not one of the options")
    elif kind == "text":
        if not isinstance(value, str) or len(value) > item.get("maxLength", 64):
            raise ValueError("Text too long")


def notify_message(
    key: str,
    title: str,
    text: str,
    level: str = "warning",
    actions: Iterable[Any] | None = None,
) -> dict[str, Any]:
    """A ``notify`` notice.  *actions*: ``(key, label)`` or ``(key, label, confirm)`` tuples, at most 3."""
    if not isinstance(key, str) or not 1 <= len(key) <= 40:
        raise ValueError("a warning key is 1 to 40 characters")
    if level not in ("warning", "critical"):
        raise ValueError("level is warning or critical")
    message: dict[str, Any] = {
        "type": "notify",
        "key": key,
        "level": level,
        "title": _check_label(title),
        "text": _check_label(text, NOTIFY_TEXT_MAX),
    }
    if actions:
        entries = []
        for action in actions:
            if isinstance(action, dict):
                action_key, label, confirm = action.get("key"), action.get("label"), action.get("confirm")
            else:
                action_key, label, *rest = action
                confirm = rest[0] if rest else None
            if not isinstance(action_key, str) or not 1 <= len(action_key) <= 40:
                raise ValueError("a warning action key is 1 to 40 characters")
            entries.append(_confirm({"key": action_key, "label": _check_label(label)}, confirm))
        if len(entries) > NOTIFY_ACTIONS_MAX:
            raise ValueError("a warning has at most 3 actions")
        message["actions"] = entries
    return message


def validate_layout(layout: Any, components: Iterable[str] | None = None) -> None:
    """Raise ValueError when *layout* breaks section 14.3 or uses a component not in *components*."""
    allowed = set(components) if components is not None else None
    if not isinstance(layout, list) or not 1 <= len(layout) <= PANEL_PAGES_MAX:
        raise ValueError("a layout is 1 to 8 pages")
    if len(json.dumps(layout, ensure_ascii=False).encode("utf-8")) > PANEL_DESCRIPTION_BYTES:
        raise ValueError("a description is at most 256 KiB")
    counts = {"items": 0, "sections": 0}
    names: set[str] = set()

    def use(kind):
        if allowed is not None and kind not in allowed:
            raise ValueError(f"component {kind!r} was not listed by the app")

    def node(entry, kind):
        if not isinstance(entry, dict) or entry.get("type") != kind or not isinstance(entry.get("items"), list):
            raise ValueError(f"a {kind} has type and items")
        use(kind)
        if "label" in entry:
            _check_label(entry["label"])
        if "columns" in entry and entry["columns"] not in (1, 2, 3, 4):
            raise ValueError("columns is 1 to 4")

    def item(entry):
        if not isinstance(entry, dict):
            raise ValueError("an item is an object")
        kind = entry.get("type")
        if kind not in INPUT_TYPES + DISPLAY_TYPES + ("button", "link", "zone"):
            raise ValueError(f"unknown item type {kind!r}")
        use(kind)
        counts["items"] += 1
        _check_label(entry.get("label"))
        name = entry.get("action") if kind == "button" else entry.get("key")
        if kind in DISPLAY_TYPES and "signal" in entry:
            if "key" in entry or kind not in ("value", "meter"):
                raise ValueError(f"a {kind} with a signal")
        elif kind != "link":
            check_key(name)
            if name in names:
                raise ValueError(f"{name!r} is used twice")
            names.add(name)
        if kind == "choice":
            normalize_options(entry.get("options") or [])
        if kind == "link" and not str(entry.get("url", "")).startswith("https://"):
            raise ValueError("a link is https")
        if kind == "zone":
            kinds = entry.get("kinds")
            if not isinstance(kinds, list) or not kinds or any(k not in SIGNAL_KINDS for k in kinds):
                raise ValueError("zone kinds")
            if entry.get("count") not in range(1, 9):
                raise ValueError("zone count is 1 to 8")
        if "confirm" in entry and entry["confirm"] not in _CONFIRM:
            raise ValueError("confirm is none, ask or arm")

    for page in layout:
        node(page, "page")
        for entry in page["items"]:
            if isinstance(entry, dict) and entry.get("type") == "section":
                node(entry, "section")
                counts["sections"] += 1
                for inner in entry["items"]:
                    item(inner)
            else:
                item(entry)
    if counts["sections"] > PANEL_SECTIONS_MAX or counts["items"] > PANEL_ITEMS_MAX:
        raise ValueError("at most 24 sections and 200 items")
