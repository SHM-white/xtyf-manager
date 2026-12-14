import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from deploy import update_release


class UpdateTests(unittest.TestCase):
    def test_retry_only_network_errors(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'mkdir'), \
                patch.object(update_release.time, 'sleep'), patch.object(update_release, '_install_once') as install:
            errors = iter(['connection reset', 'invalid requirement'])

            def fail(args, log, deadline, lines):
                lines.append(next(errors))
                raise subprocess.CalledProcessError(1, args)

            install.side_effect = fail
            with self.assertRaises(subprocess.CalledProcessError):
                update_release.install_dependencies('python', 'requirements.txt', Path(tmp) / 'pip.log')
            self.assertEqual(install.call_count, 2)
            first, second = install.call_args_list
            self.assertEqual(first.args[:3], second.args[:3])

    @unittest.skipUnless(sys.platform == 'linux', 'Linux deployment launcher')
    def test_standalone_archive_paths(self):
        script = Path(__file__).resolve().parents[1] / 'deploy/update.sh'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sudo = root / 'sudo'
            sudo.write_text('#!/bin/sh\nexec "$@"\n')
            sudo.chmod(0o700)
            env = {**os.environ, 'HOME': tmp, 'PATH': tmp + ':' + os.environ['PATH']}
            archive = root / 'xtyf-manager-test build.tar.gz'
            with tarfile.open(archive, 'w:gz') as tar:
                for name, data in [('release-manifest.json', b'{}'),
                                   ('deploy/update_release.py', b'import sys; print(sys.argv[1])')]:
                    info = tarfile.TarInfo('release/' + name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            checksum = Path(str(archive) + '.sha256')
            checksum.write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + '  old.tar.gz\n')
            sub = root / 'sub'
            sub.mkdir()
            for cwd, path in [(root, './' + archive.name), (sub, '../' + archive.name), (sub, str(archive))]:
                result = subprocess.check_output(['bash', script, path, 'forwarded'], cwd=cwd, env=env, text=True)
                self.assertIn('\nforwarded\n', result)
            releases = root / 'progress_releases'
            archive.rename(releases / archive.name)
            checksum = checksum.rename(releases / checksum.name)
            subprocess.run(['bash', script, archive.name, 'forwarded'], cwd=sub, env=env, check=True)
            checksum.write_text('0' * 64)
            self.assertNotEqual(subprocess.run(['bash', script, archive.name, 'forwarded'], cwd=root, env=env).returncode, 0)
