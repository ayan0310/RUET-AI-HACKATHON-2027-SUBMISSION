"""Keep test artifacts in the project, independent of Windows TEMP settings."""
from pathlib import Path
from uuid import uuid4


def pytest_configure(config):
    if config.option.basetemp is None:
        # A unique directory also avoids reusing a restricted directory created
        # by another Windows account (for example, an agent sandbox).
        root = Path(config.rootpath).resolve()
        parent = root / ".test-artifacts" / "tmp"
        parent.mkdir(parents=True, exist_ok=True)
        config.option.basetemp = str(parent / uuid4().hex)
