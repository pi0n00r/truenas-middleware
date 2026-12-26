# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=genasis
import hashlib
import json
import unittest

from middlewared.plugins.apps.stopped_update import config_digest, require_stopped_custom_app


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


if __name__ == '__main__':
    unittest.main()
