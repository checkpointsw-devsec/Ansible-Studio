"""Paths to resources distributed with Playbook Studio."""
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
ROOT = PACKAGE_DIR.parent
CALLBACK_DIR = PACKAGE_DIR / "execution" / "callbacks"
