"""Unit tests for the package's public API surface."""

import shqaff


def test_version_is_exposed():
    assert isinstance(shqaff.__version__, str)
    assert shqaff.__version__.count(".") >= 2


def test_public_api_is_importable():
    for name in shqaff.__all__:
        assert hasattr(shqaff, name), f"missing public export: {name}"


def test_key_symbols_present():
    from shqaff import (  # noqa: F401
        Consumer,
        Task,
        TaskQueue,
        TaskRepository,
        TaskStatus,
        create_task,
        process_once,
        register_consumer,
    )


def test_version_matches_pyproject():
    import re
    from pathlib import Path

    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    match = re.search(r'^version = "([^"]+)"', pyproject.read_text(), re.M)
    assert match, "no version in pyproject.toml"
    declared = match.group(1)
    assert shqaff.__version__ == declared


def test_version_is_0_1_0():
    assert shqaff.__version__ == "0.1.0"
