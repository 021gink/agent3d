import ast
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import trimesh as tm
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent3d import blender, core, render

try:
    import pyrender
except Exception:
    pyrender = None


def blender_function(name, **scope):
    # Blender's entry point imports bpy and reads argv at module load time.
    tree = ast.parse((ROOT / 'agent3d/bpy_scripts/a3d_bpy.py').read_text())
    tree.body = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == name]
    exec(compile(tree, 'a3d_bpy.py', 'exec'), scope)
    return scope[name]


def gif_frames(path):
    durations = []
    with Image.open(path) as im:
        for i in range(im.n_frames):
            im.seek(i)
            durations.append(im.info['duration'])
    return durations


class Rendering(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        # Asymmetric part so every turntable frame differs.
        mesh = tm.util.concatenate([tm.creation.box([1, 0.6, 0.4]), tm.creation.box([0.3, 0.3, 0.3]).apply_translation([0.7, 0.3, 0])])
        self.asset = self.root/'part.glb'
        mesh.export(str(self.asset))

    def test_world_normals_non_uniform(self):
        box = tm.creation.box()
        T = np.diag([3.0, 1, 1, 1]) @ tm.transformations.rotation_matrix(0.6, [0, 1, 0])
        moved = box.copy().apply_transform(T)
        np.testing.assert_allclose(render.world_normals(box.face_normals, T), moved.face_normals, atol=1e-9)

    @unittest.skipUnless(pyrender, 'pyrender required')
    def test_two_view_atlases_and_shared_renderer(self):
        made = []
        real = pyrender.OffscreenRenderer
        with patch.object(pyrender, 'OffscreenRenderer', lambda *a, **k: made.append(a) or real(*a, **k)):
            render._RENDERERS.pop(97, None)
            for mode in ('color', 'clay', 'normals'):
                out = self.root/f'{mode}.png'
                r = core.call('render.preview', input=self.asset, out=out, views=2, size=97, mode=mode, smooth=True)
                self.assertEqual(r['stats']['views'], ['front', 'iso'])
                self.assertTrue(all(v > 0.05 for v in r['stats']['coverage'].values()), r)
                with Image.open(out) as im:
                    self.assertEqual(im.size, (194, 97 + 18))
        self.assertEqual(made, [(97, 97)])
        with Image.open(self.root/'normals.png') as im:
            front = np.asarray(im.convert('RGB'))[48, 40].astype(int)
        self.assertGreater(front[2], front[0] + 20)  # +Z faces the front camera
        np.testing.assert_allclose(front[0], front[1], atol=3)

    @unittest.skipUnless(pyrender and shutil.which('ffprobe'), 'pyrender and ffmpeg required')
    def test_odd_mp4_frames(self):
        out = self.root/'tt.mp4'
        core.call('render.turntable', input=self.asset, out=out, frames=6, size=161, fps=24)
        probe = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-show_entries',
                                           'stream=width,height,nb_read_frames', '-of', 'json', str(out)],
                                          capture_output=True, text=True, check=True).stdout)['streams'][0]
        self.assertEqual((probe['width'], probe['height'], int(probe['nb_read_frames'])), (162, 162, 6))

    @unittest.skipUnless(pyrender, 'pyrender required')
    def test_gif_timing_and_streamed_frames(self):
        out = self.root/'tt.gif'
        kept = []
        real = render._render_views
        with patch.object(render, '_render_views', lambda *a, **k: kept.append(real(*a, **k)[0]) or kept[-1]):
            core.call('render.turntable', input=self.asset, out=out, frames=24, size=64, fps=24)
        self.assertTrue(all(color is None for _, color, _, _ in kept[0]))
        self.assertEqual(render.gif_durations(24, 24).count(50), 4)
        durations = gif_frames(out)
        self.assertEqual((len(durations), sum(durations)), (24, 1000))

    @unittest.skipUnless(blender.find_blender(), 'Blender required')
    def test_parented_turntable_and_alpha(self):
        scene = tm.Scene()
        scene.add_geometry(tm.load(str(self.asset), force='mesh'), node_name='part', geom_name='part', parent_node_name='model')
        scene.graph.update(frame_to='model', frame_from=scene.graph.base_frame, matrix=np.eye(4))
        nested = self.root/'nested.glb'
        scene.export(str(nested))
        out = self.root/'studio.gif'
        r = core.call('render.studio', input=nested, out=out, mode='clay', width=64, height=64, samples=4, frames=4, fps=4)
        self.assertEqual(r['stats']['frames'], 4)
        self.assertEqual(gif_frames(out), [250] * 4)
        still = self.root/'alpha.png'
        core.call('render.studio', input=self.asset, out=still, mode='clay', width=64, height=64, samples=4, transparent=True,
                  ground='none')
        with Image.open(still) as im:
            self.assertEqual(im.mode, 'RGBA')
            self.assertEqual(im.getpixel((0, 0))[3], 0)
    def test_sky_enum_compatibility(self):
        configure = blender_function('select_sky')
        for values, want in [(['NISHITA'], 'NISHITA'), (['MULTIPLE_SCATTERING'], 'MULTIPLE_SCATTERING'),
                             (['NISHITA', 'MULTIPLE_SCATTERING'], 'NISHITA'), (['OTHER'], 'OTHER')]:
            sky = SimpleNamespace(sky_type='OTHER', bl_rna=SimpleNamespace(properties={
                'sky_type': SimpleNamespace(enum_items=dict.fromkeys(values))}))
            configure(sky)
            self.assertEqual(sky.sky_type, want)


if __name__ == '__main__':
    unittest.main()
