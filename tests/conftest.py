"""Shared setup of the tests."""

import importlib.util

# These need Home Assistant and its test helpers. The other tests do not.
collect_ignore = (
    []
    if importlib.util.find_spec("pytest_homeassistant_custom_component")
    else ["ha", "gateway.py"]
)
