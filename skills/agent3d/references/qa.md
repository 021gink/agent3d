# qa.check

Physical plausibility is the main failure mode of code-generated 3D (3DCodeBench): parts that float, do not touch,
or are misaligned. `qa.check` measures these directly.

```bash
bin/a3d qa.check --input chair.glb --symmetry x --expect_extents 0.5,0.9,0.55 --tri_budget 200000 --require_uv true
```

`stats.passed` (bool), `stats.score` (0-100), `stats.checks` (per check), `stats.hints` (what to change).

| check | failure means | fix |
|---|---|---|
| no_floating_parts | a cluster touches neither the assembly nor the ground; `floating[].lift_m` is the gap | translate down by `lift_m`, or add the missing support (leg, bracket) |
| single_assembly | with `ground=false`, the model splits into several contact clusters | close the gaps; `cluster_members` lists the groups |
| no_penetration | watertight parts overlap more than `max_penetration` of the smaller volume | offset them, or union them into one part if they are one piece |
| stable | centre of mass outside the ground-contact support polygon | widen the base, lower heavy parts, add feet; see `stability.com` |
| symmetric | P90 mirrored point-to-triangle distance >= 1 % of the bounding-box diagonal about x or z | align the two sides about the bounding-box midpoint |
| degenerate_faces | unique geometry has more than `max_degenerate_faces` triangles below 1e-14 square metres (default 0) | remove degenerate faces with `post.repair` |
| closed_parts | `strict=true` requires each part to be closed with consistent winding | use `post.watertight` |
| real_world_size | extents differ from `expect_extents` by more than `extents_tol` | wrong units: `post.normalize --input_units mm` |
| tri_budget | too many triangles | `post.decimate --target_faces N` |
| manifold_edges | non-manifold edges | `post.repair` / `post.watertight` |
| has_uv / has_materials | not engine-ready | `look.apply` |

Contact tolerance is `tol x bbox diagonal` (default 0.3 %). Increase `tol` for loose assemblies, decrease it for precision parts.
Pieces fully enclosed in another watertight part count as attached (`nested`) but their overlap still counts toward `no_penetration`.
`triangles` counts every rendered instance before component splitting: four shared boxes cost 48 triangles, not 12.
`unique_triangles`, `instances`, `unique_geometries` and `parts` distinguish storage from rendering and connectivity.
Use non-negative expected extents. A job is capped at 1,000,000 points including sampled vertices; reduce `samples` for large assemblies.
`fail=true` returns `INPUT_INVALID` on failed checks; `strict=true` also requires closed parts. Either mode writes `report` before returning the error.
