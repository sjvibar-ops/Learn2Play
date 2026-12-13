"""Prepare Flask static assets for Vercel's public asset serving."""

from pathlib import Path
import shutil


ROOT = Path(__file__).resolve().parent
STATIC_SOURCE = ROOT / "Frontend" / "static"
DEFAULT_OUTPUT = ROOT / "public" / "static"


def copy_static_assets(source: Path = STATIC_SOURCE, destination: Path = DEFAULT_OUTPUT) -> Path:
    """Copy Frontend/static into the target static output directory."""
    if not source.is_dir():
        raise FileNotFoundError(f"Static source directory not found: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, dirs_exist_ok=True)
    return destination


if __name__ == "__main__":
    copy_static_assets()
