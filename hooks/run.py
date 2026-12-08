"""Entry point for the plugin's hooks: python3 hooks/run.py <session-start|session-end>."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from mindmap.hooks import main  # noqa: E402

sys.exit(main(sys.argv))
