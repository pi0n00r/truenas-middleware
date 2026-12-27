import asyncio
from unittest.mock import Mock

import pytest

from middlewared.plugins.cloud.remotes import REMOTES
from middlewared.plugins.cloud_backup.restic import get_restic_config
from middlewared.rclone.remote.b2 import B2RcloneRemote, normalize_s3_endpoint
from middlewared.service_exception import CallError


@pytest.mark.parametrize("value", [
    "s3.us-west-004.backblazeb2.com",
    "https://s3.us-west-004.backblazeb2.com",
])
def test_b2_s3_endpoint(value):
    assert normalize_s3_endpoint(value) == "s3.us-west-004.backblazeb2.com"


@pytest.mark.parametrize("value", [
    "", "http://s3.us-west-004.backblazeb2.com", "s3.us-west-004.backblazeb2.com/path",
    "s3.us-west-004.backblazeb2.com:443", "s3.us-west-004.example.com",
])
def test_b2_s3_endpoint_rejects_invalid_host(value):
    with pytest.raises(CallError, match="Backblaze B2"):
        normalize_s3_endpoint(value)


def test_b2_cloud_backup_uses_s3_without_changing_native_sync(monkeypatch):
    remote = B2RcloneRemote(None)
    monkeypatch.setitem(REMOTES, "B2", remote)
    task = {
        "credentials": {"provider": {"type": "B2", "account": "key-id", "key": "application-key"}},
        "attributes": {
            "bucket": "private-bucket", "folder": "restic/nas",
            "s3_endpoint": "s3.us-west-004.backblazeb2.com",
        },
        "password": "repository-password",
    }

    config = get_restic_config(task)

    assert remote.rclone_type == "b2"
    assert config.cmd == [
        "restic", "--no-cache", "--json", "-r",
        "s3:s3.us-west-004.backblazeb2.com/private-bucket/restic/nas",
    ]
    assert config.env == {
        "AWS_ACCESS_KEY_ID": "key-id",
        "AWS_SECRET_ACCESS_KEY": "application-key",
        "RESTIC_PASSWORD": "repository-password",
    }


def test_b2_backup_requires_a_nonroot_repository_folder():
    remote = B2RcloneRemote(None)
    errors = Mock()
    task = {"attributes": {"folder": "/", "s3_endpoint": "s3.us-west-004.backblazeb2.com"}}

    asyncio.run(remote.validate_task_basic(task, None, errors))

    errors.add.assert_called_once_with(
        "folder", "Backblaze B2 Cloud Backup requires a repository folder within the bucket",
    )


def test_b2_native_sync_root_folder_is_unchanged():
    remote = B2RcloneRemote(None)
    errors = Mock()

    asyncio.run(remote.validate_task_basic({"attributes": {"folder": "/"}}, None, errors))

    errors.add.assert_not_called()
