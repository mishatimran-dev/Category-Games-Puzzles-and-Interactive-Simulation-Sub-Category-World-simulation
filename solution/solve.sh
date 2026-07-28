#!/bin/bash
# Reference (oracle) solution: exact lexicographic CP-SAT optimization.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

cp "$SCRIPT_DIR/solver.py" "$SCRIPT_DIR/verifier_core.py" /app/

# The delivered solver honours the published CLI contract
#   solve.sh [DATA_DIR] [OUT_DIR]
# so the verifier can re-run it against instances it has never seen.
cat > /app/solve.sh <<'EOF'
#!/bin/bash
# Usage: solve.sh [DATA_DIR] [OUT_DIR]
#   DATA_DIR defaults to /app/data, OUT_DIR defaults to /app.
set -euo pipefail
DATA_DIR="${1:-/app/data}"
OUT_DIR="${2:-/app}"
cd /app
exec python3 solver.py "$DATA_DIR" "$OUT_DIR"
EOF
chmod +x /app/solve.sh

/app/solve.sh
