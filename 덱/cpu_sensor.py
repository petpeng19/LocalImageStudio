"""Read CPU package temperature from the bundled LibreHardwareMonitor library."""

import base64
import logging
import os
from pathlib import Path
import subprocess
import threading
import time


class CpuSensor:
    def __init__(self, root):
        self.root = root
        self.process = None
        self.sample = (0, None)
        self.stop = threading.Event()
        self.request = threading.Event()
        self.worker = None

    def value(self, max_age):
        if self.worker is None:
            self.worker = threading.Thread(target=self.run, name="CPU temperature", daemon=True)
            self.worker.start()
        self.request.set()
        timestamp, value = self.sample
        return value if time.monotonic() - timestamp < max_age else None

    def run(self):
        if not (self.root / "lhm" / "LibreHardwareMonitorLib.dll").exists():
            logging.warning("LibreHardwareMonitor CPU library is missing")
            return
        script = (self.root / "cpu_sensor.ps1").read_text(encoding="utf-8")
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        try:
            with subprocess.Popen(
                [str(shell), "-NoLogo", "-NoProfile", "-EncodedCommand", encoded],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env={**os.environ, "COMFYDECK_SENSOR_DIR": str(self.root / "lhm")},
                text=True, creationflags=subprocess.CREATE_NO_WINDOW,
            ) as child:
                self.process = child
                try:
                    while not self.stop.is_set():
                        if not self.request.wait(1):
                            continue
                        if self.stop.is_set():
                            break
                        self.request.clear()
                        child.stdin.write("\n")
                        child.stdin.flush()
                        line = child.stdout.readline().strip()
                        if not line:
                            logging.warning("LibreHardwareMonitor CPU reader exited")
                            break
                        result = None if line == "N/A" else float(line)
                        self.sample = (time.monotonic(), result)
                finally:
                    child.stdin.close()
        except (OSError, ValueError):
            if not self.stop.is_set():
                logging.exception("LibreHardwareMonitor CPU reader could not return a reading")
        finally:
            self.process = None

    def close(self):
        self.stop.set()
        self.request.set()
        if self.process and self.process.poll() is None:
            self.process.terminate()
