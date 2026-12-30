import ctypes
import runpy
import sys
import traceback
from pathlib import Path

src = Path(__file__).resolve().parent
sys.path.insert(0, str(src))
try:
    runpy.run_path(
        str(src / ("dashboard.pyw" if "--dashboard" in sys.argv else "float_quota.pyw")),
        run_name="__main__",
    )
except Exception:
    ctypes.windll.user32.MessageBoxW(None, traceback.format_exc()[-1200:], "CodexQuota", 16)
