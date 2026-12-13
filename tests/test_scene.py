import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent3d import gen_scene, shapes, core


class Scene(unittest.TestCase):
    def test_draw_order(self):
        lo, hi = np.array([-3., -2.]), np.array([3., 2.])
        for dist in (0, .25, 3.):
            rng, ref = Mock(wraps=np.random.default_rng(25)), np.random.default_rng(25)
            out = gen_scene._poisson_xz(rng, 50, lo, hi, dist)
            pts = []
            for _ in range(1500):
                p = ref.uniform(lo, hi)
                if not pts or np.hypot(*(np.array(pts)-p).T).min() >= dist:
                    pts.append(p)
                if len(pts) == 50:
                    break
            np.testing.assert_array_equal(out, pts)
            self.assertEqual(rng.random(), ref.random())
            if not dist:
                rng.uniform.assert_called_once()

    def test_overlap_examples(self):
        nodes = [dict(node=str(i), bbox_min=[0]*3, bbox_max=[1]*3) for i in range(5000)]
        n, pairs = gen_scene._overlaps(nodes)
        self.assertEqual((n, len(pairs)), (12497500, 200))
        self.assertEqual(pairs[-1], ['0', '200'])

    def test_bounds(self):
        from itertools import product
        bounds = np.array([[-1, -2, -3], [4, 2, 6]])
        pts = np.array(list(product(*bounds.T)))
        mat = shapes.transform_matrix(dict(rotate=[17,32,100], scale=[1,2,3], translate=[3,2,1]))
        full = pts @ mat[:3, :3].T + mat[:3, 3]
        np.testing.assert_allclose(shapes.transform_bounds(bounds, mat), [full.min(0),full.max(0)])

    def test_bad_placements(self):
        source = {'kind': 'primitive', 'shape': 'box'}
        with tempfile.TemporaryDirectory() as d:
            bad = [{'source': source, 'array': {'count': x}} for x in ([1,2], [1.5,1,1], [1,-1,1])]
            bad += [{'scatter': {'source': source, **vals}} for vals in
                    ({'scale': [2,1]}, {'count': 0}, {'min_distance': -1}, {'area': [[0,1],[1,0]]})]
            for obj in bad:
                r = core.run('gen.scene', spec={'objects': [obj]}, out=Path(d)/'test.glb')
                self.assertEqual(r['error']['code'], 'BAD_ARGS', obj)


if __name__ == '__main__':
    unittest.main()
