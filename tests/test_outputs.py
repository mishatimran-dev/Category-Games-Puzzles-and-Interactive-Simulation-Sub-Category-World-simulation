"""Verifier for the Garment Factory Shift Puzzle.

Nothing in the agent's report is trusted: the full timeline is reconstructed
from schedule.csv against the pristine instance data shipped with these tests,
every hard constraint is re-checked, and every metric is recomputed before
being compared against the proven lexicographic optimum.
"""

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_DIR))

from verifier_core import (  # noqa: E402
    Instance, VerificationError, read_schedule_csv, verify_schedule,
    REPORT_OBJECTIVE_KEYS,
)

APP_DIR = Path(os.environ.get("APP_DIR", "/app"))
PRISTINE_DATA = TEST_DIR / "data"

# Proven lexicographic optimum for this instance (exact CP-SAT, every stage
# solved to OPTIMAL).  Components 1-6 must be matched exactly; 7-8 within the
# absolute tolerances published in data/factory.json.
EXPECTED_OPTIMUM = {
    "tier1_completed": 2,
    "tier2_completed": 2,
    "tier3_completed": 1,
    "weighted_tardiness": 608,
    "unfinished_base_minutes": 97,
    "setup_minutes": 202,
    "worker_idle_minutes": 1149,
    "machine_idle_minutes": 1457,
}
EXACT_KEYS = REPORT_OBJECTIVE_KEYS[:6]
TOLERANCE_KEYS = {
    "worker_idle_minutes": "worker_idle_minutes",
    "machine_idle_minutes": "machine_idle_minutes",
}

DATA_SHA256 = {
    "factory.json": "29a9fe35cd0eff68143c6e95dbb454f81881b374f72bba05f7434dd24e81a5ba",
    "machines.json": "c083cccc4ec33450ce82b8e253c734506f859ef77a94658227d9b48ae7fb1cb7",
    "orders.json": "a991ea96d80f96d10f89be56b1e476c7648b4a09a97fc6f23967059d3a23c4aa",
    "setup_matrix.json": "606797e02891e0e581d5e46e31c1b6642294872486cd250a9a3c75660fadd07b",
    "workers.json": "da0a725c5fd547fa1cb8505598c52f23f0f366f4cf3b7e8a4fc9e48910ea8441",
}


@pytest.fixture(scope="module")
def instance():
    return Instance(PRISTINE_DATA)


@pytest.fixture(scope="module")
def verified(instance):
    rows = read_schedule_csv(APP_DIR / "schedule.csv")
    return verify_schedule(instance, rows)


def test_input_data_unmodified():
    for name, expected in DATA_SHA256.items():
        pristine = hashlib.sha256((PRISTINE_DATA / name).read_bytes()).hexdigest()
        assert pristine == expected, f"tests/data/{name} corrupted"
        app_copy = APP_DIR / "data" / name
        assert app_copy.exists(), f"/app/data/{name} was deleted"
        actual = hashlib.sha256(app_copy.read_bytes()).hexdigest()
        assert actual == expected, f"/app/data/{name} was modified"


def test_required_output_files_exist():
    assert (APP_DIR / "schedule.csv").exists(), "missing /app/schedule.csv"
    assert (APP_DIR / "report.json").exists(), "missing /app/report.json"


def test_solver_script_exists_and_is_executable():
    script = APP_DIR / "solve.sh"
    assert script.exists(), "missing /app/solve.sh"
    assert os.access(script, os.X_OK), "/app/solve.sh is not executable"
    assert script.stat().st_size > 0, "/app/solve.sh is empty"


def test_schedule_csv_parses():
    rows = read_schedule_csv(APP_DIR / "schedule.csv")
    assert rows, "schedule.csv contains no activities"


def test_schedule_is_feasible(instance):
    rows = read_schedule_csv(APP_DIR / "schedule.csv")
    try:
        verify_schedule(instance, rows)
    except VerificationError as e:
        pytest.fail(f"hard-constraint violation: {e}")


def test_report_matches_reconstruction(verified):
    report_path = APP_DIR / "report.json"
    assert report_path.exists(), "missing /app/report.json"
    report = json.loads(report_path.read_text())
    assert set(report) >= {"orders", "objective"}, "report.json missing sections"
    assert report["orders"] == verified["orders"], (
        "report.json orders section does not match the independently "
        f"reconstructed timeline.\nreported: {report['orders']}\n"
        f"reconstructed: {verified['orders']}")
    assert report["objective"] == verified["objective"], (
        "report.json objective section does not match the independently "
        f"reconstructed timeline.\nreported: {report['objective']}\n"
        f"reconstructed: {verified['objective']}")


def test_tier_completion_counts_optimal(verified):
    for key in ("tier1_completed", "tier2_completed", "tier3_completed"):
        assert verified["objective"][key] == EXPECTED_OPTIMUM[key], (
            f"{key}: got {verified['objective'][key]}, "
            f"proven optimum is {EXPECTED_OPTIMUM[key]}")


def test_weighted_tardiness_optimal(verified):
    got = verified["objective"]["weighted_tardiness"]
    assert got == EXPECTED_OPTIMUM["weighted_tardiness"], (
        f"weighted_tardiness: got {got}, proven optimum is "
        f"{EXPECTED_OPTIMUM['weighted_tardiness']} (given optimal tier counts)")


def test_unfinished_minutes_optimal(verified):
    got = verified["objective"]["unfinished_base_minutes"]
    assert got == EXPECTED_OPTIMUM["unfinished_base_minutes"], (
        f"unfinished_base_minutes: got {got}, proven optimum is "
        f"{EXPECTED_OPTIMUM['unfinished_base_minutes']}")


def test_setup_minutes_optimal(verified):
    got = verified["objective"]["setup_minutes"]
    assert got == EXPECTED_OPTIMUM["setup_minutes"], (
        f"setup_minutes: got {got}, proven optimum is "
        f"{EXPECTED_OPTIMUM['setup_minutes']}")


def test_idle_minutes_within_tolerance(instance, verified):
    tolerances = instance.factory["acceptance_tolerances"]
    for key in ("worker_idle_minutes", "machine_idle_minutes"):
        got = verified["objective"][key]
        ref = EXPECTED_OPTIMUM[key]
        tol = tolerances[key]
        assert abs(got - ref) <= tol, (
            f"{key}: got {got}, reference optimum is {ref}, "
            f"published tolerance is +/-{tol}")
