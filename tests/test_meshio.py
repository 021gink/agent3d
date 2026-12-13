import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np
import trimesh as tm

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent3d import meshio, core, cli, post


class MeshIO(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.box = tm.creation.box()

    def test_read_formats(self):
        for ext in ('stl', 'obj', 'ply', 'glb', '3mf', 'dae'):
            with self.subTest(ext=ext):
                path = self.root/('box.'+ext)
                self.box.export(str(path))
                m = meshio.load_mesh(str(path))
                self.assertEqual(len(m.faces), 12)
                if ext == 'stl':
                    self.assertEqual(len(m.vertices), 8)
                    self.assertTrue(m.is_volume)
        self.assertEqual(len(core.list_tools()), 51)

    def test_seams(self):
        split = self.box.copy()
        split.unmerge_vertices()
        before = split.vertices.copy()
        self.assertAlmostEqual(meshio.to_manifold(split).volume(), 1)
        np.testing.assert_array_equal(before, split.vertices)
        self.assertFalse(split.is_watertight)

    def test_cloud_instances(self):
        cloud = tm.PointCloud([[0,0,0],[0,1,0]], colors=[[10,20,30],[40,50,60]])
        scene = tm.Scene()
        for x in (1, 2):
            scene.add_geometry(cloud.copy(), transform=tm.transformations.translation_matrix([x,0,0]))
        for ext in ('ply', 'glb'):
            dst = str(self.root/('cloud.'+ext))
            meshio.save(scene, dst)
            pts, colors = meshio.load_points(dst)
            self.assertEqual(sorted(pts[:,0]), [1,1,2,2])
            self.assertEqual(sorted(colors[:,0]), [10,10,40,40])
            self.assertEqual(core.call('post.inspect', input=dst)['stats']['bbox_max'], [2,1,0])

    def test_small_volume(self):
        self.box.apply_scale(.001)
        path = self.root/'mm.glb'
        self.box.export(path)
        s = core.call('post.inspect', input=path)['stats']
        self.assertAlmostEqual(s['volume_mm3'], 1, places=5)
        self.assertGreater(s['volume'], 0)
        self.assertAlmostEqual(core.call('post.inspect', input=path, input_units='mm')['stats']['volume_mm3'], 1e-9, places=13)

    def test_axes(self):
        for axis in ('x', 'y', 'z', '-x', '-y', '-z'):
            args = cli.parse_args('post.normalize', ['--input-up', axis])
            vec = np.eye(3)['xyz'.index(axis[-1])] * (-1 if axis.startswith('-') else 1)
            np.testing.assert_equal(post.UP_TO_Y[args['input_up']] @ vec, [0,1,0])
        path = self.root/'box.stl'
        tm.creation.box([2,3,4]).export(path)
        out = self.root/'box.ply'
        core.call('post.normalize', input=path, out=out, input_up='-x', output_up='z')
        np.testing.assert_allclose(meshio.load_mesh(str(out)).extents, [3,4,2])

    def test_atomic_threads(self):
        path = str(self.root/'data.bin')
        values = [bytes([i])*50000 for i in range(40)]
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda b: core.write_atomic(path, b), values))
        self.assertIn(Path(path).read_bytes(), values)
        self.assertEqual(len(list(self.root.iterdir())), 1)

    def test_single_read_and_cache(self):
        src = self.root/'box.glb'
        self.box.export(src)
        with patch.object(meshio, 'load_any', wraps=meshio.load_any) as load:
            core.call('post.inspect', input=src)
            load.assert_called_once()
        cached = self.box.edges_unique_inverse
        with patch.object(np, 'unique', side_effect=AssertionError):
            self.assertEqual(meshio.edges_info(self.box), (0,0))
        self.assertIs(cached, self.box.edges_unique_inverse)

    def test_empty_and_downsampled(self):
        with self.assertRaises(core.ToolError):
            meshio.save(tm.Trimesh(), self.root/'empty.stl')
        pts = self.root/'pts.ply'
        tm.PointCloud(np.random.default_rng(123).random((150,3))).export(str(pts))
        r = core.run('post.pc2mesh', input=pts, out=self.root/'out.ply', voxel_downsample=10)
        self.assertEqual(r['error']['code'], 'INPUT_INVALID')

    def test_topology_processing(self):
        src = self.root/'in.stl'
        sphere = tm.creation.icosphere(subdivisions=2)
        sphere.export(src)
        dst = self.root/'out.stl'
        core.call('post.decimate', input=src, out=dst, ratio=.5)
        self.assertTrue(meshio.load_mesh(str(dst)).is_watertight)
        sphere.update_faces(np.arange(len(sphere.faces)-1))
        sphere.export(src)
        for name, options in [('post.repair', {}), ('post.watertight', {'method': 'fill'})]:
            core.call(name, input=src, out=dst, **options)
            self.assertTrue(meshio.load_mesh(str(dst)).is_watertight)


if __name__ == '__main__':
    unittest.main()
