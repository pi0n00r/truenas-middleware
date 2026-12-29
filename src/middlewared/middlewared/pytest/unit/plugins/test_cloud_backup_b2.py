import asyncio
import subprocess
from unittest.mock import Mock, call

import boto3
from botocore.exceptions import ClientError, EndpointConnectionError
from botocore.stub import Stubber
import pytest

from middlewared.plugins.cloud.remotes import REMOTES
from middlewared.plugins.cloud_backup.init import CloudBackupService
from middlewared.plugins.cloud_backup.restic import get_restic_config
from middlewared.rclone.remote.b2 import (
    B2RcloneRemote, normalize_repository_folder, normalize_s3_bucket, normalize_s3_endpoint,
)
from middlewared.rclone.remote.storjix import StorjIxRcloneRemote
from middlewared.service_exception import CallError


@pytest.fixture
def b2_task():
    return {
        "credentials": {
            "id": 7,
            "provider": {"type": "B2", "account": "key-id", "key": "application-key"},
        },
        "attributes": {
            "bucket": "private-bucket", "folder": "restic/nas",
            "s3_endpoint": "s3.us-west-004.backblazeb2.com",
        },
        "password": "repository-password",
    }


@pytest.fixture
def s3_client(monkeypatch):
    client = Mock()
    factory = Mock(return_value=client)
    monkeypatch.setattr("middlewared.rclone.remote.b2.boto3.client", factory)
    return factory, client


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


@pytest.mark.parametrize("value", ["private-bucket", "bucket.name", "123456", "a" * 63])
def test_b2_bucket_name(value):
    assert normalize_s3_bucket(value) == value


@pytest.mark.parametrize("value", [
    None, "", "short", "a" * 64, "UpperCase", "bucket/path", "bucket name", " bucket-name",
    "bucket_name", "bucket..name", ".bucket", "bucket.", "-bucket", "bucket-", "b2-bucket", "192.168.1.1",
    "xn--bucket", "sthree-bucket", "amzn-s3-demo-bucket", "bucket-s3alias", "bucket--ol-s3", "bucket.mrap",
    "bucket--x-s3", "bucket--table-s3",
])
def test_b2_bucket_name_rejects_invalid_name(value):
    with pytest.raises(CallError, match="existing S3-compatible bucket"):
        normalize_s3_bucket(value)


@pytest.mark.parametrize("value", ["restic/nas", "/restic/nas/", "//restic//nas//"])
def test_b2_repository_folder_is_normalized(value):
    assert normalize_repository_folder(value) == "restic/nas"


@pytest.mark.parametrize("value", [
    None, "", "/", "///", " ", "/ /", ".", "./", "repo/..", "../repo", "repo/./nas",
    "repo/\nname", "repo/\x00name", "repo/\x7fname",
])
def test_b2_repository_folder_rejects_root_or_ambiguous_path(value):
    with pytest.raises(CallError, match="repository folder"):
        normalize_repository_folder(value)


@pytest.mark.parametrize("region", ["us-west-004", "eu-central-003", "ca-east-006"])
def test_b2_cloud_backup_uses_s3_without_changing_native_sync(monkeypatch, b2_task, region):
    remote = B2RcloneRemote(None)
    monkeypatch.setitem(REMOTES, "B2", remote)
    b2_task["attributes"]["s3_endpoint"] = f"s3.{region}.backblazeb2.com"

    config = get_restic_config(b2_task)

    assert remote.rclone_type == "b2"
    assert config.cmd == [
        "restic", "--no-cache", "--json", "-r",
        f"s3:s3.{region}.backblazeb2.com/private-bucket/restic/nas",
    ]
    assert config.env == {
        "AWS_ACCESS_KEY_ID": "key-id",
        "AWS_SECRET_ACCESS_KEY": "application-key",
        "AWS_DEFAULT_REGION": region,
        "RESTIC_PASSWORD": "repository-password",
    }


def test_b2_backup_requires_a_nonroot_repository_folder():
    remote = B2RcloneRemote(None)
    errors = Mock()
    task = {"attributes": {
        "bucket": "private-bucket", "folder": "/", "s3_endpoint": "s3.us-west-004.backblazeb2.com",
    }}

    asyncio.run(remote.validate_task_basic(task, None, errors))

    errors.add.assert_called_once_with(
        "folder", "Backblaze B2 Cloud Backup requires a repository folder within the bucket",
    )


def test_b2_native_sync_root_folder_is_unchanged():
    remote = B2RcloneRemote(None)
    errors = Mock()

    asyncio.run(remote.validate_task_basic({"attributes": {"folder": "/"}}, None, errors))

    errors.add.assert_not_called()


def test_b2_backup_normalizes_attributes(b2_task):
    remote = B2RcloneRemote(None)
    errors = Mock()
    b2_task["attributes"].update({
        "s3_endpoint": " HTTPS://S3.US-WEST-004.BACKBLAZEB2.COM ",
        "folder": "/restic//nas/",
    })

    asyncio.run(remote.validate_task_basic(b2_task, None, errors))

    errors.add.assert_not_called()
    assert b2_task["attributes"] == {
        "s3_endpoint": "s3.us-west-004.backblazeb2.com", "bucket": "private-bucket", "folder": "restic/nas",
    }


