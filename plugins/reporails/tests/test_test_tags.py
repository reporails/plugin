"""Behaviour of scripts/check-test-tags.py: the tag floors and the tests a changed file selects.

Runs the real script against a small tree built under tmp_path, and once against this checkout.
Run: python3 -m pytest plugins/reporails/tests/test_test_tags.py
"""
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.subsys_wrapper,
    pytest.mark.module("scripts/check-test-tags.py", "plugins/reporails/tests/conftest.py"),
]

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "check-test-tags.py"
CONFTEST = Path(__file__).with_name("conftest.py")
TAGGED = '''import pytest

pytestmark = pytest.mark.unit


@pytest.mark.subsys_hooks
@pytest.mark.module("plugins/reporails/hooks/a.sh")
def test_a():
    pass


@pytest.mark.subsys_wrapper
@pytest.mark.module("plugins/reporails/bin/b", "plugins/reporails/hooks/a.sh")
def test_b():
    pass
'''


def tree(tmp_path, extra_test=None):
    plugin = tmp_path / "plugins" / "reporails"
    (plugin / "tests").mkdir(parents=True)
    (plugin / "hooks").mkdir()
    (plugin / "bin").mkdir()
    for name in ("hooks/a.sh", "hooks/c.sh", "bin/b", "README.md"):
        (plugin / name).write_text("x\n")
    (plugin / "tests" / "conftest.py").write_text(CONFTEST.read_text())
    (plugin / "tests" / "test_tagged.py").write_text(TAGGED)
    (plugin / "tests" / "module-tag-baseline.json").write_text(
        '["plugins/reporails/hooks/c.sh", "plugins/reporails/README.md"]')
    if extra_test is not None:
        (plugin / "tests" / "test_extra.py").write_text(extra_test)
    return tmp_path


def run(root, *args):
    return subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), *args], capture_output=True, text=True, timeout=60)


def test_a_fully_tagged_tree_passes(tmp_path):
    done = run(tree(tmp_path))
    assert (done.returncode, done.stdout) == (0, "")


def test_an_untagged_test_fails_naming_the_test_and_the_reason(tmp_path):
    done = run(tree(tmp_path, "def test_bare():\n    pass\n"))
    assert done.returncode == 1
    lines = done.stdout.splitlines()
    assert "plugins/reporails/tests/test_extra.py::test_bare: needs exactly one lane of unit, integration, has 0" in lines
    assert any(l.startswith("plugins/reporails/tests/test_extra.py::test_bare: no subsys_") for l in lines)
    assert any(l.startswith("plugins/reporails/tests/test_extra.py::test_bare: no module marker") for l in lines)
    assert not any("test_tagged" in l for l in lines)


def test_a_module_path_that_does_not_exist_fails(tmp_path):
    extra = ('import pytest\n\n@pytest.mark.unit\n@pytest.mark.subsys_hooks\n'
             '@pytest.mark.module("plugins/reporails/hooks/gone.sh")\ndef test_x():\n    pass\n')
    done = run(tree(tmp_path, extra))
    assert done.returncode == 1
    assert "plugins/reporails/tests/test_extra.py::test_x: module path plugins/reporails/hooks/gone.sh does not exist" in done.stdout


def test_an_unregistered_subsystem_fails(tmp_path):
    extra = ('import pytest\n\n@pytest.mark.unit\n@pytest.mark.subsys_nope\n'
             '@pytest.mark.module("plugins/reporails/hooks/a.sh")\ndef test_x():\n    pass\n')
    done = run(tree(tmp_path, extra))
    assert done.returncode == 1
    assert "test_x: subsys_nope is not registered" in done.stdout


def test_a_source_module_no_test_names_fails_unless_baselined(tmp_path):
    root = tree(tmp_path)
    (root / "plugins" / "reporails" / "hooks" / "new.sh").write_text("x\n")
    done = run(root)
    assert done.returncode == 1
    assert done.stdout.startswith("plugins/reporails/hooks/new.sh: source module no test is tagged with")


def test_a_one_module_change_selects_only_the_tests_tagged_with_it(tmp_path):
    done = run(tree(tmp_path), "--select", "plugins/reporails/bin/b")
    assert done.returncode == 0
    assert [l for l in done.stdout.splitlines() if l.startswith("NODE")] == [
        "NODE plugins/reporails/tests/test_tagged.py::test_b"]


def test_a_module_carried_by_two_tests_selects_both(tmp_path):
    done = run(tree(tmp_path), "--select", "plugins/reporails/hooks/a.sh")
    assert sorted(l for l in done.stdout.splitlines() if l.startswith("NODE")) == [
        "NODE plugins/reporails/tests/test_tagged.py::test_a", "NODE plugins/reporails/tests/test_tagged.py::test_b"]


def test_an_untagged_module_widens_to_its_subsystem(tmp_path):
    done = run(tree(tmp_path), "--select", "plugins/reporails/hooks/c.sh")
    assert "NOTE plugins/reporails/hooks/c.sh: no test tagged with it; widened to subsystem hooks" in done.stdout
    assert [l for l in done.stdout.splitlines() if l.startswith("NODE")] == [
        "NODE plugins/reporails/tests/test_tagged.py::test_a"]


def test_a_file_no_tag_or_subsystem_covers_prints_the_reach_all_line(tmp_path):
    done = run(tree(tmp_path), "--select", "plugins/reporails/README.md")
    assert done.stdout.splitlines() == [
        "FALLBACK reach-all: plugins/reporails/README.md (no tag or subsystem covers it)"]


def test_this_checkout_meets_the_floors():
    done = run(REPO)
    assert (done.returncode, done.stdout) == (0, "")
