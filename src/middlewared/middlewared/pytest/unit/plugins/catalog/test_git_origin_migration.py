# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=truenas-middleware
# AI-NOTICE:Repository=https://github.com/pi0n00r/truenas-middleware
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest


class CallError(Exception):
    pass


@pytest.fixture
def git_utils(monkeypatch):
    """Load the selected source file without booting the appliance middleware."""
    service = ModuleType("middlewared.service")
    service.CallError = CallError
    git = ModuleType("middlewared.utils.git")
    for name in ("clone_repository", "checkout_repository", "update_repo", "validate_git_repo"):
        setattr(git, name, lambda *args: None)
    monkeypatch.setitem(sys.modules, "middlewared", ModuleType("middlewared"))
    monkeypatch.setitem(sys.modules, "middlewared.utils", ModuleType("middlewared.utils"))
    monkeypatch.setitem(sys.modules, "middlewared.service", service)
    monkeypatch.setitem(sys.modules, "middlewared.utils.git", git)
    path = Path(__file__).resolve().parents[4] / "plugins/catalog/git_utils.py"
    spec = importlib.util.spec_from_file_location("catalog_git_utils_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare(monkeypatch, git_utils, destination, old_origin, clone_failure=False):
    destination.mkdir()
    (destination / "identity").write_text("old")
    monkeypatch.setattr(git_utils, "validate_git_repo", lambda path: True)
    monkeypatch.setattr(
        git_utils.subprocess, "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=old_origin),
    )
    monkeypatch.setattr(
        git_utils, "checkout_repository",
        lambda *args: pytest.fail("old origin must not be pulled"),
    )

    def clone(uri, staging, branch, depth):
        if clone_failure:
            raise CallError("clone failed")
        Path(staging).mkdir()
        (Path(staging) / "identity").write_text("new")

    monkeypatch.setattr(git_utils, "clone_repository", clone)


def leftovers(destination):
    return list(destination.parent.glob(destination.name + ".staging.*")) + list(
        destination.parent.glob(destination.name + ".previous.*")
    )


def test_origin_migration_replaces_checkout_after_staged_clone(git_utils, monkeypatch, tmp_path):
    destination = tmp_path / "catalog"
    prepare(monkeypatch, git_utils, destination, "https://example.invalid/old")
    assert git_utils.pull_clone_repository("https://example.invalid/new", str(destination), "master")
    assert (destination / "identity").read_text() == "new"
    assert not leftovers(destination)
    assert str(destination) in git_utils.GIT_LOCK


def test_failed_clone_preserves_old_checkout(git_utils, monkeypatch, tmp_path):
    destination = tmp_path / "catalog"
    prepare(monkeypatch, git_utils, destination, "https://example.invalid/old", clone_failure=True)
    with pytest.raises(CallError, match="clone failed"):
        git_utils.pull_clone_repository("https://example.invalid/new", str(destination), "master")
    assert (destination / "identity").read_text() == "old"
    assert not leftovers(destination)


def test_failed_install_rename_restores_old_checkout(git_utils, monkeypatch, tmp_path):
    destination = tmp_path / "catalog"
    prepare(monkeypatch, git_utils, destination, "https://example.invalid/old")
    real_rename = git_utils.os.rename

    def fail_staging_rename(src, dst):
        if ".staging." in str(src) and dst == str(destination):
            raise OSError("staging rename failed")
        return real_rename(src, dst)

    monkeypatch.setattr(git_utils.os, "rename", fail_staging_rename)
    with pytest.raises(OSError, match="staging rename failed"):
        git_utils.pull_clone_repository("https://example.invalid/new", str(destination), "master")
    assert (destination / "identity").read_text() == "old"
    assert not leftovers(destination)


def test_same_origin_updates_in_place(git_utils, monkeypatch, tmp_path):
    destination = tmp_path / "catalog"
    uri = "https://example.invalid/current"
    prepare(monkeypatch, git_utils, destination, uri)
    calls = []
    monkeypatch.setattr(git_utils, "clone_repository", lambda *args: pytest.fail("unexpected clone"))
    monkeypatch.setattr(git_utils, "checkout_repository", lambda *args: calls.append("checkout"))
    monkeypatch.setattr(git_utils, "update_repo", lambda *args: calls.append("pull"))
    assert git_utils.pull_clone_repository(uri, str(destination), "master")
    assert calls == ["checkout", "pull"]
    assert (destination / "identity").read_text() == "old"


def mount_destination(monkeypatch, git_utils, destination, nested=None):
    def is_mount(path):
        return str(path) in {str(destination), str(nested)} if nested else str(path) == str(destination)

    monkeypatch.setattr(git_utils.os.path, "ismount", is_mount)

def mount_transactions(destination):
    return list(destination.glob(".catalog-migration.*"))


def test_mounted_origin_migration_keeps_dataset_and_installs_checkout(git_utils, monkeypatch, tmp_path):
    destination = tmp_path / "catalog"
    prepare(monkeypatch, git_utils, destination, "https://example.invalid/old")
    mount_destination(monkeypatch, git_utils, destination)
    real_rename = git_utils.os.rename

    def forbid_mount_rename(src, dst):
        assert str(src) != str(destination)
        assert str(dst) != str(destination)
        return real_rename(src, dst)

    monkeypatch.setattr(git_utils.os, "rename", forbid_mount_rename)
    assert git_utils.pull_clone_repository("https://example.invalid/new", str(destination), "master")
    assert destination.is_dir()
    assert (destination / "identity").read_text() == "new"
    assert not mount_transactions(destination)


def test_mounted_failed_clone_preserves_old_checkout(git_utils, monkeypatch, tmp_path):
    destination = tmp_path / "catalog"
    prepare(monkeypatch, git_utils, destination, "https://example.invalid/old", clone_failure=True)
    mount_destination(monkeypatch, git_utils, destination)
    with pytest.raises(CallError, match="clone failed"):
        git_utils.pull_clone_repository("https://example.invalid/new", str(destination), "master")
    assert (destination / "identity").read_text() == "old"
    assert not mount_transactions(destination)


def test_mounted_install_failure_restores_old_checkout(git_utils, monkeypatch, tmp_path):
    destination = tmp_path / "catalog"
    prepare(monkeypatch, git_utils, destination, "https://example.invalid/old")
    mount_destination(monkeypatch, git_utils, destination)
    real_rename = git_utils.os.rename

    def fail_staging_move(src, dst):
        if Path(src).parent.name == "staging" and str(dst) == str(destination / "identity"):
            raise OSError("staging move failed")
        return real_rename(src, dst)

    monkeypatch.setattr(git_utils.os, "rename", fail_staging_move)
    with pytest.raises(OSError, match="staging move failed"):
        git_utils.pull_clone_repository("https://example.invalid/new", str(destination), "master")
    assert (destination / "identity").read_text() == "old"
    assert not mount_transactions(destination)


def test_mounted_stale_transaction_blocks_replacement(git_utils, monkeypatch, tmp_path):
    destination = tmp_path / "catalog"
    prepare(monkeypatch, git_utils, destination, "https://example.invalid/old")
    mount_destination(monkeypatch, git_utils, destination)
    stale = destination / ".catalog-migration.unfinished"
    stale.mkdir()
    with pytest.raises(CallError, match="incomplete catalog migration"):
        git_utils.pull_clone_repository("https://example.invalid/new", str(destination), "master")
    assert (destination / "identity").read_text() == "old"
    assert stale.is_dir()


def test_mounted_nested_mount_blocks_replacement(git_utils, monkeypatch, tmp_path):
    destination = tmp_path / "catalog"
    prepare(monkeypatch, git_utils, destination, "https://example.invalid/old")
    nested = destination / "nested"
    nested.mkdir()
    mount_destination(monkeypatch, git_utils, destination, nested)
    with pytest.raises(CallError, match="Nested mountpoint"):
        git_utils.pull_clone_repository("https://example.invalid/new", str(destination), "master")
    assert (destination / "identity").read_text() == "old"
    assert nested.is_dir()
    assert not mount_transactions(destination)


def test_mounted_partial_install_rolls_back_new_and_old_entries(git_utils, monkeypatch, tmp_path):
    destination = tmp_path / "catalog"
    prepare(monkeypatch, git_utils, destination, "https://example.invalid/old")
    mount_destination(monkeypatch, git_utils, destination)

    def clone(uri, staging, branch, depth):
        Path(staging).mkdir()
        (Path(staging) / "identity").write_text("new")
        (Path(staging) / "second").write_text("new")

    monkeypatch.setattr(git_utils, "clone_repository", clone)
    real_rename = git_utils.os.rename

    def fail_second_move(src, dst):
        if Path(src).parent.name == "staging" and str(dst) == str(destination / "second"):
            raise OSError("second move failed")
        return real_rename(src, dst)

    monkeypatch.setattr(git_utils.os, "rename", fail_second_move)
    with pytest.raises(OSError, match="second move failed"):
        git_utils.pull_clone_repository("https://example.invalid/new", str(destination), "master")
    assert (destination / "identity").read_text() == "old"
    assert not (destination / "second").exists()
    assert not mount_transactions(destination)
