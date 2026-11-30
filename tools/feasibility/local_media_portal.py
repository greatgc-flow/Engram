"""Source-checkout entry for the packaged media portal."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_sys"))
from core.media.portal import main, render, snapshot

if __name__ == "__main__":
    main()
