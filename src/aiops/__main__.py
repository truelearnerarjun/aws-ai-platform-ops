"""Allow ``python -m aiops <command>`` as an alias for ``python -m aiops.cli``."""

from aiops.cli import main

raise SystemExit(main())
