"""Behaviour of scripts/check-test-tags.py: the tag floors and the tests a changed file selects.

Runs the real script against a scratch copy of this checkout's plugins/reporails/ and scripts/ trees,
changed one file at a time, and once against this checkout.
Run: python3 -m pytest plugins/reporails/tests/test_test_tags.py
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.subsys_wrapper,
    pytest.mark.module("scripts/check-test-tags.py"),
]

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "check-test-tags.py"
TESTS = "plugins/reporails/tests"
BASELINE = f"{TESTS}/module-tag-baseline.json"
# Cut from this real file, parsed by the script under test and never run.
REAL_TESTS = (REPO / TESTS / "test_record_event.py").read_text(encoding="utf-8")
WRAPPER_TEST = "test_wrapper_falls_back_to_npx"
EXTRA_HEADER = "import pytest\n\npytestmark = pytest.mark.integration\n\n\n"
# The line of the module mark in the extra test file: the header, then the subsys mark, then the module mark.
MODULE_LINE = EXTRA_HEADER.count("\n") + 2


def real_test(name):
    """Returns one real test of test_record_event.py with its decorators."""
    match = re.search(rf"((?:@.*\n)+def {name}\(.*\n(?:(?:    .*)?\n)*)", REAL_TESTS)
    assert match, name
    return match.group(1).rstrip("\n") + "\n"


def git(root, *args):
    """Runs git in the scratch tree with an identity set for that one call only."""
    return subprocess.run(["git", "-c", "user.name=scratch", "-c", "user.email=scratch@example.com",
                           "-c", "commit.gpgsign=false", *args], cwd=root, capture_output=True, text=True, check=True)


def tree(tmp_path):
    """Copies the tracked files of the plugin's source, tests and scripts into tmp_path as a committed git repo."""
    listed = subprocess.run(["git", "ls-files", "plugins/reporails", "scripts"], cwd=REPO, capture_output=True, text=True, check=True)
    for rel in listed.stdout.splitlines():
        if (REPO / rel).is_file():
            (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / rel, tmp_path / rel)
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "scratch tree")
    return tmp_path


def plan(*files):
    """Runs scripts/test-changed.sh --plan for the files against this checkout."""
    return subprocess.run(["bash", str(REPO / "scripts" / "test-changed.sh"), "--plan", *files],
                          capture_output=True, text=True, timeout=120)


def with_extra_test(tmp_path, text):
    root = tree(tmp_path)
    (root / TESTS / "test_extra.py").write_text(EXTRA_HEADER + text)
    return root


def baseline_without(root, *entries):
    path = root / BASELINE
    path.write_text(json.dumps([e for e in json.loads(path.read_text()) if e not in entries], indent=2))


def run(root, *args):
    return subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), *args], capture_output=True, text=True, timeout=60)


def nodes(done):
    return [line[len("NODE "):] for line in done.stdout.splitlines() if line.startswith("NODE ")]


def test_a_copy_of_the_real_tree_passes(tmp_path):
    done = run(tree(tmp_path))
    assert (done.returncode, done.stdout) == (0, "")


def test_a_test_with_its_tags_stripped_fails_naming_the_test_and_the_reasons(tmp_path):
    bare = re.sub(r"@pytest\.mark\.[^\n]*\n", "", real_test(WRAPPER_TEST))
    done = run(with_extra_test(tmp_path, bare))
    assert done.returncode == 1
    lines = done.stdout.splitlines()
    node = f"{TESTS}/test_extra.py::{WRAPPER_TEST}"
    assert f"{node}: no subsys_<name> marker (registered: hooks, wrapper, agent)" in lines
    assert f"{node}: no module marker naming the source file it guards" in lines
    assert not any("test_record_event" in line for line in lines)


def test_a_test_with_two_lanes_fails_naming_the_lanes(tmp_path):
    two_lanes = "@pytest.mark.unit\n" + real_test(WRAPPER_TEST)
    done = run(with_extra_test(tmp_path, two_lanes))
    assert done.returncode == 1
    assert f"{TESTS}/test_extra.py::{WRAPPER_TEST}: needs exactly one lane of unit, integration, has 2" in done.stdout.splitlines()


def test_a_module_path_that_does_not_exist_fails_with_its_line(tmp_path):
    gone = real_test(WRAPPER_TEST).replace("plugins/reporails/bin/ails", "plugins/reporails/bin/ails-gone")
    done = run(with_extra_test(tmp_path, gone))
    assert done.returncode == 1
    node = f"{TESTS}/test_extra.py::{WRAPPER_TEST}"
    assert f"{node}: line {MODULE_LINE}: module path plugins/reporails/bin/ails-gone does not exist" in done.stdout.splitlines()


def test_an_unregistered_subsystem_fails(tmp_path):
    nope = real_test(WRAPPER_TEST).replace("subsys_wrapper", "subsys_nope")
    done = run(with_extra_test(tmp_path, nope))
    assert done.returncode == 1
    assert f"{TESTS}/test_extra.py::{WRAPPER_TEST}: subsys_nope is not registered (registered: hooks, wrapper, agent)" in done.stdout.splitlines()


