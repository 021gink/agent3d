import math
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import trimesh

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent3d import core, gen_voxel as vox, meshio


class Voxel(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root, self.sphere = Path(td.name), {'op': 'sphere', 'r': 5}

    def test_preflight_before_io(self):
        leaf = {'op': 'mesh', 'path': 'not-found.stl'}
        bad = [({'op': 'union', 'children': [leaf]*256}, 'RESOURCE_LIMIT'),
               ({**leaf, 'units': 'unknown'}, 'BAD_ARGS'), ({**leaf, 'up': 'x'}, 'BAD_ARGS'),
               ({'op': 'beams', 'spheres': [[[0,0,1],-1]]}, 'BAD_ARGS'),
               ({'op': 'infill', 'cell': 1, 'wall': .2, 'child': self.sphere}, 'BAD_ARGS')]
        with patch.object(vox, '_session', side_effect=AssertionError):
            for tree, code in bad:
                r = core.run('gen.voxel', tree=tree, out=self.root/'x.glb')
                self.assertEqual(r['error']['code'], code, tree)
        m = trimesh.creation.box()
        m.faces = list(m.faces)*2
        with self.assertRaises(core.ToolError):
            vox._require_closed(m, 'overlaid')

    def test_shared_stl(self):
        path = self.root/'box.stl'
        trimesh.creation.box([6,6,6]).export(path)
        leaf = {'op': 'mesh', 'path': str(path), 'units': 'mm'}
        tree = {'op': 'union', 'children': [leaf, {**leaf, 'translate': [10,0,0]}]}
        with patch.object(meshio, 'load_mesh', wraps=meshio.load_mesh) as load:
            r = core.call('gen.voxel', tree=tree, out=self.root/'two.stl', out_units='mm')
            load.assert_called_once()
            self.assertEqual(r['stats']['components'], 2)

    def test_difference_order_and_volume(self):
        tree = {'op': 'subtract', 'children': [self.sphere, {'op': 'sphere', 'r': 2}]}
        r = core.call('gen.voxel', tree=tree, voxel_mm=.25, out=self.root/'hollow.glb')
        self.assertAlmostEqual(r['stats']['volume_mm3'], 4*math.pi*(125-8)/3, delta=8)
        self.assertFalse(isinstance(vox._Builder._children(None, tree, 0, 2), list))

    def test_concurrent_resolution(self):
        def build(job):
            i, pitch = job
            s = core.call('gen.voxel', tree=self.sphere, voxel_mm=pitch, out=self.root/f'{i}.glb')['stats']
            self.assertAlmostEqual(s['extents'][0], .01, delta=.0003)
            return s['raw_faces']
        with ThreadPoolExecutor(2) as pool:
            a, b, c, d = pool.map(build, enumerate((.5,.25,.5,.25)))
        self.assertEqual((a,b), (c,d))
        self.assertLess(a,b)

    def test_old_file_survives(self):
        out = self.root/'keep.stl'
        out.write_bytes(b'previous asset')
        mesh = trimesh.creation.box()
        mesh.update_faces(list(range(10)))
        with patch.object(vox, '_mesh_out', return_value=(mesh, 10)):
            result = core.run('gen.voxel', tree=self.sphere, out=out)
        self.assertEqual(result['error']['code'], 'PROCESSING_FAILED')
        self.assertEqual(out.read_bytes(), b'previous asset')


if __name__ == '__main__':
    unittest.main()
