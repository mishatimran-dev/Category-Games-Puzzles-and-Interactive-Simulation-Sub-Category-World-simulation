#!/bin/bash
# Reference (oracle) solution: installs the exact branch-and-bound solver as
# the deliverable run script and executes it once to produce the outputs.
set -euo pipefail

SOLUTION_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

mkdir -p /app/output
cp "$SOLUTION_DIR/solver.py" /app/solver.py

cat > /app/run.sh <<'EOF'
#!/bin/bash
set -e
mkdir -p /app/output
python3 /app/solver.py
EOF
chmod +x /app/run.sh

/app/run.sh
