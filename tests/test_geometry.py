import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent3d import core, gen_forma, gen_hardsurface as hard, looks, shapes


class Geometry(unittest.TestCase):
    def test_antiparallel(self):
        for eps in (0, 1e-14, 1e-9, 1e-5, .01):
            d = np.array([eps, -eps, -1.])
            m = shapes.align_z_to(d)
            np.testing.assert_allclose(m[:, 2], d/np.linalg.norm(d), atol=1e-15)
            np.testing.assert_allclose(m.T @ m, np.eye(3), atol=1e-14)
            self.assertAlmostEqual(np.linalg.det(m), 1)
        with self.assertRaises(core.ToolError):
            shapes.align_z_to(np.zeros(3))

    def test_grid_nested_and_watertight(self):
        for x, expected in ((.3, 30), (.299, 20), (1, 100)):
            _, result = hard.build('greeble', {'size': {'x': x}, 'count': '101'})
            self.assertEqual(result['greebles'], expected)
        for name in shapes.PRIMITIVES:
            with self.subTest(name=name):
                self.assertTrue(shapes.to_trimesh(shapes.primitive(name)).is_watertight)
        for name in hard.BUILDERS:
            with self.subTest(name=name):
                self.assertTrue(shapes.to_trimesh(hard.build(name, {})[0]).is_watertight)
        for args in ({'teeth': 8.1}, {'bore': True}, {'pressure_angle': 90}):
            with self.assertRaises(core.ToolError):
                hard.build('gear', args)

    def test_rings(self):
        ring = [[0, 0], [3, 0], [3, 3], [0, 3]]
        self.assertAlmostEqual(shapes.polygon_cs(ring, [[[1, 1], [2, 1], [1, 2]]]).area(), 8.5)
        for hole in ([[4, 4], [5, 4], [4, 5]], [[1, 1], [2, 2], [2, 1], [1, 2]], [[0], [1, 1], [1, 2]]):
            with self.assertRaises(core.ToolError):
                shapes.polygon_cs(ring, [hole])

    def test_color(self):
        color = looks.resolve_material('#80808080')['base_color']
        mat = shapes.material(shapes.to_trimesh(shapes.primitive('box')), color).visual.material
        np.testing.assert_allclose(mat.baseColorFactor, [55, 55, 55, 128], atol=1)
        self.assertEqual(mat.alphaMode, 'BLEND')
        for bad in ({'roughness': 'nan'}, {'detail': []}, {'base_color': []}):
            with self.assertRaises(core.ToolError):
                looks.resolve_material(bad)

    @unittest.skipUnless(gen_forma.find_forma(), 'Forma required')
    def test_relative_executable_and_mm(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, A3D_FORMA=os.path.relpath(gen_forma.find_forma())):
            preview = Path(d)/'preview.png'
            result = core.call('gen.forma', script='part = box(80,40,8)', unit='mm', out=Path(d)/'test.glb', render=preview)
            np.testing.assert_allclose(sorted(result['stats']['mesh']['extents']), [.008, .04, .08], rtol=1e-5)
            with Image.open(preview) as im:
                self.assertGreater(np.asarray(im).std(), 1)


if __name__ == '__main__':
    unittest.main()
