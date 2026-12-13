import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent3d import core, mcp_server


class Contracts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def cli(self, *args, code=0):
        p = subprocess.run([ROOT / 'bin/a3d', *args], cwd=self.root, capture_output=True, text=True,
                           env={**os.environ, 'HOME': str(self.root), 'A3D_PYTHON': sys.executable}, timeout=45)
        result = json.loads(p.stdout)
        self.assertEqual(p.returncode, code, (result, p.stderr[-300:]))
        if code == 2:
            self.assertEqual(result['error']['code'], 'BAD_ARGS')
        return result

    def test_number_contract(self):
        for value in ('0.125', 0.125):
            self.assertEqual(core.coerce(core.P('n', 'float'), value), 0.125)
        self.cli('gen.primitive', '--shape', 'box', '--args-json', '{"metallic":true}', '--out', 'bad.glb', code=2)
        for typ, bad in [('floats', [True]), ('floats', '1,,2'), ('ints', [1.5]), ('float', 'NaN'),
                         ('int', float('inf')), ('ints', {}), ('str', []), ('bool', 'maybe')]:
            with self.subTest(typ=typ, value=bad), self.assertRaises(core.ToolError) as e:
                core.coerce(core.P('n', typ), bad)
            self.assertEqual(e.exception.code, 'BAD_ARGS')

    def test_path_contract(self):
        self.cli('gen.primitive', '--shape', 'box', '--out', '~/part.glb')
        part = self.root / 'part.glb'
        self.assertTrue(part.is_file())
        self.assertTrue(core.run('post.inspect', input=part)['ok'])
        for value in (False, 42, {}, [], '', 'a\0b', self.root):
            r = core.run('gen.primitive', shape='box', out=value)
            self.assertEqual(r['error']['code'], 'BAD_ARGS', r)

    def test_json_container(self):
        self.cli('gen.hardsurface', '--preset', 'gear', '--params', '[]', '--out', 'bad.glb', code=2)
        for name, args in [('gen.csg', dict(tree='null', out='unused.glb')),
                           ('gen.extrude', dict(polygon={}, out='unused.glb')),
                           ('pipe.run', dict(steps='{}')), ('tripo.plan', dict(input='a', params=[])),
                           ('gen.voxel', dict(tree={'r': float('nan')}, out='unused.glb'))]:
            self.assertEqual(core.run(name, **args)['error']['code'], 'BAD_ARGS', name)

    def test_json_files(self):
        (self.root/'input.json').write_text('{"shape":"box", "size":[1,2,3],"out":"box.glb"}')
        self.cli('gen.primitive', '--args-json', '@~/input.json')
        (self.root/'tree.json').write_text('{"prim":"box"}')
        self.cli('gen.csg', '--tree', '~/tree.json', '--out', 'other.glb')
        self.cli('gen.csg', '--tree', 'missing.json', '--out', 'other.glb', code=3)

    def test_mcp_and_empty_option(self):
        self.cli('sys.doctor', '--render-check=', code=2)
        server = mcp_server.Server(-1)
        for args in ([], False, {'section': {}}, None):
            r = server.call_tool({'name': 'look_library', 'arguments': args})
            self.assertTrue(r['isError'])
            self.assertEqual(r['structuredContent']['error']['code'], 'BAD_ARGS')

    def test_all_schemas(self):
        schemas = self.cli('schema', '--json')['tools']
        self.assertEqual(len(schemas), 51)
        self.assertEqual(schemas, mcp_server.tool_specs()[0])
        for spec in schemas:
            t = core.get_tool(spec['title'])
            s = spec['inputSchema']
            self.assertEqual(set(s['properties']), {p.name for p in t.params})
            self.assertEqual(set(s.get('required', [])), {p.name for p in t.params if p.required})
            for p in t.params:
                prop = s['properties'][p.name]
                self.assertIn('type', prop)
                if p.default is not None:
                    self.assertEqual(core.coerce(p, prop['default']), p.default)
                if p.type in ('floats', 'ints') and p.min is not None:
                    self.assertEqual(prop['items']['minimum'], p.min)


if __name__ == '__main__':
    unittest.main()
