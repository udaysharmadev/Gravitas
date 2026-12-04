"""Slow guard fixture: the OpenCode shim must time out and deny the call."""
import os
import time
from pathlib import Path

Path(os.environ["GRAVITAS_SLOW_GUARD_STARTED"]).write_text("started", encoding="utf-8")
time.sleep(30)
