import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent3d import core, img2d, video


class Media(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.image = self.root/'image.png'
        im = Image.new('RGBA', (101, 35))
        draw = ImageDraw.Draw(im)
        draw.rectangle((20,5,65,30), fill='red')
        draw.rectangle((90,8,94,12), fill='red')
        im.save(self.image)

    def test_kept_contour_scale(self):
        s = core.call('img.silhouette', input=self.image, out=self.root/'x.glb', min_area_px=30, width=.42)['stats']
        self.assertEqual(s['contours'], 1)
        self.assertEqual(s['extents'][0], .42)
        self.assertEqual(s['bbox_min'][0], -.21)

    def test_relief_aspect(self):
        with patch.object(img2d, 'estimate_depth', return_value=np.ones((35,101))):
            s = core.call('img.relief', input=self.image, grid=20, width=.101, out=self.root/'r.glb')['stats']
        self.assertEqual(s['extents'][1], .035)
        self.assertTrue(s['watertight'])

    def test_directed_boundary(self):
        rng = np.random.default_rng(112)
        for k in range(47):
            cell = rng.random((k%8+1, k%13+1)) > .4
            edges = Counter()
            stride = cell.shape[1]+1
            for row, col in zip(*np.nonzero(cell)):
                a = row*stride + col
                for tri in [(a,a+stride,a+1), (a+1,a+stride,a+stride+1)]:
                    for i, j in zip(tri, tri[1:]+tri[:1]):
                        edges[(i,j)] += 1
            expected = sorted(e for e in edges if not edges[e[::-1]])
            self.assertEqual(sorted(map(tuple, img2d._boundary_edges(cell))), expected)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'ffmpeg required')
    def test_low_fps_real_mp4(self):
        mp4 = self.root/'slow.mp4'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=160x128:rate=1:duration=4',
                        '-vf', 'setpts=PTS+2*gte(N\\,2)',                         '-fps_mode','vfr','-c:v','libx264','-bf','0',str(mp4)], check=True)
        probe = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'frame=pts_time',
                                         '-of', 'json', str(mp4)])
        source = [float(f['pts_time']) for f in json.loads(probe)['frames']]
        self.assertGreaterEqual(len(source), 3)
        self.assertGreater(max(np.diff(source)), 1)
        old = self.root/'frame_notes.jpg'
        old.write_bytes(b'notes')
        r = core.call('video.frames', input=mp4, out_dir=self.root, count=20)
        doc = json.loads(Path(r['outputs'][-1]).read_text())
        self.assertEqual([v['t_s'] for v in doc['frames']], source)
        self.assertEqual(old.read_bytes(), b'notes')

    def test_time_windows(self):
        self.assertEqual(video._pick_frames([0,.1,.15,.2,3.2],[1,2,3,4,1],2,4), [3,4])

    def test_sfm_workspace(self):
        seen = []
        def fake(inp, work, *args):
            seen.append(work)
            raise core.ToolError('PROCESSING_FAILED', 'interrupted')
        marker = self.root/'database.db'
        marker.write_bytes(b'prior')
        with patch.object(video, '_reconstruct', side_effect=fake):
            for _ in range(2):
                result = core.run('video.sfm', input=str(self.root), out_dir=self.root)
                self.assertEqual(result['error']['code'], 'PROCESSING_FAILED')
        self.assertNotEqual(*seen)
        self.assertTrue(all(not Path(p).exists() for p in seen))
        self.assertEqual(marker.read_bytes(), b'prior')


if __name__ == '__main__':
    unittest.main()
