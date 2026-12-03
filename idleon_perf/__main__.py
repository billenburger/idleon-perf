import sys

if sys.version_info < (3, 10):
    sys.exit("idleon-perf needs Python 3.10 or newer, and this is Python %d.%d. "
             "Install a newer one from python.org, then run idleon-perf again." % sys.version_info[:2])

from .launcher import run  # noqa: E402

raise SystemExit(run())
