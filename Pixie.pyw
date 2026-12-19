"""Двоен клик → Пикси тръгва без черен прозорец (pythonw от .venv)."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
venv = ROOT / ".venv" / "Scripts" / "pythonw.exe"
if Path(sys.executable).resolve() != venv.resolve() and venv.exists():
    subprocess.Popen([str(venv), "-m", "pixie", *sys.argv[1:]], cwd=str(ROOT),
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    sys.exit(0)
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
from pixie.app import main  # noqa: E402

sys.exit(main())
