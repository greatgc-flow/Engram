"""Compatibility import for the packaged media report watcher."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_sys"))
from core.media.watch import ReportWatch, server
