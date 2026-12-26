import logging
import os
import shutil
import subprocess
import threading
import typing
import uuid
from collections import defaultdict

from middlewared.service import CallError
from middlewared.utils.git import clone_repository, checkout_repository, update_repo, validate_git_repo


GIT_LOCK = defaultdict(threading.Lock)
logger = logging.getLogger('catalog_utils')


def convert_repository_to_path(git_repository_uri: str, branch: str) -> str:
    return git_repository_uri.split('://', 1)[-1].replace('/', '_').replace('.', '_') + f'_{branch}'


def pull_clone_repository(repository_uri: str, destination: str, branch: str, depth: typing.Optional[int] = 1):
    with GIT_LOCK[repository_uri]:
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
