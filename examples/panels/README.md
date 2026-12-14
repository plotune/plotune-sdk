# Motor simulator (panels)

A simulated motor with one panel, written with plotune-sdk 2.0. The panel sets the target speed and mode, shows the
speed, load and state, and takes a temperature signal on its zone; over the limit it shows a warning.

```bash
python3 -m venv .venv
.venv/bin/pip install "plotune-sdk>=2"
./run.sh
```

`plugin.json` starts `./run.sh`, which runs `main.py` with the folder's `.venv`, because Desk does not start a
program that links outside the extension's folder (see "Install" in the SDK README).  On Windows set
`"run": ["python", "main.py"]` instead.

Paste the printed address into Bridge Web or Desk, or let Desk start it from `plugin.json`. Panels need an app that
announces them; other apps still get the `motor/speed` signal.
