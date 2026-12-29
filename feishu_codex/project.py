"""Dedicated workspaces. Allow a Documents/Codex junction, never a redirected child."""
import re
from pathlib import Path


def project_folder():
    return Path.home() / "Documents" / "Codex" / "feishu-codex"


def ensure_project():
    folder = project_folder()
    folder.mkdir(parents=True, exist_ok=True)
    return checked_folder(folder)


def validate_name(name):
    if (not isinstance(name,str) or not re.fullmatch(r"[\w-][\w -]{0,47}",name)
            or name!=name.strip() or name.casefold() in ("default","feishu-codex")
            or re.fullmatch(r"(?i:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])",name)):
        raise ValueError("请用 1–48 个字母、汉字、数字、短横线、下划线或内部空格，避开 Windows 保留名和默认项目名。")
    return name


def checked_folder(folder):
    if folder.is_symlink() or (hasattr(folder, "is_junction") and folder.is_junction()):
        raise OSError("Project cannot be a redirected subfolder")
    actual = folder.resolve(strict=True)
    if (actual != folder.parent.resolve(strict=True) / folder.name or not actual.is_dir()
            or actual.drive.startswith("\\\\")):
        raise OSError("Unexpected project directory")
    return actual
