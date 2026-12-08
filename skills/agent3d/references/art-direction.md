# Art direction for code-generated 3D

Code-generated assets look "programmer art" for four reasons: razor edges, no secondary detail, single flat material,
flat lighting. Each has a direct fix in this toolkit.

## 1. Model with the three detail levels (Forma)

- **Primary**: the silhouette. Get proportions from a real reference object and real units (`units("mm")`).
- **Secondary**: panel splits, chamfers, recesses, ribs, bosses, vents (`cut`, `bevel`, patterns with `at=[...]`).
- **Tertiary**: fasteners, labels, grilles, knurling. Small, repeated, cheap - and the thing that sells scale.
- **Bevel everything** that a real manufacturing process would round. Rule of thumb: 0.5-2 % of the part size.
  In Forma: `bevel(vertical, r)` / edge selectors; otherwise `look.apply --bevel 0.006`.
- Separate parts that are separate in reality (housing, lid, screws, lens) and **name them** so palettes work:
  role keywords -> `bolt screw nut rivet` fastener, `tire grip gasket seal foot` rubber, `glass lens window screen` glass,
  `light led lamp display` emissive, `trim frame rail bracket handle bezel` trim, `button knob cap badge` accent,
  `gear shaft pipe valve flange` mechanical. Anything else is body / secondary.
- Export assemblies with `scene=true` so every named part becomes its own glTF node.
- Run `qa.check` after composing parts; Forma's `critique=true` lint is a second opinion on craftsmanship.

## 2. Materials: palettes, not colours

`look.apply --palette <name>`:

| palette | reads as |
|---|---|
| industrial | safety-yellow painted machinery, dark steel trim, worn edges, rubber |
| scifi | white glossy panels, gunmetal structure, cyan emissive |
| product | anodized aluminium, soft-touch polymer, glass, one warm accent |
| toy | saturated glossy primaries |
| heritage | walnut, brass, leather, black enamel |
| clay | neutral form review |

Override: `--materials '{"body": {"preset": "painted_metal", "base_color": "#1f6feb"}, "bolt*": "chrome", "role:accent": "brass"}'`.
Every preset carries procedural detail (edge wear, cavity dirt, noise, brushed / grain / speckle / knurl patterns, bump)
that is baked into textures so it survives export to three.js and game engines.

## 3. Light like a photographer

| rig | when |
|---|---|
| studio | default review / portfolio, soft three-point on a grey sweep |
| product | e-commerce white, high key |
| dramatic | hero / key art, hard warm key + cool rim on a dark reflective floor |
| outdoor | physical sky + sun, vehicles and architecture |
| turntable | even light, shadow catcher, compositing |

Camera: 3/4 view (az 30-45), slightly below eye line for heroic objects (el 8-12), above for small products (el 18-30).
Prefer 70-85 mm for products. Leave breathing room (`framing` 1.15-1.3).

## 4. Check the picture, not the code

Always look at the render. Typical fixes:
- Looks plastic and cheap -> add bevel, raise `edge_wear` / `cavity_dirt` via `materials` detail overrides.
- Everything same value -> change `background` or rig; give the body and trim different roughness.
- Tiny in frame -> lower `framing`, check for stray far-away parts (qa.check will flag them as floating).
