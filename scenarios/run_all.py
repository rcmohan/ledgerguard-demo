"""Run the demo scenarios and check each outcome.

    python -m scenarios.run_all          # all
    python -m scenarios.run_all 2 3 8    # some
"""

import importlib
import pkgutil
import sys
from pathlib import Path

from .harness import main


def all_scenarios():
    names = sorted(
        m.name for m in pkgutil.iter_modules([str(Path(__file__).parent)])
        if m.name[0] == "s" and m.name[1:3].isdigit()
    )
    return [importlib.import_module(f"{__package__}.{name}") for name in names]


if __name__ == "__main__":
    wanted = {int(a) for a in sys.argv[1:]}
    chosen = [s for s in all_scenarios() if not wanted or s.NUMBER in wanted]
    if wanted - {s.NUMBER for s in chosen}:
        raise SystemExit("scenarios 1-9 exist; 10 and 11 are not built")
    raise SystemExit(main(chosen))
