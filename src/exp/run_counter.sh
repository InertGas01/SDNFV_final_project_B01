#!/usr/bin/env bash
# Counter-based cleanup: delete a pair's old rules once its old egress rule has counted as
# many packets as its (shadowed) old ingress rule. Same traffic as run_arm_timing.sh, so its
# delete / idle results are the baselines. Inside the container, OVS already running.
# Usage: bash src/exp/run_counter.sh [results_dir] [seeds...]
#
# Variants (settle s / guard g, seconds):
#   trust    0 / 0    delete at the first read with old egress >= old ingress
#   guarded  0 / 0.5  delete one OVS revalidator period (500 ms) after that read: covers the
#                     last old packets, which OVS credits to the new ingress rule
#   settle   1 / 0    control: ignore reads in the first second after the flip
# The drain D = 2 s stays the upper bound (fallback).
export PYTHONPATH=.
out=${1:-results/mininet_counter}
shift || true
seeds=${*:-0 1 2 3 4}
failed=0
run() {
  echo "== $*"
  if ! timeout 300 python3 -m src.exp.run_experiment --scenario routes --strategy 2pc \
      --cleanup counter --probe-pairs 12 --sparse-pairs 48 --sparse-interval 2 "$@" \
      >/tmp/run.log 2>&1; then
    echo "FAILED: $*"; tail -n 20 /tmp/run.log; mn -c >/dev/null 2>&1; failed=$((failed + 1))
  fi
}
for seed in $seeds; do
  for delay in 0 100 300; do
    run --seed "$seed" --link-delay-ms "$delay" --counter-settle 0 --counter-guard 0.5 \
      --results-dir "$out/guarded/delay${delay}"
    run --seed "$seed" --link-delay-ms "$delay" --counter-settle 1 --counter-guard 0 \
      --results-dir "$out/settle/delay${delay}"
    run --seed "$seed" --link-delay-ms "$delay" --counter-settle 0 --counter-guard 0 \
      --results-dir "$out/trust/delay${delay}"
  done
done
echo "Done, $failed failed"
exit "$failed"
