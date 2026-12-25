"""The calculator the assistant has (17% of 2350 was answered 401.5 from its head)."""
import pytest

from agentoodle.llm import arithmetic


def test_the_calculator_does_plain_sums_only():
    assert arithmetic.calculate("17/100*2350") == pytest.approx(399.5)
    assert arithmetic.calculate("100,000*(1+8/100)**5") == pytest.approx(146932.8077)
    assert arithmetic.calculate("pi*12**2") == pytest.approx(452.389, abs=1e-3)
    for bad in ("__import__('os').getcwd()", "x+1", "9**9**9", "1/0", "", None, "open('a')", "(1).real"):
        assert arithmetic.calculate(bad) is None
