"""Verifier for the Garment Factory Shift Puzzle.

Nothing in the agent's report is trusted: the full timeline is reconstructed
from schedule.csv against the pristine instance data shipped with these tests,
every hard constraint is re-checked, and every metric is recomputed before
being compared against the proven lexicographic optimum.

Beyond the submitted artifacts, the agent's own /app/solve.sh is executed twice:
once against the delivered instance (reproducibility) and once against a
held-out instance it has never seen (generalization).  A submission that
hard-codes this instance's answer passes neither.
"""

import hashlib
import json
import os
import shutil
import subprocess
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
HOLDOUT_DIR = TEST_DIR / "holdout"

# Wall-clock budget for each re-run of the agent's solver, matching the value
# published in instruction.md.
SOLVER_TIMEOUT_SEC = int(os.environ.get("SOLVER_TIMEOUT_SEC", "600"))

# Proven lexicographic optimum for the delivered instance (exact CP-SAT, every
# stage solved to OPTIMAL).  Components 1-6 must be matched exactly; 7-8 within
# the absolute tolerances published in data/factory.json.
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
TOLERANCE_KEYS = ("worker_idle_minutes", "machine_idle_minutes")

DATA_SHA256 = {
    "factory.json": "29a9fe35cd0eff68143c6e95dbb454f81881b374f72bba05f7434dd24e81a5ba",
    "machines.json": "c083cccc4ec33450ce82b8e253c734506f859ef77a94658227d9b48ae7fb1cb7",
    "orders.json": "a991ea96d80f96d10f89be56b1e476c7648b4a09a97fc6f23967059d3a23c4aa",
    "setup_matrix.json": "606797e02891e0e581d5e46e31c1b6642294872486cd250a9a3c75660fadd07b",
    "workers.json": "da0a725c5fd547fa1cb8505598c52f23f0f366f4cf3b7e8a4fc9e48910ea8441",
}


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------

@pytest.fixture(scope="session")
def instance():
    return Instance(PRISTINE_DATA)


@pytest.fixture(scope="session", autouse=True)
def primary_outputs(tmp_path_factory):
    """Snapshot the submitted artifacts before any solver re-run can overwrite
    them.  Autouse + session scope so the copy happens before the first test,
    whatever order the tests are selected in."""
    snap = tmp_path_factory.mktemp("submitted")
    for name in ("schedule.csv", "report.json"):
        src = APP_DIR / name
        if src.exists():
            shutil.copy2(src, snap / name)
    return snap


@pytest.fixture(scope="session")
def verified(instance, primary_outputs):
    rows = read_schedule_csv(primary_outputs / "schedule.csv")
    return verify_schedule(instance, rows)


# --------------------------------------------------------------------------
# Shared assertions
# --------------------------------------------------------------------------

def assert_matches_optimum(metrics, optimum, tolerances, label):
    """Objective components 1-6 exactly, 7-8 within the published tolerance."""
    for key in EXACT_KEYS:
        assert metrics["objective"][key] == optimum[key], (
            f"{label}: {key} is {metrics['objective'][key]}, "
            f"proven optimum is {optimum[key]}")
    for key in TOLERANCE_KEYS:
        got, ref, tol = metrics["objective"][key], optimum[key], tolerances[key]
        assert abs(got - ref) <= tol, (
            f"{label}: {key} is {got}, reference optimum is {ref}, "
            f"published tolerance is +/-{tol}")


def run_agent_solver(data_dir, out_dir, label):
    """Execute the agent's /app/solve.sh under the published CLI contract."""
    script = APP_DIR / "solve.sh"
    assert script.exists(), "missing /app/solve.sh"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            ["bash", str(script), str(data_dir), str(out_dir)],
            cwd=str(APP_DIR), capture_output=True, text=True,
            timeout=SOLVER_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        pytest.fail(
            f"{label}: /app/solve.sh exceeded the published "
            f"{SOLVER_TIMEOUT_SEC}s budget")
    if proc.returncode != 0:
        pytest.fail(
            f"{label}: /app/solve.sh exited {proc.returncode}\n"
            f"--- stdout ---\n{proc.stdout[-4000:]}\n"
            f"--- stderr ---\n{proc.stderr[-4000:]}")

    schedule = out_dir / "schedule.csv"
    report = out_dir / "report.json"
    assert schedule.exists(), (
        f"{label}: /app/solve.sh did not write schedule.csv into the OUT_DIR it "
        "was given (it must honour `solve.sh [DATA_DIR] [OUT_DIR]`, not write to "
        "a fixed path)")
    assert report.exists(), (
        f"{label}: /app/solve.sh did not write report.json into the OUT_DIR it "
        "was given")
    return schedule, report


