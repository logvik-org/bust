"""Synthesize bust's generated RTL with open-source tools and gate on regressions.

Every run in runs.json is generated with bust, synthesized with GHDL and Yosys
for Xilinx 7-series and ECP5, and placed and routed with nextpnr-ecp5 once per
seed. Results are compared with baseline.json.

    python bench/run_bench.py                      # measure, compare, exit 1 on regression
    python bench/run_bench.py --write-baseline     # measure and overwrite baseline.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import hashlib
import subprocess
import sys
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
RUNS_FILE = BENCH_DIR / "runs.json"
BASELINE_FILE = BENCH_DIR / "baseline.json"

# Thresholds agreed in issue #273.
MAX_RESOURCE_RISE = 0.02
MAX_FMAX_DROP = 0.05

RESOURCE_METRICS = ("xc7_lut", "xc7_ff", "ecp5_lut4", "ecp5_ff")
GHDL_FLAGS = ("--std=08", "-frelaxed", "-fsynopsys")
# The IPBus endpoint uses the record types of the IPBus firmware, at the tag that
# sim/Dockerfile pins.
IPBUS_PACKAGE_URL = (
    "https://raw.githubusercontent.com/ipbus/ipbus-firmware/v1.16/"
    "components/ipbus_core/firmware/hdl/ipbus_package.vhd"
)
IPBUS_PACKAGE_SHA256 = (
    "4a01e2de131a0e9fbfa2df28a280b31ab7626df2299e9709314ba998a8296f85"
)
# The order in which the generated files depend on each other.
HDL_FILE_SUFFIXES = ("_localbus_pkg", "_regfile_pkg", "_regfile", "_endpoint", "")


@dataclass
class Run:
    name: str
    map_path: Path
    description: str
    latency_cycles: int
    bus: str | None = None
    generics: dict[str, str] = field(default_factory=dict)


def load_runs(runs_config: dict) -> list[Run]:
    return [
        Run(
            name=entry["name"],
            map_path=BENCH_DIR / entry["map"],
            description=entry["description"],
            latency_cycles=entry["latency_cycles"],
            bus=entry.get("bus"),
            generics=entry.get("generics", {}),
        )
        for entry in runs_config["runs"]
    ]


def run_tool(args: list[str], cwd: Path, log_name: str) -> str:
    completed = subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, check=False
    )
    (cwd / log_name).write_text(completed.stdout + completed.stderr)
    if completed.returncode != 0:
        tail = "\n".join((completed.stdout + completed.stderr).splitlines()[-20:])
        raise RuntimeError(f"{args[0]} failed in {cwd}:\n{tail}")
    return completed.stdout


def first_line_of(args: list[str]) -> str:
    completed = subprocess.run(args, capture_output=True, text=True, check=True)
    return (completed.stdout or completed.stderr).splitlines()[0].strip()


def tool_versions() -> dict[str, str]:
    return {
        "yosys": first_line_of(["yosys", "-V"]),
        "ghdl": first_line_of(["ghdl", "--version"]),
        "nextpnr-ecp5": first_line_of(["nextpnr-ecp5", "--version"]),
    }


def write_run_map(run: Run, work_dir: Path) -> tuple[Path, str]:
    register_map = json.loads(run.map_path.read_text())
    module_name = run.name
    register_map["module"]["name"] = module_name
    if run.bus:
        register_map["bus"]["type"] = run.bus
    map_file = work_dir / f"{module_name}.json"
    map_file.write_text(json.dumps(register_map, indent=2))
    return map_file, module_name


def generate_hdl(run: Run, work_dir: Path) -> tuple[list[Path], str]:
    map_file, module_name = write_run_map(run, work_dir)
    run_tool(
        [sys.executable, "-m", "bust", str(map_file), "-o", str(work_dir), "-d", "-i"],
        work_dir,
        "bust.log",
    )
    hdl_dir = work_dir / module_name / "hdl"
    ordered_files = []
    for suffix in HDL_FILE_SUFFIXES:
        if suffix == "_endpoint":
            ordered_files += sorted(hdl_dir.glob(f"{module_name}_*_endpoint.vhd"))
        else:
            ordered_files.append(hdl_dir / f"{module_name}{suffix}.vhd")
    return ordered_files, module_name


def ghdl_read_command(top: str, run: Run, ghdl_work: Path) -> str:
    generic_flags = " ".join(
        f"-g{name}={value}" for name, value in run.generics.items()
    )
    return f"ghdl {' '.join(GHDL_FLAGS)} {generic_flags} --workdir={ghdl_work} -P{ghdl_work} {top}"


def download_ipbus_package(target: Path) -> Path:
    content = urllib.request.urlopen(IPBUS_PACKAGE_URL, timeout=60).read()
    digest = hashlib.sha256(content).hexdigest()
    if digest != IPBUS_PACKAGE_SHA256:
        raise RuntimeError(
            f"{IPBUS_PACKAGE_URL} has sha256 {digest}, expected {IPBUS_PACKAGE_SHA256}"
        )
    target.write_bytes(content)
    return target


def analyse_ipbus_library(ghdl_work: Path, work_dir: Path) -> None:
    package = download_ipbus_package(work_dir / "ipbus_package.vhd")
    run_tool(
        [
            "ghdl",
            "-a",
            *GHDL_FLAGS,
            "--work=ipbus",
            f"--workdir={ghdl_work}",
            str(package),
        ],
        work_dir,
        "ghdl_ipbus.log",
    )


def analyse_vhdl(hdl_files: list[Path], work_dir: Path) -> Path:
    ghdl_work = work_dir / "ghdl"
    ghdl_work.mkdir()
    if any(path.name.endswith("_ipb_endpoint.vhd") for path in hdl_files):
        analyse_ipbus_library(ghdl_work, work_dir)
    run_tool(
        [
            "ghdl",
            "-a",
            *GHDL_FLAGS,
            f"--workdir={ghdl_work}",
            f"-P{ghdl_work}",
            *map(str, hdl_files),
        ],
        work_dir,
        "ghdl.log",
    )
    return ghdl_work


def synthesize(run: Run, work_dir: Path) -> dict[str, int]:
    hdl_files, top = generate_hdl(run, work_dir)
    ghdl_work = analyse_vhdl(hdl_files, work_dir)
    read = ghdl_read_command(top, run, ghdl_work)
    run_tool(
        [
            "yosys",
            "-m",
            "ghdl",
            "-q",
            "-p",
            f"{read}; synth_xilinx -family xc7 -flatten -top {top}; tee -q -o xc7_stat.json stat -json",
        ],
        work_dir,
        "yosys_xc7.log",
    )
    run_tool(
        [
            "yosys",
            "-m",
            "ghdl",
            "-q",
            "-p",
            f"{read}; synth_ecp5 -top {top} -json ecp5.json; tee -q -o ecp5_stat.json stat -json",
        ],
        work_dir,
        "yosys_ecp5.log",
    )
    xc7_cells = cell_counts(work_dir / "xc7_stat.json")
    ecp5_cells = cell_counts(work_dir / "ecp5_stat.json")
    return {
        "xc7_lut": sum_cells(xc7_cells, r"LUT\d"),
        "xc7_ff": sum_cells(xc7_cells, r"FD\w*"),
        "ecp5_lut4": sum_cells(ecp5_cells, r"LUT4"),
        "ecp5_ff": sum_cells(ecp5_cells, r"TRELLIS_FF"),
    }


def cell_counts(stat_json: Path) -> dict[str, int]:
    counts = json.loads(stat_json.read_text())["design"]["num_cells_by_type"]
    return {name: int(count) for name, count in counts.items()}


def sum_cells(cells: dict[str, int], name_pattern: str) -> int:
    total = sum(
        count for name, count in cells.items() if re.fullmatch(name_pattern, name)
    )
    if total == 0:
        raise RuntimeError(f"no {name_pattern} cells in {sorted(cells)}")
    return total


def place_and_route(work_dir: Path, device: dict, seed: int) -> float:
    report = work_dir / f"pnr_seed{seed}.json"
    run_tool(
        [
            "nextpnr-ecp5",
            "--85k",
            "--package",
            device["package"],
            "--speed",
            str(device["speed_grade"]),
            "--out-of-context",
            "--json",
            "ecp5.json",
            "--freq",
            "400",
            "--timing-allow-fail",
            "--seed",
            str(seed),
            "--report",
            str(report),
        ],
        work_dir,
        f"nextpnr_seed{seed}.log",
    )
    clocks = json.loads(report.read_text())["fmax"].values()
    return float(min(clock["achieved"] for clock in clocks))


def measure_run(
    run: Run, device: dict, seeds: list[int], work_root: Path, pool: ThreadPoolExecutor
) -> dict:
    work_dir = work_root / run.name
    work_dir.mkdir()
    resources = synthesize(run, work_dir)
    fmax_per_seed = list(
        pool.map(lambda seed: place_and_route(work_dir, device, seed), seeds)
    )
    return {
        **resources,
        "fmax_mhz_median": round(statistics.median(fmax_per_seed), 1),
        "fmax_mhz_per_seed": [round(fmax, 1) for fmax in fmax_per_seed],
        "latency_cycles": run.latency_cycles,
        "description": run.description,
    }


def measure_all(runs: list[Run], runs_config: dict, work_root: Path) -> dict:
    device, seeds = runs_config["device"], runs_config["seeds"]
    worker_count = os.cpu_count() or 2
    with (
        ThreadPoolExecutor(worker_count) as seed_pool,
        ThreadPoolExecutor(worker_count) as run_pool,
    ):
        measured = run_pool.map(
            lambda run: measure_run(run, device, seeds, work_root, seed_pool), runs
        )
        results = dict(zip((run.name for run in runs), measured))
    return {
        "setup": {"device": device, "seeds": seeds, "tools": tool_versions()},
        "runs": results,
    }


@dataclass
class Comparison:
    regressions: list[str]
    improvements: list[str]
    unbaselined: list[str]


def relative_change(new: float, old: float) -> float:
    return (new - old) / old if old else 0.0


def compare_run(name: str, new: dict, old: dict, comparison: Comparison) -> None:
    for metric in RESOURCE_METRICS:
        change = relative_change(new[metric], old[metric])
        line = f"{name}: {metric} {old[metric]} -> {new[metric]} ({change:+.1%})"
        if change > MAX_RESOURCE_RISE:
            comparison.regressions.append(line)
        elif new[metric] < old[metric]:
            comparison.improvements.append(line)
    old_fmax, new_fmax = old["fmax_mhz_median"], new["fmax_mhz_median"]
    change = relative_change(new_fmax, old_fmax)
    line = f"{name}: median Fmax {old_fmax} -> {new_fmax} MHz ({change:+.1%})"
    if change < -MAX_FMAX_DROP:
        comparison.regressions.append(line)
    elif change > MAX_FMAX_DROP:
        comparison.improvements.append(line)


def compare_with_baseline(results: dict, baseline: dict) -> Comparison:
    comparison = Comparison([], [], [])
    for name, new in results["runs"].items():
        old = baseline["runs"].get(name)
        if old is None:
            comparison.unbaselined.append(name)
        else:
            compare_run(name, new, old, comparison)
    return comparison


def format_results_table(results: dict, baseline: dict) -> list[str]:
    lines = [
        "| Run | xc7 LUT | xc7 FF | ECP5 LUT4 | ECP5 FF | ECP5 Fmax (median) | Latency |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, new in results["runs"].items():
        old = baseline["runs"].get(name, {})

        def cell(metric: str) -> str:
            if metric not in old or old[metric] == new[metric]:
                return f"{new[metric]}"
            return f"{new[metric]} ({relative_change(new[metric], old[metric]):+.1%})"

        lines.append(
            f"| {name} | {cell('xc7_lut')} | {cell('xc7_ff')} | {cell('ecp5_lut4')} "
            f"| {cell('ecp5_ff')} | {cell('fmax_mhz_median')} MHz | {new['latency_cycles']} |"
        )
    return lines


def format_setup(setup: dict) -> list[str]:
    device = setup["device"]
    return [
        f"{device['part']} speed grade {device['speed_grade']} ({device['package']}), "
        f"out of context, median of seeds {setup['seeds']}. "
        "Latency is the documented number of clock cycles from request to response.",
        "",
        "Tools: " + ", ".join(setup["tools"].values()),
    ]


def format_summary(results: dict, baseline: dict, comparison: Comparison) -> str:
    lines = ["## RTL benchmark", ""]
    if comparison.regressions:
        lines += ["**Regression against bench/baseline.json:**", ""]
        lines += [f"- {line}" for line in comparison.regressions] + [""]
    lines += format_results_table(results, baseline) + [""]
    if comparison.improvements:
        lines += ["Better than the baseline (update it with `--write-baseline`):", ""]
        lines += [f"- {line}" for line in comparison.improvements] + [""]
    if comparison.unbaselined:
        lines += [f"Not in the baseline yet: {', '.join(comparison.unbaselined)}", ""]
    lines += format_setup(results["setup"])
    return "\n".join(lines) + "\n"


def write_json(path: Path, content: dict) -> None:
    path.write_text(json.dumps(content, indent=2) + "\n")


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--write-baseline",
        action="store_true",
        help="overwrite baseline.json with this run's results",
    )
    parser.add_argument("--results", type=Path, help="write the results JSON here")
    parser.add_argument("--summary", type=Path, help="append the Markdown summary here")
    parser.add_argument(
        "--work-dir", type=Path, help="keep generated files and logs here"
    )
    return parser.parse_args()


def main() -> int:
    arguments = parse_arguments()
    runs_config = json.loads(RUNS_FILE.read_text())
    runs = load_runs(runs_config)
    work_root = arguments.work_dir or Path(tempfile.mkdtemp(prefix="bust-bench-"))
    if arguments.work_dir:
        shutil.rmtree(work_root, ignore_errors=True)
        work_root.mkdir(parents=True)

    results = measure_all(runs, runs_config, work_root)
    baseline = (
        json.loads(BASELINE_FILE.read_text())
        if BASELINE_FILE.exists()
        else {"runs": {}}
    )
    comparison = compare_with_baseline(results, baseline)
    summary = format_summary(results, baseline, comparison)

    print(summary)
    if arguments.summary:
        with arguments.summary.open("a") as summary_file:
            summary_file.write(summary)
    if arguments.results:
        write_json(arguments.results, results)
    if arguments.write_baseline:
        write_json(BASELINE_FILE, results)
        return 0
    return 1 if comparison.regressions else 0


if __name__ == "__main__":
    sys.exit(main())
