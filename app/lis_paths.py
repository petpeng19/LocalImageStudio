# -*- coding: utf-8 -*-
"""경로·상수."""
from pathlib import Path

APP_NAME = "LocalImageStudio"
APP_VERSION = "1.0.0"
APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
STATIC_DIR = APP_DIR / "static"
COMFY_DIR = ROOT / "comfyui"
MODELS_DIR = ROOT / "models"
VENV_PY = ROOT / "venv" / "Scripts" / "python.exe"
DATA_DIR = ROOT / "data"
COMFY_INPUT = DATA_DIR / "comfy_input"
COMFY_OUTPUT = DATA_DIR / "comfy_output"
COMFY_TEMP = DATA_DIR / "comfy_temp"
UPLOADS_DIR = DATA_DIR / "uploads"
RUN_DIR = DATA_DIR / "run"
HISTORY_FILE = DATA_DIR / "history.jsonl"
SETTINGS_FILE = DATA_DIR / "settings.json"
OUTPUT_DIR = ROOT / "출력 이미지"
LOGS_DIR = ROOT / "logs"
INSTANCE_FILE = RUN_DIR / "instance.json"
LOCK_FILE = RUN_DIR / "instance.lock"

DEFAULT_APP_PORT = 7865
DEFAULT_COMFY_PORT = 8190

for _d in (DATA_DIR, COMFY_INPUT, COMFY_OUTPUT, COMFY_TEMP, UPLOADS_DIR, RUN_DIR, OUTPUT_DIR, LOGS_DIR):
    _d.mkdir(parents=True, exist_ok=True)
