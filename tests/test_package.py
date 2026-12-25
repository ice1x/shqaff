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


def test_version_is_0_2_1():
    assert shqaff.__version__ == "0.2.1"


def test_scheduler_api_is_exported():
    from shqaff import Schedule, Scheduler, create_scheduler, run_scheduler  # noqa: F401


def test_wheel_includes_the_scheduler_package():
    import re
    from pathlib import Path

    text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
    packages = re.search(r"^packages = \[(.*)\]", text, re.M).group(1)
    assert '"shqaff.scheduler"' in packages


def test_package_author_is_ice1x():
    import re
    from pathlib import Path

    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    authors = re.search(r"^authors = \[(.*?)\]", pyproject.read_text(), re.M | re.S)
    assert authors, "no authors in pyproject.toml"
    assert re.findall(r'name = "([^"]+)"', authors.group(1)) == ["ice1x"]
