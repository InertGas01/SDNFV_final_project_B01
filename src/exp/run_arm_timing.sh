#!/usr/bin/env bash
# When to arm the soft timeout: at the ingress flip, after D/2, or after the full drain D.
# Inside the container, OVS already running.
# Usage: bash src/exp/run_arm_timing.sh [results_dir] [seeds...]
#
# Every run probes 12 busy pairs (100 pkt/s) and 48 sparse pairs (one packet every 2 s,
# longer than the 1 s idle timeout), with a one-way delay on every switch-to-switch link.
# With 300 ms the longest path (4 such links) takes about 1.2 s: longer than D/2 = 1 s,
# shorter than D = 2 s. Controls: delete with the same wait as each arming point
# (D = 1, 0.5 and 0 s), and idle_half with D = 1 s (arms at 0.5 s, well inside the lifetime).
export PYTHONPATH=.
out=${1:-results/mininet_arm}
shift || true
seeds=${*:-0 1 2 3 4}
failed=0
run() {
  echo "== $*"
  if ! timeout 300 python3 -m src.exp.run_experiment --scenario routes --strategy 2pc \
      --idle-timeout 1 --probe-pairs 12 --sparse-pairs 48 --sparse-interval 2 "$@" \
      >/tmp/run.log 2>&1; then
    echo "FAILED: $*"; tail -n 20 /tmp/run.log; mn -c >/dev/null 2>&1; failed=$((failed + 1))
  fi
}
for seed in $seeds; do
  for delay in 0 100 300; do
    for cleanup in delete idle idle_half idle_ingress; do
      run --seed "$seed" --cleanup "$cleanup" --link-delay-ms "$delay" \
        --results-dir "$out/delay${delay}"
    done
  done
  run --seed "$seed" --cleanup delete --drain 1 --link-delay-ms 300 \
    --results-dir "$out/delay300_drain1"
  run --seed "$seed" --cleanup idle_half --drain 1 --link-delay-ms 300 \
    --results-dir "$out/delay300_drain1"
  run --seed "$seed" --cleanup delete --drain 0.5 --link-delay-ms 300 \
    --results-dir "$out/delay300_drain0.5"
  for delay in 100 300; do
    run --seed "$seed" --cleanup delete --drain 0 --link-delay-ms "$delay" \
      --results-dir "$out/delay${delay}_drain0"
  done
done
echo "Done, $failed failed"
exit "$failed"
