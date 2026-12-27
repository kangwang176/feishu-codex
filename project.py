"""The only workspace for Feishu threads. Respect Documents/Codex junctions."""
from pathlib import Path


def project_folder():
    return Path.home() / "Documents" / "Codex" / "feishu-codex"


def ensure_project():
    folder = project_folder()
    folder.mkdir(parents=True, exist_ok=True)
    if folder.is_symlink() or (hasattr(folder, "is_junction") and folder.is_junction()):
        raise OSError("Project cannot be a redirected subfolder")
    actual = folder.resolve(strict=True)
    if actual != folder.parent.resolve(strict=True) / "feishu-codex" or not actual.is_dir():
        raise OSError("Unexpected project directory")
    return actual
