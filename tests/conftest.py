"""Společné pomůcky pro testy."""
import sys
from pathlib import Path

import pytest
from PIL import Image

PROJECT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import prepis  # noqa: E402  (import až po úpravě cesty)


def snapshot(folder: Path) -> dict:
    return {path.name: path.stat().st_mtime for path in folder.iterdir()} if folder.exists() else {}


@pytest.fixture(autouse=True, scope="session")
def real_folders_stay_untouched():
    """Pojistka: žádný test nesmí změnit skutečné inbox/ a hotovo/ uživatele."""
    before = {name: snapshot(PROJECT_DIR / name) for name in ("inbox", "hotovo")}
    yield
    after = {name: snapshot(PROJECT_DIR / name) for name in ("inbox", "hotovo")}
    assert before == after, "Testy změnily skutečné složky inbox/ nebo hotovo/!"


@pytest.fixture
def folders(tmp_path):
    """Dočasné složky; pytest je po testu sám uklidí."""
    inbox, output = tmp_path / "inbox", tmp_path / "vystup"
    inbox.mkdir()
    return inbox, output


def make_image(path: Path, size=(800, 600)) -> Path:
    Image.new("RGB", size, (238, 228, 205)).save(path, quality=90)
    return path
