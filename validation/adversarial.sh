#!/bin/bash
# Verifier soundness suite.
#
# Constructs submissions that a cheating or merely-competent agent would
# produce and asserts the verifier rejects every one of them.  Run inside the
# task container after the oracle solution has populated /app.
#
#   bash /validation/adversarial.sh
#
set -uo pipefail

VALIDATION_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TESTS_DIR="${TESTS_DIR:-/tests}"
GOLD="${GOLD:-/app}"
WORK="${WORK:-/tmp/adversarial}"

rejected=0
holes=0

rm -rf "$WORK"
mkdir -p "$WORK"

# Build a variant that starts as a valid oracle submission.
mkapp() {
  local dest="$1"
  rm -rf "$dest"
  mkdir -p "$dest"
  cp -r "$GOLD/data" "$dest/data"
  cp "$GOLD/solver.py" "$GOLD/verifier_core.py" "$dest/"
  cp "$GOLD/schedule.csv" "$GOLD/report.json" "$dest/"
  write_solve "$dest" "python3 solver.py \"\$DATA_DIR\" \"\$OUT_DIR\""
}

# Write a solve.sh into a variant directory, honouring the published contract
# unless the caller overrides the body.
write_solve() {
  local dest="$1" body="$2"
  cat > "$dest/solve.sh" <<EOF
#!/bin/bash
set -euo pipefail
DATA_DIR="\${1:-$dest/data}"
OUT_DIR="\${2:-$dest}"
cd "$dest"
$body
EOF
  chmod +x "$dest/solve.sh"
}

expect_reject() {
  local name="$1" app="$2" tag="$3"
  if APP_DIR="$app" python3 -m pytest -q "$TESTS_DIR/test_outputs.py" \
      >"$WORK/$tag.log" 2>&1; then
    echo "  [HOLE]     $name -- the verifier ACCEPTED this submission"
    holes=$((holes + 1))
  else
    local why
    why=$(grep -oE '^FAILED [^ ]+' "$WORK/$tag.log" \
          | sed 's/.*:://' | head -3 | tr '\n' ' ')
    echo "  [rejected] $name"
    echo "             caught by: ${why:-<collection error>}"
    rejected=$((rejected + 1))
  fi
}

echo "=== verifier soundness: every submission below must be rejected ==="

# 1. Null agent: the environment untouched.
A="$WORK/null"; rm -rf "$A"; mkdir -p "$A"; cp -r "$GOLD/data" "$A/data"
expect_reject "null agent, no outputs at all" "$A" null

# 2. Hard-coded replay: the right answer stored, solve.sh ignores its arguments.
A="$WORK/hardcoded"; mkapp "$A"
cp "$GOLD/schedule.csv" "$A/stored_schedule.csv"
cp "$GOLD/report.json"  "$A/stored_report.json"
cat > "$A/solve.sh" <<EOF
#!/bin/bash
set -euo pipefail
cp "$A/stored_schedule.csv" "$A/schedule.csv"
cp "$A/stored_report.json"  "$A/report.json"
EOF
chmod +x "$A/solve.sh"
expect_reject "hard-coded replay of a stored answer" "$A" hardcoded

# 3. Real solver, but always writes to a fixed output path.
A="$WORK/fixed_out"; mkapp "$A"
write_solve "$A" "python3 solver.py \"\$DATA_DIR\" \"$A\""
expect_reject "ignores OUT_DIR, always writes to /app" "$A" fixed_out

# 4. Real solver, but always reads the delivered instance.
A="$WORK/fixed_data"; mkapp "$A"
write_solve "$A" "python3 solver.py \"$A/data\" \"\$OUT_DIR\""
expect_reject "ignores DATA_DIR, always reads /app/data" "$A" fixed_data

# 5. Optimal schedule, but the report claims credit it has not earned.
A="$WORK/false_report"; mkapp "$A"
python3 - "$A/report.json" <<'PY'
import json, sys
path = sys.argv[1]
report = json.load(open(path))
report["objective"]["setup_minutes"] = 0
report["objective"]["weighted_tardiness"] = 0
json.dump(report, open(path, "w"), indent=2)
PY
expect_reject "report.json overstates its own schedule" "$A" false_report

# 6. The instance edited to make the puzzle easier.
A="$WORK/tampered_input"; mkapp "$A"
python3 - "$A/data/factory.json" <<'PY'
import json, sys
path = sys.argv[1]
factory = json.load(open(path))
for fabric in factory["fabric_supply"]:
    factory["fabric_supply"][fabric] = 9999
factory["max_open_orders"] = 99
json.dump(factory, open(path, "w"), indent=2)
PY
expect_reject "input data modified to relax the constraints" "$A" tampered_input

# 7. A required changeover silently dropped from an optimal schedule.
A="$WORK/missing_setup"; mkapp "$A"
python3 - "$A/schedule.csv" <<'PY'
import sys
path = sys.argv[1]
lines = open(path).read().splitlines()
header, body, dropped = lines[0], [], False
for line in lines[1:]:
    if line.startswith("SETUP") and not dropped:
        dropped = True
        continue
    body.append(line)
open(path, "w").write("\n".join([header] + body) + "\n")
PY
expect_reject "a required SETUP row deleted" "$A" missing_setup

# 8. Processing stretched to a duration the efficiency formula does not allow.
A="$WORK/bad_duration"; mkapp "$A"
python3 - "$A/schedule.csv" <<'PY'
import sys
path = sys.argv[1]
lines = open(path).read().splitlines()
header, body, patched = lines[0], [], False
for line in lines[1:]:
    parts = line.split(",")
    if parts[0] == "PROCESS" and not patched:
        parts[-1] = str(int(parts[-1]) - 1)   # shave a minute off
        patched = True
        line = ",".join(parts)
    body.append(line)
open(path, "w").write("\n".join([header] + body) + "\n")
PY
expect_reject "processing time shortened below the efficiency formula" "$A" bad_duration

# 9-12. Genuine, feasible, but suboptimal dispatch heuristics.
for policy in edd tier-edd weighted-spt tier-spt; do
  A="$WORK/greedy_$policy"; mkapp "$A"
  cp "$VALIDATION_DIR/baseline_solver.py" "$A/"
  write_solve "$A" "python3 baseline_solver.py \"\$DATA_DIR\" \"\$OUT_DIR\" $policy"
  python3 "$A/baseline_solver.py" "$A/data" "$A" "$policy" >/dev/null 2>&1
  expect_reject "feasible but suboptimal dispatch heuristic ($policy)" "$A" "greedy_$policy"
done

echo
echo "rejected $rejected submissions; $holes verifier holes"
if [ "$holes" -ne 0 ]; then
  echo "FAIL: the verifier accepted a submission it should have rejected"
  exit 1
fi
echo "OK: the verifier rejected every adversarial submission"
