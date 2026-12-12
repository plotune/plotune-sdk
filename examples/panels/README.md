# Motor simulator (panels)

A simulated motor with one panel, written with plotune-sdk 2.0. The panel sets the target speed and mode, shows the
speed, load and state, and takes a temperature signal on its zone; over the limit it shows a warning.

```bash
pip install "plotune-sdk>=2"
python3 main.py
```

Paste the printed address into Bridge Web or Desk, or let Desk start it from `plugin.json`. Panels need an app that
announces them; other apps still get the `motor/speed` signal.
