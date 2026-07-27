#!/bin/bash
set -uo pipefail

TEST_DIR="${TEST_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
python3 -m pytest -v "$TEST_DIR/test_outputs.py"
