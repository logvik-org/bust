"""Time how long bust takes to generate the VHDL of a register map, and fail
when it is much slower than the committed baseline.

Usage:
    python bench/generation_time.py            # check against the baseline
    python bench/generation_time.py --update   # write a new baseline

One sample is a whole generation through the Python API: parse and check the
JSON text, build the module and render the VHDL files (register file stack,
starter top level and testbench) in memory. The headers and documentation are
left out, so the number compares with tools that only write VHDL.

Shared CI runners are noisy, so a check fails only when the median is over the
limit in every one of three attempts.
"""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

from bust.core.bus import Bus
from bust.core.module import Module
from bust.settings import Settings
from bust.stamp import register_map_hash
from bust.generation import module_outputs
from bust.utils.json_utils import parse_json_text
from bust.validation.schema_check import check_register_map

REPO_ROOT = Path(__file__).resolve().parent.parent
REGISTER_MAP = REPO_ROOT / "example" / "example_axi.json"
BASELINE = Path(__file__).resolve().parent / "generation_time_baseline.json"
SAMPLES = 20
ATTEMPTS = 3
SLOWDOWN_LIMIT = 2.0


def generate_vhdl(register_map_text: str) -> None:
    data = parse_json_text(register_map_text, str(REGISTER_MAP))
    report = check_register_map(data, register_map_text)
    if report.errors:
        sys.exit(f"{REGISTER_MAP} does not pass the schema check")
    module = Module(data["module"], Bus(data["bus"]), Settings(None))
    module_outputs(
        module, headers=False, documentation=False, map_hash=register_map_hash(data)
    )


def median_generation_ms(register_map_text: str) -> float:
    samples = []
    for _ in range(SAMPLES):
        start = time.perf_counter()
        generate_vhdl(register_map_text)
        samples.append(time.perf_counter() - start)
    return statistics.median(samples) * 1e3


def check_against_baseline(register_map_text: str) -> bool:
    baseline_ms = json.loads(BASELINE.read_text())["median_ms"]
    limit_ms = baseline_ms * SLOWDOWN_LIMIT
    for attempt in range(1, ATTEMPTS + 1):
        median_ms = median_generation_ms(register_map_text)
        print(
            f"attempt {attempt}: median {median_ms:.2f} ms over {SAMPLES} runs, "
            f"baseline {baseline_ms:.2f} ms, limit {limit_ms:.2f} ms"
        )
        if median_ms <= limit_ms:
            return True
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--update", action="store_true", help="write a new baseline and exit"
    )
    args = parser.parse_args()

    register_map_text = REGISTER_MAP.read_text(encoding="utf-8")
    start = time.perf_counter()
    generate_vhdl(register_map_text)
    print(
        f"first generation in this process: {(time.perf_counter() - start) * 1e3:.2f} ms"
    )

    if args.update:
        median_ms = median_generation_ms(register_map_text)
        BASELINE.write_text(json.dumps({"median_ms": round(median_ms, 2)}) + "\n")
        print(f"wrote {BASELINE.name}: median {median_ms:.2f} ms")
        return
    if not check_against_baseline(register_map_text):
        sys.exit(
            f"Generation is more than {SLOWDOWN_LIMIT:g}x slower than the baseline "
            f"in all {ATTEMPTS} attempts."
        )


if __name__ == "__main__":
    main()
