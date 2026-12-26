# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=truenas-middleware
# AI-NOTICE:Repository=https://github.com/pi0n00r/truenas-middleware
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import typing
import uuid
from collections import defaultdict

from middlewared.service import CallError
from middlewared.utils.git import clone_repository, checkout_repository, update_repo, validate_git_repo


GIT_LOCK = defaultdict(threading.Lock)
logger = logging.getLogger('catalog_utils')
MOUNT_TRANSACTION_PREFIX = '.catalog-migration.'


def convert_repository_to_path(git_repository_uri: str, branch: str) -> str:
    return git_repository_uri.split('://', 1)[-1].replace('/', '_').replace('.', '_') + f'_{branch}'


def replace_mounted_repository(repository_uri: str, destination: str, branch: str, depth: typing.Optional[int]):
    """Replace a checkout without renaming the ZFS dataset mountpoint itself."""
    if any(entry.name.startswith(MOUNT_TRANSACTION_PREFIX) for entry in os.scandir(destination)):
        raise CallError(f'An incomplete catalog migration exists at {destination!r}; preserve it for recovery')

    transaction = tempfile.mkdtemp(prefix=MOUNT_TRANSACTION_PREFIX, dir=destination)
    staging = os.path.join(transaction, 'staging')
    previous = os.path.join(transaction, 'previous')
    try:
        clone_repository(repository_uri, staging, branch, depth)
        os.mkdir(previous)
    except BaseException:
        shutil.rmtree(transaction)
        raise

    old_names = []
    new_names = []
    try:
        old_entries = [entry for entry in os.scandir(destination) if entry.path != transaction]
        if any(entry.name == '.zfs' or os.path.ismount(entry.path) for entry in old_entries):
            raise CallError(f'Nested mountpoint in catalog checkout at {destination!r}; preserving existing data')
        for entry in old_entries:
            os.rename(entry.path, os.path.join(previous, entry.name))
            old_names.append(entry.name)
        for entry in list(os.scandir(staging)):
            os.rename(entry.path, os.path.join(destination, entry.name))
            new_names.append(entry.name)
    except BaseException:
        try:
            for name in reversed(new_names):
                os.rename(os.path.join(destination, name), os.path.join(staging, name))
            for name in reversed(old_names):
                os.rename(os.path.join(previous, name), os.path.join(destination, name))
        except BaseException:
            logger.exception('Could not roll back catalog migration at %r; transaction retained', transaction)
            raise
        try:
            shutil.rmtree(transaction)
        except OSError:
            logger.warning('Could not remove rolled-back catalog transaction at %r', transaction, exc_info=True)
        raise

    try:
        shutil.rmtree(transaction)
    except OSError:
        logger.warning('Could not remove previous catalog checkout at %r', transaction, exc_info=True)


def pull_clone_repository(repository_uri: str, destination: str, branch: str, depth: typing.Optional[int] = 1):
    with GIT_LOCK[destination]:
        valid_repo = validate_git_repo(destination)
        origin = None
        if valid_repo:
            result = subprocess.run(
                ['git', '-C', destination, 'remote', 'get-url', 'origin'], capture_output=True, text=True
            )
            if result.returncode == 0:
                origin = result.stdout.strip()

        clone_repo = not valid_repo or origin != repository_uri
        if valid_repo and not clone_repo:
            # We will try to checkout branch and do a git pull, if any of these operations fail,
            # we will clone the repository again.
            # Why they might fail is if user has been manually playing with the repo or repo was force-pushed
            try:
                checkout_repository(destination, branch)
                update_repo(destination, branch)
            except CallError:
                clone_repo = True

        if clone_repo:
            if os.path.ismount(destination):
                replace_mounted_repository(repository_uri, destination, branch, depth)
                return True
            # Preserve the old checkout until the replacement clone succeeds.
            staging = f'{destination}.staging.{uuid.uuid4().hex}'
            previous = f'{destination}.previous.{uuid.uuid4().hex}'
            try:
                clone_repository(repository_uri, staging, branch, depth)
            except CallError as e:
                if os.path.lexists(staging):
                    shutil.rmtree(staging)
                raise CallError(f'Failed to clone {repository_uri!r} repository at {destination!r} destination: {e}')
            try:
                if os.path.lexists(destination):
                    os.rename(destination, previous)
                try:
                    os.rename(staging, destination)
                except BaseException:
                    if os.path.lexists(previous):
                        os.rename(previous, destination)
                    raise
                if os.path.lexists(previous):
                    try:
                        shutil.rmtree(previous)
                    except OSError:
                        logger.warning('Could not remove previous catalog checkout at %r', previous, exc_info=True)
            finally:
                if os.path.lexists(staging):
                    shutil.rmtree(staging)

        return True
