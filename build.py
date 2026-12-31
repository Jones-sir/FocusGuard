# -*- coding: utf-8 -*-
"""Build FocusGuard.exe (windowed, onedir) with PyInstaller.

Usage:  python build.py   (needs `python -m pip install pyinstaller`)
"""
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYINSTALLER = Path(sys.executable).with_name("Scripts") / "pyinstaller.exe"
if not PYINSTALLER.exists():
    found = shutil.which("pyinstaller")
    if found:
        PYINSTALLER = Path(found)


def main() -> int:
    if not PYINSTALLER.exists():
        print("PyInstaller not found. Install it first: python -m pip install pyinstaller")
        return 1
    sys.path.insert(0, str(ROOT))
    import make_icon

    make_icon.build()
    vendor = ROOT / "vendor"
    dist = ROOT / "dist"
    stamp = time.strftime("%Y%m%d_%H%M%S")
    dist_tmp = ROOT / f"_dist_build_{stamp}"
    work_tmp = ROOT / f"_work_build_{stamp}"

    args = [
        str(PYINSTALLER),
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name", "FocusGuard",
        "--workpath", str(work_tmp),
        "--distpath", str(dist_tmp),
        "--icon", str(ROOT / "assets" / "icon.ico"),
        "--paths", str(vendor),
        "--add-data", f"{ROOT / 'assets' / 'icon.png'};assets",
        "--collect-all", "uiautomation",
        "--collect-all", "comtypes",
        "--collect-submodules", "pystray",
        "--hidden-import", "pystray._win32",
        "--hidden-import", "six",
        "--hidden-import", "comtypes.stream",
        str(ROOT / "main.py"),
    ]
    print("Running:", " ".join(args))
    proc = subprocess.run(args, cwd=str(ROOT))
    new_exe = dist_tmp / "FocusGuard" / "FocusGuard.exe"
    print("build exit:", proc.returncode, "exe exists:", new_exe.exists())
    if proc.returncode != 0 or not new_exe.exists():
        return 1

    # Publish by renaming (no bulk deletion): keep the previous build aside.
    for old, label in ((dist, "dist"), (ROOT / "build", "build")):
        if old.exists():
            old.rename(ROOT / f"_previous_{label}_{stamp}")
    dist_tmp.rename(dist)
    work_tmp.rename(ROOT / "build")
    print("published:", dist / "FocusGuard" / "FocusGuard.exe")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
