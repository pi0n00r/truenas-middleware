from pathlib import Path
import unittest


PACKAGING = Path(__file__).resolve().parents[2] / 'src/freenas/debian'


class TruenasFilesPackagingTests(unittest.TestCase):
    def test_binary_targets_preserve_nonroot_archive_ownership(self):
        source = (PACKAGING / 'control').read_text().split('\n\n', 1)[0]
        fields = [line for line in source.splitlines() if line.startswith('Rules-Requires-Root:')]
        self.assertEqual(fields, ['Rules-Requires-Root: binary-targets'])

    def test_both_administrator_homes_keep_private_950_ownership(self):
        rules = (PACKAGING / 'rules').read_text()
        for username in ('genasis_admin', 'truenas_admin'):
            with self.subTest(username=username):
                home = f'debian/truenas-files/home/{username}'
                self.assertIn(f'chmod 700 {home};', rules)
                self.assertIn(f'chown -R 950:950 {home};', rules)


if __name__ == '__main__':
    unittest.main()
