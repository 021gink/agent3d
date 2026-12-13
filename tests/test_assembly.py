import json
from pathlib import Path
import sys
import tempfile
import unittest
import trimesh as tm

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent3d import core


class Assembly(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.file = Path(td.name)/'assembly.glb'

    def check(self, model, **options):
        model.export(self.file)
        return core.run('qa.check', input=self.file, samples=200, **options)

    def instances(self, number):
        scene = tm.Scene()
        scene.add_geometry(tm.creation.box(), node_name='box', geom_name='cube')
        for i in range(1, number):
            scene.graph.update(frame_to=str(i), geometry='cube', matrix=tm.transformations.translation_matrix([i*2,0,0]))
        return scene

    def test_instance_budget(self):
        s = self.check(self.instances(4), tri_budget=47)['stats']
        self.assertEqual((s['instances'], s['triangles'], s['unique_triangles']), (4,48,12))
        self.assertFalse(s['checks']['tri_budget'])
        self.assertTrue(self.check(self.instances(4), tri_budget=48)['stats']['checks']['tri_budget'])

    def test_split_not_an_instance(self):
        boxes = tm.util.concatenate([tm.creation.box(), tm.creation.box().apply_translation([2,0,0])])
        s = self.check(boxes)['stats']
        self.assertEqual((s['parts'], s['instances'], s['triangles']), (2,1,24))

    def test_strict_report(self):
        report = self.file.with_suffix('.json')
        r = self.check(tm.creation.box(), tri_budget=11, report=report, fail=True)
        self.assertEqual(r['error']['code'], 'INPUT_INVALID')
        self.assertEqual(json.loads(report.read_text()), r['error']['details'])
        opened = tm.creation.box()
        opened.update_faces(list(range(10)))
        self.assertFalse(self.check(opened, strict=True)['error']['details']['checks']['closed_parts'])

    def test_containment(self):
        s = self.check(tm.Scene({'outer': tm.creation.box([4,4,4]), 'inner': tm.creation.box()}))['stats']
        self.assertTrue(s['nested'])
        self.assertEqual(s['penetrations'][0]['overlap_ratio'], 1)
        self.assertFalse(s['passed'])

    def test_surface_mirror(self):
        cube = self.check(tm.creation.box(), symmetry='z')['stats']['symmetry']
        self.assertEqual(cube['p90_error_rel'], 0)
        cone = self.check(tm.creation.cone(radius=.5, height=1), symmetry='z')['stats']['symmetry']
        self.assertFalse(cone['symmetric'])
        self.assertGreater(cone['p90_error_rel'], .18)
        self.assertLess(cone['p90_error_rel'], .30)

    def test_degenerate_gate(self):
        mesh = tm.creation.box()
        mesh.faces = [*mesh.faces, [0,0,1]]
        r = self.check(mesh, split_components=False)
        self.assertFalse(r['stats']['checks']['degenerate_faces'])
        r = self.check(mesh, split_components=False, max_degenerate_faces=1)
        self.assertTrue(r['stats']['checks']['degenerate_faces'])

    def test_sampling_and_size_limits(self):
        r = self.check(tm.creation.box(), expect_extents=[1,1,-1])
        self.assertEqual(r['error']['code'], 'BAD_ARGS')
        self.instances(51).export(self.file)
        r = core.run('qa.check', input=self.file, samples=20000)
        self.assertEqual(r['error']['code'], 'RESOURCE_LIMIT')

    def test_part_limit(self):
        r = self.check(self.instances(3), max_parts=2)
        self.assertEqual(r['error']['code'], 'RESOURCE_LIMIT')


if __name__ == '__main__':
    unittest.main()
