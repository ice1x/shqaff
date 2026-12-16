"""The PyPI publish workflow: trusted publishing, run on a GitHub release.

The workflow cannot run in tests, so these check its shape: what triggers it,
that it only publishes after the tests pass and the tag matches the package
version, and that it uses OIDC (no API token secret).
"""

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "publish.yml"


@pytest.fixture(scope="module")
def workflow():
    assert WORKFLOW.exists(), f"missing {WORKFLOW}"
    return yaml.safe_load(WORKFLOW.read_text())


def _triggers(wf):
    # PyYAML (YAML 1.1) reads the bare key ``on`` as boolean True.
    return wf.get("on", wf.get(True))


def _steps(job):
    return job.get("steps", [])


def _uses(job):
    return [s.get("uses", "") for s in _steps(job)]


def _runs(job):
    return "\n".join(s.get("run", "") for s in _steps(job))


def test_triggered_by_published_release(workflow):
    on = _triggers(workflow)
    assert on["release"]["types"] == ["published"]


def test_manual_dispatch_takes_a_tag(workflow):
    # For releases made before this workflow existed (v0.1.0).
    inputs = _triggers(workflow)["workflow_dispatch"]["inputs"]
    assert inputs["tag"]["required"] is True


def test_build_checks_tag_against_package_version(workflow):
    build = workflow["jobs"]["build"]
    script = _runs(build)
    assert "pyproject.toml" in script
    assert "python -m build" in script
    assert "twine check" in script
    assert any(u.startswith("actions/upload-artifact@") for u in _uses(build))


def test_build_checks_out_the_released_tag(workflow):
    checkout = next(
        s for s in _steps(workflow["jobs"]["build"])
        if s.get("uses", "").startswith("actions/checkout@")
    )
    assert "inputs.tag" in checkout["with"]["ref"]


def test_build_runs_after_tests(workflow):
    jobs = workflow["jobs"]
    assert "test" in jobs
    # the full suite, with real PostgreSQL and Redis
    assert "docker-compose.test.yml" in _runs(jobs["test"])
    assert jobs["build"]["needs"] == "test" or "test" in jobs["build"]["needs"]


def test_publish_uses_trusted_publishing(workflow):
    publish = workflow["jobs"]["publish"]
    assert publish["needs"] == "build" or "build" in publish["needs"]
    assert publish["permissions"]["id-token"] == "write"
    assert publish["environment"]["name"] == "pypi"
    assert any(
        u.startswith("pypa/gh-action-pypi-publish@") for u in _uses(publish)
    )


def test_no_api_token_secret():
    text = WORKFLOW.read_text()
    assert not re.search(r"secrets\.(PYPI|pypi)", text)
    assert "password:" not in text


def test_workflow_permissions_default_to_read_only(workflow):
    assert workflow["permissions"] == {"contents": "read"}
