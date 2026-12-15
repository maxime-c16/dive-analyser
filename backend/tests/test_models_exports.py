"""`app.models.__all__` names only models that exist.

Ruff skips F822 (undefined name in `__all__`) in `__init__.py`, so a model
deleted from the package but left in `__all__` would only fail at the first
`from app.models import *`.
"""
import app.models


def test_every_exported_model_name_resolves():
    missing = [name for name in app.models.__all__ if not hasattr(app.models, name)]
    assert missing == []
