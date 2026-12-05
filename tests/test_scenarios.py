"""Every demo scenario must produce the outcome the outline promises."""

import pytest

from scenarios.harness import run_scenario
from scenarios.run_all import all_scenarios

SCENARIOS = all_scenarios()


def test_there_is_one_script_per_built_row():
    assert [s.NUMBER for s in SCENARIOS] == [*range(1, 10), 11]


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.__name__.split(".")[-1])
def test_scenario(scenario, stack):
    results = run_scenario(scenario, stack)
    assert results
    assert [what for what, ok in results if not ok] == []
