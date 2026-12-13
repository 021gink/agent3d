"""Exercise the real GLB exporter as well as the bounded overlap reporter."""
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent3d.core import call

if __name__ == '__main__':
    start = time.perf_counter()
    with tempfile.TemporaryDirectory() as d:
        spec = {'objects': [{'source': {'kind': 'primitive', 'shape': 'box'},
                             'array': {'count': [5000,1,1], 'spacing': [0,0,0]}}]}
        s = call('gen.scene', spec=spec, out=Path(d)/'scene.glb')['stats']
        assert s['aabb_overlap_count'] == 12497500 and len(s['aabb_overlaps']) == 200
        assert s['unique_geometries'] == 1 and s['triangles'] == 60000
    print(f'5000 instances, 12497500 overlaps, 200 examples, {time.perf_counter()-start:.2f}s')
