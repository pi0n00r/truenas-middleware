from contextlib import closing
import re
import textwrap

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from middlewared.rclone.base import BaseRcloneRemote
from middlewared.schema import Int
from middlewared.service_exception import CallError
from middlewared.validators import Range


def normalize_s3_endpoint(value):
    if not isinstance(value, str):
        raise CallError("Backblaze B2 requires an S3 endpoint in the bucket's region")

    endpoint = value.strip().lower()
    if endpoint.startswith("https://"):
        endpoint = endpoint[8:]
    if not re.fullmatch(r"s3\.[a-z0-9]+(?:-[a-z0-9]+)*\.backblazeb2\.com", endpoint):
        raise CallError("Backblaze B2 S3 endpoint must be s3.<region>.backblazeb2.com")
    return endpoint


def normalize_s3_bucket(value):
    if (
        not isinstance(value, str) or
        not re.fullmatch(r"[a-z0-9][a-z0-9.-]{4,61}[a-z0-9]", value) or
        ".." in value or value.startswith(("b2-", "xn--", "sthree-", "amzn-s3-demo-")) or
        value.endswith(("-s3alias", "--ol-s3", ".mrap", "--x-s3", "--table-s3")) or
        re.fullmatch(r"\d+(?:\.\d+){3}", value)
    ):
        raise CallError("Backblaze B2 requires a valid existing S3-compatible bucket name")
    return value


def normalize_repository_folder(value):
    if not isinstance(value, str) or not value.strip("/").strip():
        raise CallError("Backblaze B2 Cloud Backup requires a repository folder within the bucket")
    parts = value.strip("/").split("/")
    if any(part in (".", "..") for part in parts) or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise CallError("Backblaze B2 repository folder cannot contain dot components or control characters")
    return "/".join(part for part in parts if part)


class B2RcloneRemote(BaseRcloneRemote):
    name = "B2"
    title = "Backblaze B2"

    buckets = True

    fast_list = True

    rclone_type = "b2"
    restic_type = "s3"

    task_schema = [
        Int("chunk_size", title="Upload chunk size (in megabytes)", description=textwrap.dedent("""\
            Upload chunk size. Must fit in memory. Note that these chunks are buffered in memory and there might be a
            maximum of «--transfers» chunks in progress at once. Also, your largest file must be split in no more
            than 10 000 chunks.
        """), default=96, validators=[Range(min_=5)]),
    ]

    async def get_task_extra(self, task):
        chunk_size = task["attributes"].get("chunk_size", 96)
        extra = {"chunk_size": f"{chunk_size}M"}
        if chunk_size > 200:
            extra["upload_cutoff"] = f"{chunk_size}M"
        return extra

    async def validate_task_basic(self, task, credentials, verrors):
        if "s3_endpoint" in task["attributes"]:
            for field, normalize in (
                ("s3_endpoint", normalize_s3_endpoint),
                ("bucket", normalize_s3_bucket),
                ("folder", normalize_repository_folder),
            ):
                try:
                    task["attributes"][field] = normalize(task["attributes"].get(field))
                except CallError as error:
                    verrors.add(field, error.errmsg)

    def get_restic_config(self, task):
        provider = task["credentials"]["provider"]
        endpoint = normalize_s3_endpoint(task["attributes"].get("s3_endpoint"))
        normalize_s3_bucket(task["attributes"].get("bucket"))
        normalize_repository_folder(task["attributes"].get("folder"))
        return endpoint, {
            "AWS_ACCESS_KEY_ID": provider["account"],
            "AWS_SECRET_ACCESS_KEY": provider["key"],
            "AWS_DEFAULT_REGION": endpoint.split(".")[1],
        }

    def ensure_restic_bucket(self, task):
        endpoint, env = self.get_restic_config(task)
        try:
            with closing(boto3.client(
                "s3",
                endpoint_url=f"https://{endpoint}",
                region_name=env["AWS_DEFAULT_REGION"],
                aws_access_key_id=env["AWS_ACCESS_KEY_ID"],
                aws_secret_access_key=env["AWS_SECRET_ACCESS_KEY"],
                config=Config(
                    signature_version="s3v4",
                    connect_timeout=10,
                    read_timeout=30,
                    retries={"mode": "standard", "total_max_attempts": 3},
                    s3={"addressing_style": "path"},
                ),
            )) as client:
                client.list_objects_v2(
                    Bucket=task["attributes"]["bucket"],
                    Prefix=normalize_repository_folder(task["attributes"]["folder"]) + "/",
                    MaxKeys=1,
                )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in ("NoSuchBucket", "404"):
                raise CallError("Backblaze B2 Cloud Backup requires an existing bucket") from None
            raise CallError(
                "Backblaze B2 bucket or repository prefix is not accessible with these credentials"
            ) from None
        except BotoCoreError:
            raise CallError("Unable to verify the Backblaze B2 bucket and repository prefix") from None

    async def get_task_extra_args(self, task):
        chunk_size = task["attributes"].get("chunk_size", 96)
        if chunk_size > 128:
            return [f"--multi-thread-cutoff={chunk_size * 2 + 1}M"]

        return []
