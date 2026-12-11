import subprocess
import sys
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "extension.py"


def test_the_conformance_suite_passes_against_the_fixture():
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "plotune_sdk.conformance",
            "--command",
            f"{sys.executable} {FIXTURE}",
        ],
        cwd=str(FIXTURE.parent),
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    assert "0 failed" in process.stdout