@pytest.mark.parametrize("module", [
    "README.md",
    "LICENSE",
    f"{TESTS}/conftest.py",
    f"{TESTS}/test_record_event.py",
    "plugins/reporails/../../README.md",
    "scripts/../README.md",
])
def test_a_module_tag_naming_a_file_outside_the_source_roots_is_refused(tmp_path, module):
    weak = real_test(WRAPPER_TEST).replace("plugins/reporails/bin/ails", module)
    done = run(with_extra_test(tmp_path, weak))
    assert done.returncode == 1
    node = f"{TESTS}/test_extra.py::{WRAPPER_TEST}"
    assert (f"{node}: line {MODULE_LINE}: module path {module} is not a source file under plugins/reporails/ or scripts/"
            " (test files and files elsewhere are not modules)") in done.stdout.splitlines()


def test_a_module_tag_naming_a_scripts_file_counts_as_tagging_it(tmp_path):
    scripts = real_test(WRAPPER_TEST).replace("plugins/reporails/bin/ails", "scripts/check-version.sh")
    done = run(with_extra_test(tmp_path, scripts))
    assert done.returncode == 1
    assert done.stdout.splitlines() == [f"{BASELINE}::scripts/check-version.sh: now tagged by a test; remove it from the baseline"]


def test_a_nested_source_module_no_test_names_fails_unless_baselined(tmp_path):
    root = tree(tmp_path)
    baseline_without(root, "plugins/reporails/skills/ails/workflows/xray.md")
    done = run(root)
    assert done.returncode == 1
    assert done.stdout.splitlines() == [
        "plugins/reporails/skills/ails/workflows/xray.md: source module no test is tagged with; tag a test (the baseline only shrinks)"]


def test_a_scripts_file_no_test_names_fails_unless_baselined(tmp_path):
    root = tree(tmp_path)
    baseline_without(root, "scripts/test.sh")
    done = run(root)
    assert done.returncode == 1
    assert done.stdout.splitlines() == [
        "scripts/test.sh: source module no test is tagged with; tag a test (the baseline only shrinks)"]


def test_an_untracked_new_source_file_no_test_names_fails_naming_it(tmp_path):
    root = tree(tmp_path)
    # Header lines cut from the real plugins/reporails/hooks/ails-lookup.sh.
    (root / "plugins/reporails/hooks/new.sh").write_text("#!/usr/bin/env bash\nset -euo pipefail\n")
    done = run(root)
    assert done.returncode == 1
    assert done.stdout.splitlines() == [
        "plugins/reporails/hooks/new.sh: source module no test is tagged with; tag a test (the baseline only shrinks)"]


def test_a_baseline_entry_for_a_file_that_is_gone_fails(tmp_path):
    root = tree(tmp_path)
    (root / "scripts" / "test.sh").unlink()
    done = run(root)
    assert done.returncode == 1
    assert done.stdout.splitlines() == [f"{BASELINE}::scripts/test.sh: no such source module; remove it from the baseline"]


def test_a_one_module_change_selects_only_the_tests_tagged_with_it(tmp_path):
    done = run(tree(tmp_path), "--select", "plugins/reporails/bin/ails")
    assert done.returncode == 0
    assert nodes(done) == [
        f"{TESTS}/test_record_event.py::test_wrapper_runs_installed_ails_not_itself",
        f"{TESTS}/test_record_event.py::{WRAPPER_TEST}"]


def test_a_module_carried_by_two_test_files_selects_both(tmp_path):
    done = run(tree(tmp_path), "--select", "plugins/reporails/hooks/hooks.json")
    selected = nodes(done)
    assert f"{TESTS}/test_record_event.py::test_hooks_json_heal_entries_intact" in selected
    assert f"{TESTS}/test_heal_progress.py::HooksJsonTest::test_heal_notice_is_still_wired" in selected
    assert len(selected) == 5


def test_an_untagged_module_widens_to_its_subsystem(tmp_path):
    done = run(tree(tmp_path), "--select", "plugins/reporails/hooks/ails-lookup.sh")
    assert "NOTE plugins/reporails/hooks/ails-lookup.sh: no test tagged with it; widened to subsystem hooks" in done.stdout
    selected = nodes(done)
    assert f"{TESTS}/test_record_event.py::test_fake_ails_gets_args_and_exact_payload" in selected
    assert not any("test_wrapper" in n for n in selected)


def test_a_file_no_tag_or_subsystem_covers_prints_the_reach_all_line(tmp_path):
    done = run(tree(tmp_path), "--select", "plugins/reporails/mcp.json")
    assert done.stdout.splitlines() == [
        "FALLBACK reach-all: plugins/reporails/mcp.json (no tag or subsystem covers it)"]


def selected_line(done):
    lines = [line for line in done.stdout.splitlines() if line.startswith("selected tests: ")]
    assert len(lines) == 1, done.stdout
    return lines[0][len("selected tests: "):].split()


def test_a_skill_edit_selects_the_tagged_tests_and_every_test_file_naming_it():
    done = plan("plugins/reporails/skills/ails/SKILL.md")
    assert done.returncode == 0, done.stderr
    selected = selected_line(done)
    assert f"{TESTS}/test_remedy_agent.py" in selected
    assert any(n.startswith(f"{TESTS}/test_remedy_agent.py::") for n in selected)


def test_a_file_no_tag_or_subsystem_covers_takes_the_full_suite_fallback():
    done = plan("plugins/reporails/mcp.json")
    assert done.returncode == 0, done.stderr
    assert "FALLBACK full-suite: plugins/reporails/mcp.json" in done.stdout
    assert selected_line(done) == [TESTS]


def test_this_checkout_meets_the_floors():
    done = run(REPO)
    assert (done.returncode, done.stdout) == (0, "")
