"""Keep pytest's temp folders inside this module (repo standard: modules/<module>/.pytest_tmp_root/)."""
import os
from pathlib import Path


def pytest_configure(config):
    if not config.option.basetemp:
        root = Path(__file__).resolve().parents[1] / ".pytest_tmp_root"
        root.mkdir(exist_ok=True)
        config.option.basetemp = root / f"folder_mover-temp-{os.getpid()}"
