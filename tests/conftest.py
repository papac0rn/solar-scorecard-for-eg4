import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["SOLAR_SCORECARD_HOME"] = tempfile.mkdtemp(prefix="scorecard-test-")   # never a real install
sys.path[:0] = [str(HERE.parent / "app"), str(HERE)]
