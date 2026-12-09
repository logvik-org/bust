#!/bin/bash
# Run every SymbiYosys job in formal/. Needs the OSS CAD Suite (sby, GHDL with
# the Yosys plugin, yices) on PATH.
set -euo pipefail
cd "$(dirname "$0")"
for job in *.sby; do
  sby -f "$job"
done
