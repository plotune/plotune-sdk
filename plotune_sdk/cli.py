"""Command line options of an extension.

The SDK consumes the options it owns and leaves everything else for the
extension, so an extension can still parse its own arguments.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass, field


@dataclass
class Options:
    host: str | None = None
    port: int | None = None
    new_token: bool = False
    allow_origins: list[str] = field(default_factory=list)
    data_dir: str | None = None
    rest: list[str] = field(default_factory=list)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--new-token", action="store_true", dest="new_token")
    parser.add_argument("--allow-origin", action="append", default=[], dest="allow_origins")
    parser.add_argument("--data-dir", dest="data_dir")
    return parser


def parse_args(argv: Sequence[str] | None = None) -> Options:
    parser = _parser()
    namespace, rest = parser.parse_known_args(list(argv or []))
    return Options(
        host=namespace.host,
        port=namespace.port,
        new_token=namespace.new_token,
        allow_origins=list(namespace.allow_origins),
        data_dir=namespace.data_dir,
        rest=rest,
    )


def usage() -> str:
    return "options: --host HOST --port PORT --new-token --allow-origin ORIGIN " "--data-dir DIR"
