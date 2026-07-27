#!/bin/bash
set -e
TEST_DIR="${TEST_DIR:-/tests}"
python3 -m pytest "$TEST_DIR/test_outputs.py" -rA
