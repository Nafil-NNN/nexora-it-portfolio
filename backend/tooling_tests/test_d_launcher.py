"""The Node launcher and the Playwright configuration: fail closed, clean up, remove nothing else."""

import os
import shutil
import socket
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest

from test_support import audit_temp
from tooling import e2e

TESTS = e2e.TESTS
NODE = shutil.which("node")
CLI = TESTS / "node_modules" / "@playwright" / "test" / "cli.js"
PREFIX = e2e.LAUNCHER_PREFIX


def node(*arguments, env=None):
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("E2E_", "RATE_LIMIT_"))}
    return subprocess.run(
        [NODE, *map(str, arguments)], cwd=TESTS, env=clean | (env or {}),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
    )


def listing(env):
    return node(CLI, "test", "--list", env=env)


@pytest.fixture
def run_folder():
    root = Path(tempfile.mkdtemp(prefix=PREFIX[:-1] + "-", dir=tempfile.gettempdir()))
    # Node's own suffix is six letters or digits.
    renamed = root.with_name(PREFIX + uuid.uuid4().hex[:6])
    root.rename(renamed)
    yield renamed
    if renamed.exists():
        shutil.rmtree(renamed)


def test_a_valid_run_folder_is_accepted(run_folder):
    done = listing({"E2E_AUDIT_DIR": str(run_folder / "audit")})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "smoke.spec.ts" in done.stdout and "seeded.spec.ts" not in done.stdout


def refused_values(run_folder: Path) -> dict[str, str | None]:
    return {
        "unset": None,
        "relative": "audit",
        "application log": str(e2e.BACKEND / "logs" / "audit"),
        "another name": str(run_folder / "logs"),
        "missing folder": str(run_folder.with_name(PREFIX + "zzzzzz") / "audit"),
        "outside temp": str(e2e.BACKEND / (PREFIX + "abc123") / "audit"),
        "nested": str(run_folder / "deeper" / (PREFIX + "abc123") / "audit"),
    }


@pytest.mark.parametrize("case", list(refused_values(Path("x/y"))))
def test_the_configuration_refuses_anything_else(run_folder, case):
    value = refused_values(run_folder)[case]
    done = listing({} if value is None else {"E2E_AUDIT_DIR": value})
    assert done.returncode != 0
    assert "Refusing to start" in done.stdout + done.stderr


def test_the_configuration_refuses_a_junction_as_run_folder(tmp_path, run_folder):
    link = run_folder.with_name(PREFIX + uuid.uuid4().hex[:6])
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(tmp_path)], check=True,
                   capture_output=True)
    try:
        done = listing({"E2E_AUDIT_DIR": str(link / "audit")})
        assert done.returncode != 0 and "is a link" in done.stdout + done.stderr
    finally:
        link.rmdir()  # removes the junction only


def test_data_tests_need_the_runner(run_folder):
    done = listing({"E2E_AUDIT_DIR": str(run_folder / "audit"), "E2E_DATA": "1"})
    assert done.returncode != 0 and "run_e2e.py" in done.stdout + done.stderr


def test_the_launcher_removes_its_folder_when_nothing_passes():
    before = audit_temp.nexora_folders()
    done = node("run.mjs", "no-such-test-file")
    assert done.returncode != 0
    assert audit_temp.nexora_folders() == before, done.stdout + done.stderr


def test_the_launcher_ignores_a_folder_given_from_outside(tmp_path):
    before = audit_temp.nexora_folders()
    done = node("run.mjs", "smoke", env={"E2E_AUDIT_DIR": str(tmp_path / "audit")})
    assert done.returncode == 0, done.stdout + done.stderr
    assert not (tmp_path / "audit").exists()
    assert audit_temp.nexora_folders() == before


def test_the_launcher_refuses_while_a_port_is_in_use():
    before = audit_temp.nexora_folders()
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 8000))
        holder.listen()
        done = node("run.mjs")
    assert done.returncode == 1 and "in use" in done.stderr
    assert audit_temp.nexora_folders() == before


def test_failing_tests_are_cleaned_up_and_links_are_not_followed(tmp_path):
    """A temporary spec makes a junction inside the run folder, then fails."""
    canary = tmp_path / "keep"
    canary.mkdir()
    (canary / "file").write_text("must survive")
    spec = TESTS / "e2e" / "zz_temporary_failure.spec.ts"
    assert not spec.exists()
    spec.write_text(
        "import { test, expect } from '@playwright/test'\n"
        "import fs from 'node:fs'\n"
        "import path from 'node:path'\n"
        "import process from 'node:process'\n"
        "test('makes a junction and fails', async () => {\n"
        "  const root = path.dirname(process.env.E2E_AUDIT_DIR!)\n"
        "  fs.symlinkSync(process.env.CANARY!, path.join(root, 'link'), 'junction')\n"
        "  expect(1).toBe(2)\n"
        "})\n",
        encoding="utf-8",
    )
    before = audit_temp.nexora_folders()
    try:
        done = node("run.mjs", "zz_temporary_failure", env={"CANARY": str(canary)})
    finally:
        spec.unlink()
    assert done.returncode == 1, done.stdout + done.stderr
    assert "1 failed" in done.stdout
    assert audit_temp.nexora_folders() == before
    assert (canary / "file").read_text() == "must survive"


