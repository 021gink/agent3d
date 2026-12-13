import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent3d.core import run


class Pipeline(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.make = {'id': 'make', 'tool': 'gen.primitive', 'args': {'shape': 'box', 'out': 'box.glb'}}

    def test_preflight(self):
        wd = self.base / 'work'
        for step in [{'tool': 'bad'}, {'tool': 'post.inspect'}, self.make, {'tool': 'pipe.run'},
                     {'tool': 'gen.primitive', 'args': {'shape': 'bad', 'out': 'x.glb'}},
                     {'tool': 'post.inspect', 'args': {'input': '${step1.outputs.0}'}},
                     {'tool': 'ship.bundle', 'args': {'files': ['${next.outputs.0}'], 'out_dir': 'release'}}]:
            r = run('pipe.run', steps=[self.make, step], workdir=wd)
            self.assertEqual(r['error']['code'], 'BAD_ARGS', r)
            self.assertFalse(wd.exists())

    def test_file_origin(self):
        (self.base / 'tree.json').write_text('{"prim":"box"}')
        recipe = self.base / 'steps.json'
        recipe.write_text(json.dumps([{'tool': 'gen.csg', 'args': {'tree': '@tree.json', 'out': 'part.glb'}},
                                      {'tool': 'post.inspect', 'args': {'input': 'part.glb'}},
                                      {'tool': 'ship.bundle', 'args': {'files': ['part.glb'], 'out_dir': 'pack'}}]))
        r = run('pipe.run', steps='@'+str(recipe), workdir='build')
        self.assertTrue(r['ok'], r)
        self.assertTrue((self.base / 'build/pack/part.glb').exists())

    def test_execution_errors(self):
        steps = [{'tool': 'post.inspect', 'id': 'missing', 'args': {'input': 'none.glb'}},
                 {'tool': 'post.inspect', 'id': 'dependent', 'args': {'input': '${prev.outputs.0}'}}, self.make]
        r = run('pipe.run', steps=steps, workdir=self.base)
        self.assertEqual(r['error']['details']['failed_steps'], ['missing'])
        r = run('pipe.run', steps=steps, workdir=self.base, continue_on_error=True)
        self.assertEqual(r['stats']['failed_steps'], ['missing', 'dependent'])
        self.assertEqual(r['stats']['ok_steps'], 1)

    def test_fast_probe(self):
        with patch('agent3d.doctor._osmesa_ok', side_effect=AssertionError):
            r = run('sys.doctor', fast=True)
        self.assertTrue(r['ok'], r)
        self.assertIsNone(r['stats']['capabilities']['osmesa'])
        self.assertIsNone(r['stats']['tools_ready']['gen.primitive'])
        self.assertEqual(len(r['stats']['tools_ready']), 51)


if __name__ == '__main__':
    unittest.main()
