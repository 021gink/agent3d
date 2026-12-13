import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import trimesh as tm

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent3d import blender, core, glbio, looks

HAS_BLENDER = bool(blender.find_blender())
COLORS = {'left': '#c81e1e', 'right': '#1e64c8'}


def instanced(path):
    """Two nodes sharing one textured cube mesh."""
    box = tm.creation.box()
    box.visual = tm.visual.TextureVisuals(uv=np.random.default_rng(1).random((len(box.vertices), 2)))
    scene = tm.Scene()
    scene.add_geometry(box, geom_name='cube', node_name='left', transform=tm.transformations.translation_matrix([-2, 0, 0]))
    scene.graph.update(frame_to='right', frame_from=scene.graph.base_frame, geometry='cube',
                       matrix=tm.transformations.translation_matrix([2, 0, 0]))
    scene.export(str(path))
    return {n: scene.graph[n][0] for n in COLORS}


def readback(path):
    scene = tm.load(str(path), force='scene')
    out = {}
    for node in scene.graph.nodes_geometry:
        T, g = scene.graph[node]
        mesh = scene.geometry[g]
        uv = getattr(mesh.visual, 'uv', None)
        out[str(node)] = (T, np.asarray(mesh.visual.material.baseColorFactor[:3]), None if uv is None or len(uv) != len(mesh.vertices) else uv)
    return out


class Materials(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.src = self.root/'pair.glb'
        self.transforms = instanced(self.src)

    def check_instances(self, out):
        got = readback(out)
        self.assertEqual(set(got), set(COLORS))
        colors = []
        for name, (T, rgb, uv) in got.items():
            np.testing.assert_allclose(T, self.transforms[name], atol=1e-5)
            self.assertIsNotNone(uv, name)
            colors.append(rgb)
        self.assertGreater(np.abs(colors[0] - colors[1]).max(), 0.2)

    def test_trimesh_instances(self):
        out = self.root/'trimesh.glb'
        core.call('look.apply', input=self.src, out=out, palette='none', materials=COLORS, backend='trimesh')
        self.check_instances(out)

    @unittest.skipUnless(HAS_BLENDER, 'Blender required')
    def test_blender_instances_draco_and_names(self):
        out, tex = self.root/'blender.glb', self.root/'maps'
        core.call('look.apply', input=self.src, out=out, palette='none', materials=COLORS, backend='blender', bake=False)
        self.check_instances(out)
        (tex/'stale.png').parent.mkdir()
        (tex/'stale.png').write_bytes(b'old')
        r = core.call('look.apply', input=self.src, out=self.root/'baked.glb', palette='none', materials=COLORS,
                      backend='blender', bake=True, bake_size=128, textures_dir=tex)
        files = sorted(p.name for p in tex.iterdir() if p.name != 'stale.png')
        self.assertNotIn(str(tex/'stale.png'), r['outputs'])
        self.assertEqual(sorted(Path(p).name for p in r['outputs'][1:]), files)
        self.assertTrue(files and all(f[:5] in ('0000_', '0001_') for f in files))
        r = core.call('look.apply', input=self.src, out=self.root/'draco.glb', palette='none', materials=COLORS,
                      backend='blender', bake=False, draco=True)
        self.assertEqual(r['stats']['triangles'], 24)
        self.assertIn('KHR_draco_mesh_compression', glbio.read_glb(self.root/'draco.glb')[0].get('extensionsUsed', []))

    def test_every_preset(self):
        for name in looks.MATERIALS:
            self.assertIn('base_color', looks.resolve_material(name))
        self.assertEqual(len(looks.MATERIALS), 31)

    def test_assignment_priority(self):
        t = looks.assign(['bolt_a', 'bolt_b', 'body'], 'industrial',
                         {'*': 'rubber', 'bolt*': 'chrome', 'bolt_b': 'gold', 'role:body': 'ceramic_glazed'})
        self.assertEqual([t[n]['preset'] for n in ('bolt_a', 'bolt_b', 'body')], ['chrome', 'gold', 'ceramic_glazed'])
        self.assertEqual(looks.assign(['x'], None, {'*': 'rubber'})['x']['preset'], 'rubber')
        self.assertEqual(looks.assign(['geometry_0'], 'industrial', None, hint='bolt')['geometry_0']['role'],
                         looks.role_for('bolt'))
        with self.assertRaises(core.ToolError):
            looks.resolve_material({'preset': 'rubber', 'detail': {'pattern': 'zigzag'}})

    @unittest.skipUnless(HAS_BLENDER, 'Blender required')
    def test_bevel_instances_closed(self):
        out = self.root/'bevel.glb'
        r = core.call('post.bevel', input=self.src, out=out, width=0.05, segments=2)
        self.assertTrue(r['stats']['watertight'], r)
        scene = tm.load(str(out), force='scene')
        self.assertEqual(len(scene.graph.nodes_geometry), 2)
        for node in scene.graph.nodes_geometry:
            mesh = scene.geometry[scene.graph[node][1]].copy()
            mesh.merge_vertices(merge_tex=True, merge_norm=True)
            self.assertTrue(mesh.is_watertight)


if __name__ == '__main__':
    unittest.main()
