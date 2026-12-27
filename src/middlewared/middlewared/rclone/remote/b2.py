import re
import textwrap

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
            try:
                normalize_s3_endpoint(task["attributes"]["s3_endpoint"])
            except CallError as e:
                verrors.add("s3_endpoint", e.errmsg)
            folder = task["attributes"].get("folder")
            if not isinstance(folder, str) or not folder.strip("/"):
                verrors.add("folder", "Backblaze B2 Cloud Backup requires a repository folder within the bucket")

    def get_restic_config(self, task):
        provider = task["credentials"]["provider"]
        endpoint = normalize_s3_endpoint(task["attributes"].get("s3_endpoint"))
        return endpoint, {
            "AWS_ACCESS_KEY_ID": provider["account"],
            "AWS_SECRET_ACCESS_KEY": provider["key"],
        }

    async def get_task_extra_args(self, task):
        chunk_size = task["attributes"].get("chunk_size", 96)
        if chunk_size > 128:
            return [f"--multi-thread-cutoff={chunk_size * 2 + 1}M"]

        return []
