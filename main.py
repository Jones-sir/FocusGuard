# -*- coding: utf-8 -*-
"""PyInstaller / source entry point for FocusGuard."""
import sys
from pathlib import Path

# When run from source, use the project-local build dependencies (vendor/).
_VENDOR = Path(__file__).resolve().parent / "vendor"
if _VENDOR.is_dir() and str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

from focusguard.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
