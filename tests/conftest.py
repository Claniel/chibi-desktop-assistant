import os
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
# тестовете пишат в отделна папка, не в истинските настройки
os.environ.setdefault("PIXIE_DATA", str(ROOT / "data" / "test"))


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: бавни тестове (модели, браузър)")
    config.addinivalue_line("markers", "live: тестове с интернет")
