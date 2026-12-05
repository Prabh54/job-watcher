"""Builds mac/fill_jds.py from mac/fill_jds.template.py, copying the fit prompt and the visa
patterns from watcher.py so the Mac backfill scores and filters exactly like the cloud.
Run after changing either:  python3 mac/build.py"""
import os, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("DRY_RUN", "1")
import watcher as W
t = (HERE / "fill_jds.template.py").read_text()
t = t.replace("__FIT_SYSTEM__", repr(W.FIT_SYSTEM)).replace("__VISA_BLOCK_PATTERNS__", repr(W.VISA_BLOCK_PATTERNS))
(HERE / "fill_jds.py").write_text(t)
print("wrote mac/fill_jds.py")
