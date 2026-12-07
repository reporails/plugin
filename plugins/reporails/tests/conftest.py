"""Registers the tag markers the plugin's tests carry; scripts/check-test-tags.py reads the tuples below."""

LANES = ("unit", "integration")
SUBSYSTEMS = ("hooks", "wrapper", "agent")


def pytest_configure(config):
    for lane in LANES:
        config.addinivalue_line("markers", f"{lane}: the test's lane")
    for name in SUBSYSTEMS:
        config.addinivalue_line("markers", f"subsys_{name}: the test guards the {name} subsystem")
    config.addinivalue_line("markers", "module(*paths): repo-relative source files the test guards")
