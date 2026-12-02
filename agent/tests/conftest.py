import sys
from pathlib import Path

import pytest

# Make the source package importable when pytest is launched from the repository
# root without requiring a persistent PYTHONPATH setting.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kodra.config import settings


@pytest.fixture(autouse=True)
def use_explicit_mock_provider_for_tests():
    previous_provider = settings.provider
    previous_model = settings.model
    settings.provider = "mock"
    settings.model = None
    try:
        yield
    finally:
        settings.provider = previous_provider
        settings.model = previous_model
