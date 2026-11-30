"""The tests' own temporary audit folders are removed, also when tests fail."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from db_tests import auth_support, target
from test_support import audit_temp
from test_support.audit_temp import RUN_PREFIX, AuditTemp, nexora_folders

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
def folders(tmp_path):
    made = AuditTemp(base=tmp_path)
    yield made
    made.remove()


def write_log(directory: Path) -> Path:
    directory.mkdir()
    path = directory / "audit-2026-01-01.jsonl"
    path.write_text("{}\n", encoding="ascii")
    return path


def link_folder(target_dir: Path, link: Path) -> None:
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target_dir), str(link))
    else:
        os.symlink(target_dir, link, target_is_directory=True)


def test_everything_goes_under_one_run_folder_and_is_removed(folders, tmp_path):
    written = [write_log(folders.new_dir()) for _ in range(3)]
    root = folders.root

    assert root.parent == tmp_path and root.name.startswith(RUN_PREFIX)
    assert all(root in path.parents for path in written)
    assert nexora_folders(tmp_path) == {root.name}

    folders.remove()
    folders.remove()  # twice is harmless

    assert not root.exists() and nexora_folders(tmp_path) == set()


def test_nothing_is_created_until_a_folder_is_asked_for(folders, tmp_path):
    folders.remove()

    assert folders.root is None and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("case", ["outside-the-temporary-folder", "another-name", "a-link"])
def test_it_refuses_to_remove_anything_else(tmp_path, case):
    base = tmp_path / "base"
    base.mkdir()
    precious = tmp_path / "precious" if case != "another-name" else base / "precious"
    precious.mkdir()
    (precious / "keep.txt").write_text("keep", encoding="ascii")
    made = AuditTemp(base=base)
    if case == "a-link":
        made.root = base / f"{RUN_PREFIX}link"
        link_folder(precious, made.root)
    else:
        made.root = precious

    with pytest.raises(PermissionError):
        made.remove()

    assert (precious / "keep.txt").read_text(encoding="ascii") == "keep"


def test_a_link_inside_the_run_folder_is_not_followed(folders, tmp_path):
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "keep.txt").write_text("keep", encoding="ascii")
    folders.new_dir()
    link_folder(precious, folders.root / "pointing-outside")

    folders.remove()

    assert (precious / "keep.txt").read_text(encoding="ascii") == "keep"


def test_this_unit_run_writes_its_audit_log_inside_the_run_folder():
    # The unit conftest sets AUDIT_LOG_DIR at import; clean_environment does not touch it.
    assert audit_temp.shared.root in Path(os.environ["AUDIT_LOG_DIR"]).parents


def test_database_test_settings_use_the_run_folder_and_create_nothing_when_given_one(tmp_path):
    fake = target.Target(owner_password=target.Secret("x"), app_password=target.Secret("x"))
    auth_support.settings(fake)  # make sure the run folder exists
    before = set(audit_temp.shared.root.iterdir())

    given = auth_support.settings(fake, audit_log_dir=tmp_path / "audit")
    assert given.audit_log_dir == tmp_path / "audit"
    assert set(audit_temp.shared.root.iterdir()) == before

    made = auth_support.settings(fake)
    assert audit_temp.shared.root in made.audit_log_dir.parents
    assert len(set(audit_temp.shared.root.iterdir()) - before) == 1


# A real unit run, with its temporary directory redirected, made to fail in different ways.

SABOTAGE = '''
import os
from pathlib import Path

import pytest

from test_support import audit_temp

MODE = os.environ["SABOTAGE"]


def note():
    Path(os.environ["MARKER"]).write_text(str(audit_temp.shared.root), encoding="utf-8")


def pytest_collection_modifyitems(items):
    note()
    if MODE == "collection-error":
        raise RuntimeError("planted")


def pytest_runtest_setup(item):
    if MODE == "setup-error":
        raise RuntimeError("planted")


def pytest_runtest_call(item):
    if MODE == "failing-test":
        raise AssertionError("planted")
    if MODE == "interrupted":
        raise KeyboardInterrupt
    if MODE == "pytest-exit":
        pytest.exit("planted", returncode=3)
'''


@pytest.mark.parametrize(
    "mode", ["passing", "failing-test", "setup-error", "interrupted", "pytest-exit", "collection-error"])
def test_a_unit_run_leaves_no_folder_behind_however_it_ends(tmp_path, mode):
    temporary, plugins = tmp_path / "temp", tmp_path / "plugins"
    temporary.mkdir()
    plugins.mkdir()
    (plugins / "sabotage.py").write_text(SABOTAGE, encoding="utf-8")
    marker = tmp_path / "marker.txt"
    environment = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")}
    environment |= {
        "TEMP": str(temporary), "TMP": str(temporary), "TMPDIR": str(temporary),
        "PYTHONPATH": str(plugins), "SABOTAGE": mode, "MARKER": str(marker),
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "sabotage",
         "tests/test_dashboard_requests.py"],
        cwd=BACKEND, env=environment, capture_output=True, text=True, timeout=120,
    )

    assert (done.returncode == 0) == (mode == "passing"), done.stdout[-2000:] + done.stderr[-2000:]
    created = Path(marker.read_text(encoding="utf-8"))
    assert created.parent == temporary and created.name.startswith(RUN_PREFIX), created
    assert not created.exists()
    assert nexora_folders(temporary) == set()


def test_an_uncaught_error_outside_pytest_still_removes_the_folder(tmp_path):
    code = ("import sys; from pathlib import Path; from test_support.audit_temp import AuditTemp; "
            "made = AuditTemp(base=Path(sys.argv[1])); made.new_dir(); raise RuntimeError('planted')")

    done = subprocess.run([sys.executable, "-B", "-c", code, str(tmp_path)], cwd=BACKEND,
                          capture_output=True, text=True, timeout=60)

    assert done.returncode == 1 and "planted" in done.stderr
    assert nexora_folders(tmp_path) == set()
