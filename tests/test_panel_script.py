"""Catch syntax regressions in the HTML's rendered script when Node is present."""
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import panel


class PanelScriptTests(unittest.TestCase):
    def test_rendered_javascript_compiles(self):
        node=shutil.which('node')
        if not node:self.skipTest('Node is optional; JavaScript syntax check unavailable')
        script=panel.PAGE.split('<script>',1)[1].split('</script>',1)[0]
        result=subprocess.run([node,'--check'],input=script,text=True,capture_output=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
