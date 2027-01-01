import subprocess
import sys

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process error mode")
def test_child_inherits_error_box_suppression():
    mode = int(subprocess.check_output(
        [sys.executable, "-I", "-c", "import ctypes; print(ctypes.windll.kernel32.GetErrorMode())"],
        timeout=10,
    ))
    sem_failcriticalerrors = 0x0001
    sem_nogpfaulterrorbox = 0x0002
    assert mode & sem_failcriticalerrors
    assert mode & sem_nogpfaulterrorbox
