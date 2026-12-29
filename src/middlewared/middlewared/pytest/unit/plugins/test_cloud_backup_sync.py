import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from middlewared.plugins.cloud.remotes import REMOTES
from middlewared.plugins.cloud_backup.restic import get_restic_config, run_restic
from middlewared.plugins.cloud_backup.sync import CloudBackupService
from middlewared.rclone.remote.b2 import B2RcloneRemote
from middlewared.rclone.remote.storjix import StorjIxRcloneRemote
from middlewared.service_exception import CallError


@pytest.fixture(params=["B2", "STORJ_IX"])
def backup_task(request, monkeypatch):
    provider_type = request.param
    if provider_type == "B2":
        remote = B2RcloneRemote(None)
        provider = {"type": "B2", "account": "key-id", "key": "application-key"}
        attributes = {"s3_endpoint": "s3.us-west-004.backblazeb2.com"}
    else:
        remote = StorjIxRcloneRemote(None)
        provider = {
            "type": "STORJ_IX", "endpoint": "https://gateway.storjshare.io",
            "access_key_id": "key-id", "secret_access_key": "application-key",
        }
        attributes = {}
    monkeypatch.setitem(REMOTES, provider_type, remote)
    return {
        "id": 7, "description": "Backup", "keep_last": 3, "password": "repository-password",
        "credentials": {"id": 2, "provider": provider},
        "attributes": {"bucket": "private-bucket", "folder": "restic/nas", **attributes},
    }


@pytest.fixture
def sync_mocks(monkeypatch):
    middleware = SimpleNamespace(call=AsyncMock())
    job = Mock()
    backup = AsyncMock()
    retention = AsyncMock()
    monkeypatch.setattr("middlewared.plugins.cloud_backup.sync.restic_backup", backup)
    monkeypatch.setattr("middlewared.plugins.cloud_backup.sync.run_restic", retention)
    return middleware, job, backup, retention


def test_dry_run_does_not_initialize_unlock_or_prune(backup_task, sync_mocks):
    middleware, job, backup, retention = sync_mocks

    asyncio.run(CloudBackupService(middleware)._sync(backup_task, {"dry_run": True}, job))

    backup.assert_awaited_once_with(middleware, job, backup_task, True)
    retention.assert_not_awaited()
    assert call("cloud_backup.ensure_initialized", backup_task) not in middleware.call.await_args_list
    job.set_progress.assert_has_calls([call(0, "Starting"), call(100, "Done")])


def test_backup_keeps_normal_retention(backup_task, sync_mocks):
    middleware, job, backup, retention = sync_mocks

    asyncio.run(CloudBackupService(middleware)._sync(backup_task, {"dry_run": False}, job))

    backup.assert_awaited_once_with(middleware, job, backup_task, False)
    config = get_restic_config(backup_task)
    retention.assert_awaited_once_with(
        job, config.cmd + ["forget", "--keep-last", "3", "--prune"], config.env,
    )
    assert middleware.call.await_args_list == [
        call("cloud_backup.ensure_initialized", backup_task),
        call("alert.oneshot_delete", "CloudBackupTaskFailed", 7),
    ]


def test_retention_failure_surfaces_and_retry_clears_alert(backup_task, sync_mocks):
    middleware, job, backup, retention = sync_mocks
    retention.side_effect = [CallError("repository delete denied"), None]
    service = CloudBackupService(middleware)

    with pytest.raises(CallError, match="repository delete denied"):
        asyncio.run(service._sync(backup_task, {"dry_run": False}, job))

    middleware.call.assert_awaited_with(
        "alert.oneshot_create", "CloudBackupTaskFailed", {"id": 7, "name": "Backup"},
    )
    assert call("alert.oneshot_delete", "CloudBackupTaskFailed", 7) not in middleware.call.await_args_list

    asyncio.run(service._sync(backup_task, {"dry_run": False}, job))

    assert backup.await_count == 2
    assert retention.await_count == 2
    middleware.call.assert_awaited_with("alert.oneshot_delete", "CloudBackupTaskFailed", 7)


@pytest.mark.parametrize("output, returncode, message", [
    (b"Fatal: unable to remove old snapshots: AccessDenied\n", 1, "AccessDenied"),
    (b"", 1, "restic failed with exit code 1"),
    (b"", 3, "restic failed with exit code 3"),
    (b"unexpected failure\n", 3, "unexpected failure\nrestic failed with exit code 3"),
])
def test_restic_nonprogress_failure_is_reported(monkeypatch, output, returncode, message):
    process = SimpleNamespace(
        stdout=SimpleNamespace(read=AsyncMock(return_value=output)),
        wait=AsyncMock(), returncode=returncode,
    )
    monkeypatch.setattr("middlewared.plugins.cloud_backup.restic.Popen", AsyncMock(return_value=process))
    job = SimpleNamespace(
        middleware=Mock(), internal_data={"messages": ["stale backup message"]}, logs_fd_write=AsyncMock(),
    )

    with pytest.raises(CallError) as raised:
        asyncio.run(run_restic(job, ["restic", "forget", "--prune"], {}))

    assert message in str(raised.value)
    assert "stale backup message" not in str(raised.value)
    job.logs_fd_write.assert_awaited_once_with(output)


def test_restic_nonprogress_output_is_bounded_and_logged(monkeypatch):
    output = b"1\n2\n3\n4\n5\n6\n7\n"
    process = SimpleNamespace(
        stdout=SimpleNamespace(read=AsyncMock(return_value=output)), wait=AsyncMock(), returncode=0,
    )
    monkeypatch.setattr("middlewared.plugins.cloud_backup.restic.Popen", AsyncMock(return_value=process))
    job = SimpleNamespace(middleware=Mock(), internal_data={}, logs_fd_write=AsyncMock())

    asyncio.run(run_restic(job, ["restic", "forget", "--prune"], {}))

    assert job.internal_data["messages"] == ["3", "4", "5", "6", "7"]
    job.logs_fd_write.assert_awaited_once_with(output)
