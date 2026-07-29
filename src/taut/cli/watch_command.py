from __future__ import annotations

import sys
from importlib import import_module
from typing import Any


def main(args: Any) -> int | None:
    """Run the watch command when its optional dependency is installed."""
    try:
        watch = import_module(".watch", __package__)
    except ModuleNotFoundError as error:
        if error.name != "watchdog" and not (error.name or "").startswith("watchdog."):
            raise

        print(
            'The watch command requires the optional "watch" extra. '
            'Install it with: pip install "taut.tk[watch]"',
            file=sys.stderr,
        )
        return 1

    return watch.main(args)
