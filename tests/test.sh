#!/bin/bash
# Harbor verifier entry point.
#
# pytest, the CTRF reporter and ortools are baked into the environment image,
# so verification needs no network access.  The reward is binary: every check
# in test_outputs.py must pass.

mkdir -p /logs/verifier

python3 -m pytest --ctrf /logs/verifier/ctrf.json /tests/test_outputs.py -rA
status=$?

if [ $status -eq 0 ]; then
  echo 1 > /logs/verifier/reward.txt
else
  echo 0 > /logs/verifier/reward.txt
fi

exit $status
