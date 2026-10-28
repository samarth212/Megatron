"""Source provenance checks never contact GitHub, Docker, models or targets."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import fork_source
import jobs


class ForkSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()/'Megatron';self.root.mkdir()
        self.fork = self.root.parent/'Decepticon';self.fork.mkdir()
        contract = self.fork/'packages/decepticon/decepticon/integrations/megatron.py'
        contract.parent.mkdir(parents=True);contract.write_text('fixture')
        self.origin = fork_source.SOURCE+'.git'
        self.dirty = ''
        self.revision = 'a'*40
        def git(path, *args):
            self.assertEqual(path, self.fork)
            return {('rev-parse','--show-toplevel'):str(self.fork),
                    ('remote','get-url','origin'):self.origin,
                    ('status','--porcelain'):self.dirty,
                    ('rev-parse','HEAD'):self.revision}[args]
        guard = patch.object(fork_source,'git',side_effect=git)
        guard.start();self.addCleanup(guard.stop)

    def info(self):
        return {'Config':{'Labels':{'org.opencontainers.image.source':fork_source.SOURCE,
            'org.opencontainers.image.revision':self.revision,
            'io.megatron.decepticon.contract':fork_source.CONTRACT}}}

    def test_only_the_user_fork_is_accepted(self):
        self.assertEqual(fork_source.checkout(self.root)['path'],str(self.fork))
        self.origin='https://github.com/BitterSecurity/Decepticon.git'
        with self.assertRaisesRegex(RuntimeError,'refusing upstream fallback'):fork_source.checkout(self.root)

    def test_dirty_or_missing_integration_is_not_silently_used(self):
        self.dirty=' M changed.py'
        with self.assertRaisesRegex(RuntimeError,'Commit local'):fork_source.checkout(self.root)
        self.dirty=''
        (self.fork/'packages/decepticon/decepticon/integrations/megatron.py').unlink()
        with self.assertRaisesRegex(RuntimeError,'lacks the native'):fork_source.checkout(self.root)

    def test_current_image_matches_manifest_and_stale_images_fail(self):
        source=fork_source.checkout(self.root)
        jobs.atomic_json(self.root/'.local/decepticon-source.json',source)
        self.assertEqual(fork_source.verify_runtime(self.root,self.info()),source)
        bad=self.info();bad['Config']['Labels']['org.opencontainers.image.revision']='b'*40
        with self.assertRaisesRegex(RuntimeError,'not built from the current'):fork_source.verify_runtime(self.root,bad)
        self.revision='c'*40
        with self.assertRaisesRegex(RuntimeError,'revision changed'):fork_source.verify_runtime(self.root,self.info())

    def test_build_uses_fork_context_and_never_the_old_checkout(self):
        with patch.object(fork_source.subprocess,'run') as run, contextlib.redirect_stdout(io.StringIO()):
            fork_source.build(self.root,runtime_only=True)
        commands=[call.args[0] for call in run.call_args_list]
        self.assertEqual(commands[0][-1],str(self.fork))
        self.assertEqual(commands[1][-1],str(self.root/'deployment'))
        self.assertTrue(all('.local/upstream' not in ' '.join(command) for command in commands))
        self.assertEqual(json.loads((self.root/'.local/decepticon-source.json').read_text())['revision'],self.revision)