def test_b2_init_checks_only_repository_prefix(monkeypatch, b2_task, s3_client):
    remote = B2RcloneRemote(None)
    monkeypatch.setitem(REMOTES, "B2", remote)
    middleware = Mock()
    service = CloudBackupService(middleware)
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr("middlewared.plugins.cloud_backup.init.subprocess.run", run)

    service.init(b2_task)

    factory, client = s3_client
    factory.assert_called_once()
    assert factory.call_args.args == ("s3",)
    options = factory.call_args.kwargs
    assert options["endpoint_url"] == "https://s3.us-west-004.backblazeb2.com"
    assert options["region_name"] == "us-west-004"
    assert options["aws_access_key_id"] == "key-id"
    assert options["aws_secret_access_key"] == "application-key"
    assert options["config"].signature_version == "s3v4"
    assert options["config"].connect_timeout == 10
    assert options["config"].read_timeout == 30
    assert options["config"].retries == {"mode": "standard", "total_max_attempts": 3}
    assert options["config"].s3 == {"addressing_style": "path"}
    client.list_objects_v2.assert_called_once_with(Bucket="private-bucket", Prefix="restic/nas/", MaxKeys=1)
    client.close.assert_called_once_with()
    client.list_buckets.assert_not_called()
    client.create_bucket.assert_not_called()
    middleware.call_sync.assert_called_once_with("network.general.will_perform_activity", "cloud_backup")
    run.assert_called_once_with(
        get_restic_config(b2_task).cmd + ["init"],
        env=get_restic_config(b2_task).env,
        capture_output=True,
        text=True,
        check=True,
    )


def test_b2_preflight_uses_real_s3_client_without_context_protocol(monkeypatch, b2_task):
    client = boto3.client(
        "s3", endpoint_url="https://s3.us-west-004.backblazeb2.com", region_name="us-west-004",
        aws_access_key_id="key-id", aws_secret_access_key="application-key",
    )
    close = Mock(wraps=client.close)
    monkeypatch.setattr(client, "close", close)
    monkeypatch.setattr("middlewared.rclone.remote.b2.boto3.client", Mock(return_value=client))
    with Stubber(client) as stubber:
        stubber.add_response(
            "list_objects_v2", {"IsTruncated": False, "KeyCount": 0},
            {"Bucket": "private-bucket", "Prefix": "restic/nas/", "MaxKeys": 1},
        )

        B2RcloneRemote(None).ensure_restic_bucket(b2_task)

        stubber.assert_no_pending_responses()
    close.assert_called_once_with()


@pytest.mark.parametrize("error, message", [
    (ClientError({"Error": {"Code": "NoSuchBucket", "Message": "sensitive-value"}}, "ListObjectsV2"),
     "requires an existing bucket"),
    (ClientError({"Error": {"Code": "404", "Message": "sensitive-value"}}, "ListObjectsV2"),
     "requires an existing bucket"),
    (ClientError({"Error": {"Code": "AccessDenied", "Message": "sensitive-value"}}, "ListObjectsV2"),
     "not accessible with these credentials"),
    (EndpointConnectionError(endpoint_url="https://sensitive-value"), "Unable to verify"),
])
def test_b2_failed_bucket_check_never_initializes(monkeypatch, b2_task, s3_client, error, message):
    remote = B2RcloneRemote(None)
    monkeypatch.setitem(REMOTES, "B2", remote)
    middleware = Mock()
    service = CloudBackupService(middleware)
    run = Mock()
    monkeypatch.setattr("middlewared.plugins.cloud_backup.init.subprocess.run", run)
    s3_client[1].list_objects_v2.side_effect = error

    with pytest.raises(CallError, match=message) as raised:
        service.init(b2_task)

    assert "sensitive-value" not in str(raised.value)
    s3_client[1].close.assert_called_once_with()
    run.assert_not_called()
    middleware.call_sync.assert_called_once_with("network.general.will_perform_activity", "cloud_backup")


@pytest.mark.parametrize("existing", [False, True])
def test_storj_initialization_is_unchanged(monkeypatch, existing):
    monkeypatch.setitem(REMOTES, "STORJ_IX", StorjIxRcloneRemote(None))
    task = {
        "credentials": {
            "id": 2,
            "provider": {
                "type": "STORJ_IX", "endpoint": "https://gateway.storjshare.io",
                "access_key_id": "storj-id", "secret_access_key": "storj-key",
            },
        },
        "attributes": {"bucket": "storj-bucket", "folder": "existing/repository"},
        "password": "storj-password",
    }
    middleware = Mock()
    middleware.call_sync.side_effect = [None, [{"Name": "storj-bucket"}] if existing else [], None]
    service = CloudBackupService(middleware)
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr("middlewared.plugins.cloud_backup.init.subprocess.run", run)

    service.init(task)

    expected = [
        call("network.general.will_perform_activity", "cloud_backup"),
        call("cloudsync.list_buckets", 2),
    ]
    if not existing:
        expected.append(call("cloudsync.create_bucket", 2, "storj-bucket"))
    assert middleware.call_sync.call_args_list == expected
    assert run.call_args.args[0] == [
        "restic", "--no-cache", "--json", "-r",
        "s3:gateway.storjshare.io/storj-bucket/existing/repository", "init",
    ]
    assert run.call_args.kwargs["env"] == {
        "AWS_ACCESS_KEY_ID": "storj-id", "AWS_SECRET_ACCESS_KEY": "storj-key", "RESTIC_PASSWORD": "storj-password",
    }
