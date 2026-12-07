#!/usr/bin/env python3
"""Reads the pytest tags of the plugin's tests, checks the tag floors, and selects tests by changed file.

Usage:
  scripts/check-test-tags.py [--root DIR]            check the floors; exit 1 on any finding
  scripts/check-test-tags.py [--root DIR] --select FILE...
                                                      print the tests a changed source file reaches

Tags (pytest markers, read from the test files without importing them):
  lane       exactly one of the lanes registered in tests/conftest.py (LANES)
  subsystem  one or more `subsys_<name>` from tests/conftest.py (SUBSYSTEMS)
  module     one or more `@pytest.mark.module("<repo-relative path>", ...)`, each an existing file under
             a source root (SOURCE_ROOTS), never a test file or a file elsewhere
Marks apply from `pytestmark`, the class and the function, and add up. A mark inside a
`pytest.param(..., marks=...)` is not read.

Floors: every test carries a lane, a subsystem and a module; every source module under the source roots
(plugins/reporails/, scripts/), nested files included, is tagged by some test or listed in
tests/module-tag-baseline.json, which only shrinks.

--select prints one line per result: `NODE <pytest node id>` for a selected test, `NOTE <text>`
for the rule that selected it, `FALLBACK reach-all: <file> (<reason>)` when no tag or subsystem covers the file.
Selection order: tests tagged with the file, else every test of the file's subsystem, else reach-all.
Exit codes: 0 ok, 1 a floor failed, 2 usage error.
"""
import ast
import json
import posixpath
import subprocess
import sys
from pathlib import Path

PLUGIN_ROOT = "plugins/reporails"
# The only places a module tag may point into; the floor walks each recursively.
SOURCE_ROOTS = (PLUGIN_ROOT, "scripts")
TESTS_DIR = f"{PLUGIN_ROOT}/tests"
BASELINE = f"{TESTS_DIR}/module-tag-baseline.json"
# The subsystem a source file belongs to when no test is tagged with it.
SUBSYSTEM_DIRS = {
    f"{PLUGIN_ROOT}/hooks/": "hooks",
    f"{PLUGIN_ROOT}/bin/": "wrapper",
    f"{PLUGIN_ROOT}/agents/": "agent",
    f"{PLUGIN_ROOT}/skills/": "agent",
}


def constants(path):
    """Reads the LANES and SUBSYSTEMS tuples from a conftest without importing it."""
    found = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ("LANES", "SUBSYSTEMS"):
                found[node.targets[0].id] = tuple(ast.literal_eval(node.value))
    return found.get("LANES", ()), found.get("SUBSYSTEMS", ())


def marks_of(nodes):
    """Yields (name, [(literal arg, line)]) for every `pytest.mark.<name>[(...)]` in the expressions."""
    for expr in nodes:
        for item in expr.elts if isinstance(expr, (ast.List, ast.Tuple)) else [expr]:
            call = item if isinstance(item, ast.Call) else None
            target = call.func if call else item
            if (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Attribute)
                    and target.value.attr == "mark" and isinstance(target.value.value, ast.Name)
                    and target.value.value.id == "pytest"):
                args = [(a.value, a.lineno) for a in call.args if isinstance(a, ast.Constant)] if call else []
                yield target.attr, args


def collect(path, rel):
    """Returns [(node id, [(mark, args)])] for each test function of a test file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    file_marks = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            file_marks += list(marks_of([node.value]))
    tests = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            tests.append((f"{rel}::{node.name}", file_marks + list(marks_of(node.decorator_list))))
        elif isinstance(node, ast.ClassDef):
            class_marks = file_marks + list(marks_of(node.decorator_list))
            for sub in node.body:
                if isinstance(sub, ast.FunctionDef) and sub.name.startswith("test_"):
                    tests.append((f"{rel}::{node.name}::{sub.name}", class_marks + list(marks_of(sub.decorator_list))))
    return tests


def read_tests(root):
    tests = []
    for path in sorted((root / TESTS_DIR).glob("test_*.py")):
        tests += collect(path, path.relative_to(root).as_posix())
    return tests


def tags(marks):
    """Returns (lanes, subsystems, [(module path, line)]) of a test's marks."""
    modules = [a for name, args in marks if name == "module" for a in args]
    subsystems = [name[len("subsys_"):] for name, _ in marks if name.startswith("subsys_")]
    lanes = [name for name, _ in marks if name in ("unit", "integration")]
    return lanes, subsystems, modules


