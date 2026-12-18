"""Запуск без окна консоли: так Jarvis стартует вместе с Windows."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis.app import main  # noqa: E402

raise SystemExit(main())
