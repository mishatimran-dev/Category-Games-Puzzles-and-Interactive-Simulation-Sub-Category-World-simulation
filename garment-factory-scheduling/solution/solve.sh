#!/bin/bash
# Reference (oracle) solution: install the exact CP-SAT lexicographic solver
# as /app/run.sh and execute it. The solver proves optimality at every
# objective level and writes /app/schedule.csv and /app/report.json.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

cp "$SCRIPT_DIR/solver.py" /app/solver.py

cat > /app/run.sh <<'EOF'
#!/bin/bash
set -euo pipefail
cd /app
python3 solver.py --data /app/data --out /app
EOF
chmod +x /app/run.sh

bash /app/run.sh