def is_source(path):
    """True for a normalised repo-relative path inside a source root, outside the tests and caches."""
    return (posixpath.normpath(path) == path and any(path.startswith(f"{r}/") for r in SOURCE_ROOTS)
            and not path.startswith(f"{TESTS_DIR}/") and "__pycache__" not in path)


def source_modules(root):
    """Lists the source files: tracked plus untracked-not-ignored ones, minus those deleted from disk."""
    done = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", *SOURCE_ROOTS],
                          cwd=root, capture_output=True, text=True)
    if done.returncode == 0 and done.stdout.strip():
        files = [f for f in done.stdout.split("\n") if f and (root / f).is_file()]
    else:
        files = [p.relative_to(root).as_posix() for r in SOURCE_ROOTS for p in (root / r).rglob("*") if p.is_file()]
    return sorted(f for f in files if f and is_source(f))


def check(root):
    lane_names, subsys_names = constants(root / TESTS_DIR / "conftest.py")
    problems = []
    tagged = set()
    for node_id, marks in read_tests(root):
        lanes, subsystems, modules = tags(marks)
        if len(lanes) != 1:
            problems.append(f"{node_id}: needs exactly one lane of {', '.join(lane_names)}, has {len(lanes)}")
        if not subsystems:
            problems.append(f"{node_id}: no subsys_<name> marker (registered: {', '.join(subsys_names)})")
        for name in subsystems:
            if name not in subsys_names:
                problems.append(f"{node_id}: subsys_{name} is not registered (registered: {', '.join(subsys_names)})")
        if not modules:
            problems.append(f"{node_id}: no module marker naming the source file it guards")
        for module, line in modules:
            if not is_source(module):
                problems.append(f"{node_id}: line {line}: module path {module} is not a source file under "
                                f"{' or '.join(f'{r}/' for r in SOURCE_ROOTS)} (test files and files elsewhere are not modules)")
            elif (root / module).is_file():
                tagged.add(module)
            else:
                problems.append(f"{node_id}: line {line}: module path {module} does not exist")
    baseline_file = root / BASELINE
    baseline = set(json.loads(baseline_file.read_text(encoding="utf-8"))) if baseline_file.is_file() else set()
    sources = set(source_modules(root))
    for module in sorted(sources - tagged - baseline):
        problems.append(f"{module}: source module no test is tagged with; tag a test (the baseline only shrinks)")
    for module in sorted(baseline & tagged):
        problems.append(f"{BASELINE}::{module}: now tagged by a test; remove it from the baseline")
    for module in sorted(baseline - sources):
        problems.append(f"{BASELINE}::{module}: no such source module; remove it from the baseline")
    return problems


def select(root, files):
    tests = [(node_id, *tags(marks)) for node_id, marks in read_tests(root)]
    for f in files:
        hits = [t for t in tests if f in [path for path, _ in t[3]]]
        if hits:
            print(f"NOTE {f}: tagged tests")
        else:
            subsystem = next((s for prefix, s in SUBSYSTEM_DIRS.items() if f.startswith(prefix)), None)
            hits = [t for t in tests if subsystem in t[2]] if subsystem else []
            if hits:
                print(f"NOTE {f}: no test tagged with it; widened to subsystem {subsystem}")
        if not hits:
            print(f"FALLBACK reach-all: {f} (no tag or subsystem covers it)")
        for t in hits:
            print(f"NODE {t[0]}")


def main(argv):
    root = Path(__file__).resolve().parents[1]
    files = None
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--root" and args:
            root = Path(args.pop(0)).resolve()
        elif arg == "--select":
            files = []
        elif files is not None and not arg.startswith("-"):
            files.append(arg)
        else:
            print("Usage: scripts/check-test-tags.py [--root DIR] [--select FILE...]", file=sys.stderr)
            return 2
    if files is not None:
        select(root, files)
        return 0
    problems = check(root)
    for line in problems:
        print(line)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