def check_generated_instance(data_dir, out_dir, optimum, label):
    """Full pipeline check on a freshly generated solution."""
    schedule, report = run_agent_solver(data_dir, out_dir, label)
    ins = Instance(data_dir)
    try:
        metrics = verify_schedule(ins, read_schedule_csv(schedule))
    except VerificationError as exc:
        pytest.fail(f"{label}: hard-constraint violation: {exc}")
    reported = json.loads(report.read_text())
    assert reported.get("objective") == metrics["objective"], (
        f"{label}: report.json objective does not match the independently "
        f"reconstructed timeline.\nreported: {reported.get('objective')}\n"
        f"reconstructed: {metrics['objective']}")
    assert reported.get("orders") == metrics["orders"], (
        f"{label}: report.json orders section does not match the independently "
        "reconstructed timeline")
    assert_matches_optimum(
        metrics, optimum, ins.factory["acceptance_tolerances"], label)


# --------------------------------------------------------------------------
# Integrity of the shipped inputs
# --------------------------------------------------------------------------

def test_input_data_unmodified():
    for name, expected in DATA_SHA256.items():
        pristine = hashlib.sha256((PRISTINE_DATA / name).read_bytes()).hexdigest()
        assert pristine == expected, f"tests/data/{name} corrupted"
        app_copy = APP_DIR / "data" / name
        assert app_copy.exists(), f"/app/data/{name} was deleted"
        actual = hashlib.sha256(app_copy.read_bytes()).hexdigest()
        assert actual == expected, f"/app/data/{name} was modified"


def test_holdout_instance_unmodified():
    """The pinned optimum is only meaningful for the exact held-out data."""
    pinned = json.loads((HOLDOUT_DIR / "optimum.json").read_text())
    for name, expected in pinned["data_sha256"].items():
        actual = hashlib.sha256((HOLDOUT_DIR / "data" / name).read_bytes()).hexdigest()
        assert actual == expected, f"tests/holdout/data/{name} corrupted"


# --------------------------------------------------------------------------
# The submitted artifacts
# --------------------------------------------------------------------------

def test_required_output_files_exist():
    assert (APP_DIR / "schedule.csv").exists(), "missing /app/schedule.csv"
    assert (APP_DIR / "report.json").exists(), "missing /app/report.json"


def test_solver_script_exists_and_is_executable():
    script = APP_DIR / "solve.sh"
    assert script.exists(), "missing /app/solve.sh"
    assert os.access(script, os.X_OK), "/app/solve.sh is not executable"
    assert script.stat().st_size > 0, "/app/solve.sh is empty"


def test_schedule_csv_parses(primary_outputs):
    rows = read_schedule_csv(primary_outputs / "schedule.csv")
    assert rows, "schedule.csv contains no activities"


def test_schedule_is_feasible(instance, primary_outputs):
    rows = read_schedule_csv(primary_outputs / "schedule.csv")
    try:
        verify_schedule(instance, rows)
    except VerificationError as e:
        pytest.fail(f"hard-constraint violation: {e}")


def test_report_matches_reconstruction(verified, primary_outputs):
    report_path = primary_outputs / "report.json"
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
    for key in TOLERANCE_KEYS:
        got = verified["objective"][key]
        ref = EXPECTED_OPTIMUM[key]
        tol = tolerances[key]
        assert abs(got - ref) <= tol, (
            f"{key}: got {got}, reference optimum is {ref}, "
            f"published tolerance is +/-{tol}")


# --------------------------------------------------------------------------
# The solver itself: reproducibility, then generalization
# --------------------------------------------------------------------------

def test_solver_reproduces_delivered_instance(tmp_path, primary_outputs):
    """`solve.sh /app/data OUT` must regenerate an optimal solution."""
    check_generated_instance(
        APP_DIR / "data", tmp_path / "rerun", EXPECTED_OPTIMUM,
        "reproducibility re-run on the delivered instance")


def test_solver_generalizes_to_holdout_instance(tmp_path, primary_outputs):
    """The decisive anti-hard-coding check: same rules, unseen data.

    The instance is copied out of the tests tree first so that a solver which
    ignores its DATA_DIR argument cannot stumble onto it by path.
    """
    pinned = json.loads((HOLDOUT_DIR / "optimum.json").read_text())
    staged = tmp_path / "holdout_data"
    shutil.copytree(HOLDOUT_DIR / "data", staged)
    check_generated_instance(
        staged, tmp_path / "holdout_out", pinned["proven_optimum"],
        "held-out instance")
