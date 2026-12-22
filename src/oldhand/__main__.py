"""Run Oldhand as `python -m oldhand` or `python /path/to/oldhand`.

The second form needs no PYTHONPATH, so a hook can start a source checkout.
"""

import sys
from pathlib import Path

if not __package__:
    # Python put this folder on the path; the package's parent belongs there.
    sys.path[0] = str(Path(__file__).resolve().parents[1])

from oldhand.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
