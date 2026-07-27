#!/bin/bash
# Reference (oracle) solution: exact lexicographic CP-SAT optimization.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

cp "$SCRIPT_DIR/solver.py" "$SCRIPT_DIR/verifier_core.py" /app/

cat > /app/solve.sh <<'EOF'
#!/bin/bash
set -euo pipefail
cd /app
python3 solver.py data .
EOF
chmod +x /app/solve.sh

/app/solve.sh
