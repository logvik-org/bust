"""The regression gate of bench/run_bench.py, without running any EDA tool."""

import importlib.util
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "run_bench", os.path.join(_ROOT, "bench", "run_bench.py")
)
run_bench = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = run_bench
_spec.loader.exec_module(run_bench)

_BASELINE_RUN = {
    "xc7_lut": 100,
    "xc7_ff": 200,
    "ecp5_lut4": 300,
    "ecp5_ff": 200,
    "fmax_mhz_median": 100.0,
    "latency_cycles": 1,
}


def _compare(**changes):
    results = {"runs": {"bench": {**_BASELINE_RUN, **changes}}}
    return run_bench.compare_with_baseline(results, {"runs": {"bench": _BASELINE_RUN}})


def test_unchanged_results_pass():
    comparison = _compare()
    assert comparison.regressions == []
    assert comparison.improvements == []


def test_resource_rise_within_two_percent_passes():
    assert _compare(xc7_lut=102).regressions == []


def test_resource_rise_over_two_percent_fails():
    assert len(_compare(ecp5_ff=205).regressions) == 1


def test_fmax_drop_within_five_percent_passes():
    assert _compare(fmax_mhz_median=95.0).regressions == []


def test_fmax_drop_over_five_percent_fails():
    assert len(_compare(fmax_mhz_median=94.9).regressions) == 1


def test_improvements_are_reported():
    comparison = _compare(xc7_lut=90, fmax_mhz_median=110.0)
    assert comparison.regressions == []
    assert len(comparison.improvements) == 2


def test_runs_missing_from_the_baseline_do_not_fail():
    results = {"runs": {"new_run": _BASELINE_RUN}}
    comparison = run_bench.compare_with_baseline(results, {"runs": {}})
    assert comparison.regressions == []
    assert comparison.unbaselined == ["new_run"]


def test_baseline_covers_every_run():
    with open(os.path.join(_ROOT, "bench", "runs.json"), encoding="utf-8") as fp:
        run_names = [run["name"] for run in json.load(fp)["runs"]]
    with open(os.path.join(_ROOT, "bench", "baseline.json"), encoding="utf-8") as fp:
        baseline_names = list(json.load(fp)["runs"])
    assert baseline_names == run_names
