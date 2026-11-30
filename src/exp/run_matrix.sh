#!/usr/bin/env bash
# Dev-scale experiment matrix (inside the container, OVS already running).
# Usage: bash src/exp/run_matrix.sh [results_dir] [seeds...]
export PYTHONPATH=.
out=${1:-results/mininet}
shift || true
seeds=${*:-0 1 2}
failed=0
run() {
  echo "== $*"
  if ! timeout 240 python3 -m src.exp.run_experiment --results-dir "$out" "$@" >/tmp/run.log 2>&1; then
    echo "FAILED: $*"; tail -n 20 /tmp/run.log; mn -c >/dev/null 2>&1; failed=$((failed + 1))
  fi
}
for seed in $seeds; do
  for scenario in hosts routes both; do
    for combo in "2pc delete" "2pc batch" "2pc idle" "subset delete" "subset idle" "naive delete"; do
      set -- $combo
      run --scenario "$scenario" --seed "$seed" --strategy "$1" --cleanup "$2"
    done
  done
done
echo "Done, $failed failed"
exit "$failed"
