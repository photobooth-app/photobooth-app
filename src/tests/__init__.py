from pathlib import Path

# absolute, because the tests do not run in the source tree, see conftest.py
ASSETS_PATH = Path(__file__).resolve().parent / "assets"
