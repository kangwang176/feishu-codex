"""Feishu Codex Windows assistant."""
from pathlib import Path

# Both the checkout and PyInstaller bundle keep web/ and assets/ beside the package.
RESOURCE_ROOT = Path(__file__).resolve().parent.parent
