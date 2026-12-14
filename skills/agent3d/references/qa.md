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


## GLB structural checks

The GLB reader validates the container header and each chunk boundary without loading the file as one contiguous byte
string. JSON-only XR annotation retains the BIN payload and unknown chunks byte-for-byte. Structural inspection also
checks buffer / accessor ranges (including sparse indices), node hierarchy cycles, finite affine transforms, and skin /
animation references. Interleaved float attributes are returned as zero-copy, read-only NumPy views. These checks are
structural; they do not replace the Khronos glTF Validator or a visual inspection in the target runtime.

## XR delivery bounds and visibility

`xr.check` and `xr.usdz` exclude hidden nodes from geometry, scale and triangle budgets by default. Visibility applies
through the hierarchy: a hidden parent hides its descendants. For glTF 2.0, `KHR_node_visibility.visible=false` is
recognized; the promoted core `visible` property is also honored, with the extension value taking precedence when both
are present. Pass `include_hidden=true` only when hidden geometry is intentionally part of the delivery scope.

Duplicate node names can be addressed by name (all matching nodes) or by `#<index>` (one node). Warnings enumerate
matched indices and XR trait summaries disambiguate duplicate labels as `name#index`. Invalid non-object `extras` or
`extras.xr` are rejected rather than overwritten.

KTX2 image budgets use `pixelWidth` / `pixelHeight` from the KTX2 fixed header, not a compressed-file byte estimate.
For `KHR_mesh_quantization`, POSITION bounds are decoded using the accessor's integer normalization rules before node
transforms are applied. Bounds are cached per shared mesh; the scene summary computes world matrices once and applies an
affine center/half-extents AABB transform equivalent to transforming all eight corners.

## three-live delivery validation

`live.compile` and `xr.usdz` stage each conversion in a unique temporary directory. Existing outputs are replaced only
after GLB structure checks or strict USDZ validation passes. USDZ checks require a USD root layer as the first entry,
`ZIP_STORED` payloads, 64-byte-aligned local file-data offsets, unique entry names and CRC verification. `live.render`
decodes the PNG or every GIF frame before publishing; `live.validate` / `live.sim` JSON reports are written through
unique staged files to avoid partial reads and same-process concurrent-call collisions.


## Release bundle integrity

`ship.check` and `ship.bundle` share the same GLB delivery gate. `ship.bundle --require_traits true` additionally requires
at least one node with `extras.xr` in every bundled GLB. Bundle entries are flat, unique filenames; `manifest.json`
entries must be unique and match the actual delivered byte count and SHA-256. Symlinks, malformed manifest entries and
unregistered files are rejected. New files are copied and verified in a unique staging directory before the bundle
directory is replaced; the old bundle is retained until commit succeeds and restored when publication fails.


## Tripo task journal and paid-submit recovery

Tripo generation reserves its output directory before the paid submit. The exclusive lock plus `tripo_task.json`
prevents concurrent or repeated billing against the same directory. The journal is schema-versioned, tied to its
canonical `out_dir`, and stores primary / source / chain task IDs and all returned local artifact paths. Corrupt JSON,
non-object roots, malformed IDs and output-directory mismatches fail closed. Multi-candidate GLBs are all inspected;
one malformed candidate does not erase the rest of the result list.

`--max_credits` must have a complete quote. Generation-only estimates are insufficient when later processing steps
are unpriced. If a request may have been accepted but the CLI response is lost, `submission_unknown` retains the lock;
operators must reconcile Tripo task history before recovering the task ID or attempting another paid run.