def test_the_api_writes_its_audit_log_into_the_run_folder():
    """Positive proof of isolation: a started API creates today's file there."""
    spec = TESTS / "e2e" / "zz_temporary_isolation.spec.ts"
    assert not spec.exists()
    spec.write_text(
        "import { test, expect } from '@playwright/test'\n"
        "import fs from 'node:fs'\n"
        "import process from 'node:process'\n"
        "test('the API opened its audit log in the run folder', async () => {\n"
        "  const names = fs.readdirSync(process.env.E2E_AUDIT_DIR!)\n"
        "  expect(names.filter((n) => /^audit-.*[.]jsonl$/.test(n))).toHaveLength(1)\n"
        "})\n",
        encoding="utf-8",
    )
    try:
        done = node("run.mjs", "zz_temporary_isolation")
    finally:
        spec.unlink()
    assert done.returncode == 0, done.stdout + done.stderr


# What is already inside the run folder.


def junction(link: Path, target: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True,
                   capture_output=True)


def accepted(run_folder: Path):
    return listing({"E2E_AUDIT_DIR": str(run_folder / "audit")})


def test_an_existing_audit_folder_holding_audit_files_is_accepted(run_folder):
    (run_folder / "audit").mkdir()
    (run_folder / "audit" / "audit-2026-01-01.jsonl").write_text("")
    (run_folder / "results").mkdir()
    done = accepted(run_folder)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("name", ["audit", "results"])
def test_a_junction_inside_the_run_folder_is_refused(tmp_path, run_folder, name):
    (tmp_path / "file").write_text("must survive")
    junction(run_folder / name, tmp_path)
    try:
        done = accepted(run_folder)
        assert done.returncode != 0 and "is a link or not a folder" in done.stdout + done.stderr
        assert (tmp_path / "file").read_text() == "must survive"
        assert list(tmp_path.iterdir()) == [tmp_path / "file"]
    finally:
        (run_folder / name).rmdir()  # removes the junction only


def test_a_dangling_junction_as_audit_folder_is_refused(tmp_path, run_folder):
    gone = tmp_path / "gone"
    gone.mkdir()
    junction(run_folder / "audit", gone)
    gone.rmdir()
    try:
        done = accepted(run_folder)
        assert done.returncode != 0 and "is a link" in done.stdout + done.stderr
        assert not gone.exists()
    finally:
        (run_folder / "audit").rmdir()


def _file_as_audit(root: Path, outside: Path) -> None:
    (root / "audit").write_text("x")


def _extra_in_root(root: Path, outside: Path) -> None:
    (root / "other").mkdir()


def _extra_in_audit(root: Path, outside: Path) -> None:
    (root / "audit").mkdir()
    (root / "audit" / "notes.txt").write_text("x")


def _folder_in_audit(root: Path, outside: Path) -> None:
    (root / "audit" / "audit-2026-01-01.jsonl").mkdir(parents=True)


def _junction_in_audit(root: Path, outside: Path) -> None:
    (root / "audit").mkdir()
    junction(root / "audit" / "audit-2026-01-01.jsonl", outside)


def _hard_link_in_audit(root: Path, outside: Path) -> None:
    (root / "audit").mkdir()
    (outside / "original").write_text("x")
    os.link(outside / "original", root / "audit" / "audit-2026-01-01.jsonl")


@pytest.mark.parametrize("make", [
    _file_as_audit, _extra_in_root, _extra_in_audit, _folder_in_audit, _junction_in_audit,
    _hard_link_in_audit,
], ids=lambda f: f.__name__.strip("_"))
def test_unexpected_content_is_refused(tmp_path, run_folder, make):
    make(run_folder, tmp_path)
    try:
        done = accepted(run_folder)
        assert done.returncode != 0 and "Refusing to start" in done.stdout + done.stderr
    finally:
        linked = run_folder / "audit" / "audit-2026-01-01.jsonl"
        if make is _junction_in_audit:
            linked.rmdir()


# A folder given by the runner is used only if it is an empty run folder.


def test_the_launcher_uses_and_removes_an_empty_run_folder_it_is_given():
    given = Path(tempfile.mkdtemp(prefix=PREFIX))
    before = audit_temp.nexora_folders()
    done = node("run.mjs", "smoke", env={"E2E_RUN_ROOT": str(given)})
    assert done.returncode == 0, done.stdout + done.stderr
    assert not given.exists()
    assert audit_temp.nexora_folders() == before - {given.name}


@pytest.mark.parametrize("kind", ["not empty", "another name", "outside temp", "junction", "missing"])
def test_the_launcher_refuses_any_other_given_folder(tmp_path, kind):
    given = Path(tempfile.mkdtemp(prefix=PREFIX))
    chosen, keep = given, tmp_path / "keep"
    keep.mkdir()
    (keep / "file").write_text("must survive")
    if kind == "not empty":
        (given / "file").write_text("must survive")
    elif kind == "another name":
        chosen = keep
    elif kind == "outside temp":
        chosen = e2e.BACKEND / (PREFIX + "abc123")
        chosen.mkdir()
    elif kind == "junction":
        chosen = given.with_name(PREFIX + uuid.uuid4().hex[:6])
        junction(chosen, keep)
    elif kind == "missing":
        chosen = given.with_name(PREFIX + "zzzzzz")
    try:
        before = audit_temp.nexora_folders()
        done = node("run.mjs", "smoke", env={"E2E_RUN_ROOT": str(chosen)})
        assert done.returncode == 1 and "not an empty run folder" in done.stderr, done.stdout
        assert audit_temp.nexora_folders() == before
        assert (keep / "file").read_text() == "must survive"
        if kind not in ("missing",):
            assert chosen.exists()
    finally:
        if kind in ("junction", "outside temp"):
            chosen.rmdir()
        shutil.rmtree(given)
