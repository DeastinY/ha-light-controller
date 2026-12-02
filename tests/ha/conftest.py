from pathlib import Path

import pytest

pytest_plugins = ["pytest_homeassistant_custom_component"]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    # the harness puts its own testing_config/custom_components first; add ours to the namespace
    import custom_components

    ours = str(Path(__file__).resolve().parents[2] / "custom_components")
    if ours not in custom_components.__path__:
        custom_components.__path__.insert(0, ours)
    yield
