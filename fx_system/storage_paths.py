"""Explicit private data location; default preserves the legacy checkout layout."""
import os
from pathlib import Path


def storage_root(default):
    value = os.environ.get('FX_DATA_ROOT')
    if value is None:
        return Path(default)
    path = Path(value)
    if not value or not path.is_absolute() or path.is_symlink():
        raise ValueError('FX_DATA_ROOT requires an absolute non-symlink directory')
    return path.resolve()


def saved_input_path(root, relative, code_root):
    """Return (path, location rejected). A missing target is handled by its reader."""
    root = Path(root)
    if (not root.is_absolute() or root.is_symlink()
            or root.resolve().is_relative_to(code_root) or code_root.is_relative_to(root.resolve())):
        return None, True
    root = root.resolve()
    target = root / relative
    if any(p.is_symlink() for p in (target, *target.parents) if p.is_relative_to(root)):
        return None, False
    if not target.resolve().is_relative_to(root):
        return None, False
    return target, False
