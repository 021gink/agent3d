import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent3d import core, glbio, web


class Viewer(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.input = self.root/'齿轮 #50%+?.glb'
        shutil.copyfile(ROOT/'examples/geneva/build/geneva.glb', self.input)

    def test_embedded_only(self):
        doc, blob = glbio.read_glb(self.input)
        doc['images'] = [{'uri':'outside.png'}, {'uri':'other.jpg'}]
        glbio.write_glb(self.input, doc, blob)
        r = core.run('web.package', input=self.input, out_dir=self.root/'site', offline='false')
        self.assertEqual(r['error']['code'], 'INPUT_INVALID')
        self.assertGreaterEqual(len(r['error']['details']['problems']), 2)
        self.assertFalse((self.root/'site/index.html').exists())

    @unittest.skipUnless(web.three_dir(), 'Three.js required')
    def test_offline_files(self):
        site = self.root/'site'
        r = core.call('web.package', input=self.input, out_dir=site, offline='true')
        self.assertEqual(set(r['outputs']), {str(p) for p in site.rglob('*') if p.is_file()})
        self.assertIn('MIT License', (site/'three/LICENSE').read_text())
        self.assertNotIn('draco_encoder.js', str(r))
        self.assertIn('%2350%25%2B%3F.glb', (site/'index.html').read_text())

    def test_geneva_consistency(self):
        example = ROOT/'examples/geneva/web'
        self.assertEqual((Path(web.ASSETS)/'viewer.js').read_bytes(), (example/'viewer.js').read_bytes())
        self.assertFalse(list(example.rglob('draco_encoder.js')))
        self.assertTrue((example/'three/LICENSE').is_file())
        self.assertIn('tabindex="0"', (example/'index.html').read_text())

    @unittest.skipUnless(web.node_modules() and shutil.which('node'), 'Playwright required')
    def test_real_snapshots(self):
        out = self.root/'sheet.png'
        r = core.call('render.web', input=self.input, out=out, width=240, height=180, views=2, timeout_s=55)
        self.assertGreater(r['stats']['three']['triangles'], 0)
        with Image.open(out) as im:
            self.assertEqual(im.size, (480,180))
            a,b = np.hsplit(np.asarray(im)[20:].astype(float), 2)
            self.assertGreater(np.abs(a-b).mean(), 1)


if __name__ == '__main__':
    unittest.main()
