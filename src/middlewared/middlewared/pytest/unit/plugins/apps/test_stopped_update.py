# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=genasis
import hashlib
import json
import unittest
from pathlib import Path
import tempfile
from unittest.mock import patch

import yaml

from middlewared.plugins.apps.stopped_update import (
    StoppedUpdateError, config_digest, require_stopped_custom_app, write_stopped_custom_config,
)


class StoppedUpdateTests(unittest.TestCase):
    def test_digest_matches_standalone_installer_contract(self):
        config = {'services': {'nextcloud': {'image': 'example@sha256:abc', 'environment': {'B': '2', 'A': '1'}}}}
        expected = hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(config_digest(config), expected)

    def test_reject_non_custom(self):
        config = {'services': {}}
        with self.assertRaisesRegex(ValueError, 'custom'):
            require_stopped_custom_app({'custom_app': False, 'state': 'STOPPED'}, config, config_digest(config))

    def test_reject_running(self):
        config = {'services': {}}
        with self.assertRaisesRegex(ValueError, 'stopped'):
            require_stopped_custom_app({'custom_app': True, 'state': 'RUNNING'}, config, config_digest(config))

    def test_reject_changed_config(self):
        with self.assertRaisesRegex(ValueError, 'changed'):
            require_stopped_custom_app({'custom_app': True, 'state': 'STOPPED'}, {'services': {}}, '0' * 64)

    def test_accept_exact_stopped_custom(self):
        config = {'services': {'nextcloud': {'image': 'example@sha256:abc'}}}
        self.assertIsNone(require_stopped_custom_app(
            {'custom_app': True, 'state': 'STOPPED'}, config, config_digest(config),
        ))


    def test_two_file_write_readback(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "user_config.yaml"
            compose_path = Path(directory) / "docker-compose.yaml"
            old, new = {'services': {'old': {}}}, {'services': {'new': {}}}
            old_bytes, new_bytes = yaml.safe_dump(old).encode(), yaml.safe_dump(new).encode()
            config_path.write_bytes(old_bytes)
            compose_path.write_bytes(old_bytes)

            def write_both():
                config_path.write_bytes(new_bytes)
                compose_path.write_bytes(new_bytes)

            write_stopped_custom_config(
                config_path, compose_path, config_digest(old), config_digest(new), write_both, lambda: None,
            )
            self.assertEqual(config_path.read_bytes(), new_bytes)
            self.assertEqual(compose_path.read_bytes(), new_bytes)
            self.assertFalse((Path(directory) / ".stopped-update-pending.json").exists())

    def test_second_file_failure_restores_both(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "user_config.yaml"
            compose_path = Path(directory) / "docker-compose.yaml"
            old, new = {'services': {'old': {}}}, {'services': {'new': {}}}
            old_bytes, new_bytes = yaml.safe_dump(old).encode(), yaml.safe_dump(new).encode()
            config_path.write_bytes(old_bytes)
            compose_path.write_bytes(old_bytes)

            def fail_after_first_write():
                config_path.write_bytes(new_bytes)
                raise OSError("injected second-file failure")

            with self.assertRaisesRegex(OSError, "injected"):
                write_stopped_custom_config(
                    config_path, compose_path, config_digest(old), config_digest(new),
                    fail_after_first_write, lambda: None,
                )
            self.assertEqual(config_path.read_bytes(), old_bytes)
            self.assertEqual(compose_path.read_bytes(), old_bytes)
            self.assertFalse((Path(directory) / ".stopped-update-pending.json").exists())

    def test_orphaned_journal_blocks_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "user_config.yaml"
            compose_path = Path(directory) / "docker-compose.yaml"
            old = {'services': {}}
            old_bytes = yaml.safe_dump(old).encode()
            config_path.write_bytes(old_bytes)
            compose_path.write_bytes(old_bytes)
            (Path(directory) / ".stopped-update-pending.json").write_text("interrupted")
            with self.assertRaisesRegex(StoppedUpdateError, "recovery"):
                write_stopped_custom_config(
                    config_path, compose_path, config_digest(old), config_digest(old),
                    lambda: self.fail("writer must not run"), lambda: None,
                )

    def test_mismatched_compose_blocks_before_write(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "user_config.yaml"
            compose_path = Path(directory) / "docker-compose.yaml"
            old = {'services': {'old': {}}}
            config_path.write_bytes(yaml.safe_dump(old).encode())
            compose_path.write_bytes(yaml.safe_dump({'services': {'different': {}}}).encode())
            with self.assertRaisesRegex(StoppedUpdateError, "differ"):
                write_stopped_custom_config(
                    config_path, compose_path, config_digest(old), config_digest(old),
                    lambda: self.fail("writer must not run"), lambda: None,
                )


    def test_failed_rollback_retains_private_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "user_config.yaml"
            compose_path = Path(directory) / "docker-compose.yaml"
            old, new = {'services': {'old': {}}}, {'services': {'new': {}}}
            old_bytes, new_bytes = yaml.safe_dump(old).encode(), yaml.safe_dump(new).encode()
            config_path.write_bytes(old_bytes)
            compose_path.write_bytes(old_bytes)

            def fail_after_first_write():
                config_path.write_bytes(new_bytes)
                raise OSError("injected write failure")

            with patch("middlewared.plugins.apps.stopped_update._restore", side_effect=OSError("restore failed")):
                with self.assertRaisesRegex(StoppedUpdateError, "partial"):
                    write_stopped_custom_config(
                        config_path, compose_path, config_digest(old), config_digest(new),
                        fail_after_first_write, lambda: None,
                    )
            marker = Path(directory) / ".stopped-update-pending.json"
            self.assertTrue(marker.exists())
            self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
            self.assertEqual(compose_path.read_bytes(), old_bytes)

if __name__ == '__main__':
    unittest.main()
