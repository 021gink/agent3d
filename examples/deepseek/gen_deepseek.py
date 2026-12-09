"""Generate Forma-Pipe scripts that visualise DeepSeek-V3 inference as a 3D token-flow model.

Structure follows the published DeepSeek-V3 config, so the picture is a schematic of the real
architecture rather than a decorative tower:

  * 61 transformer layers, token travels up the residual stream (central column)
  * layers 0-2 use a dense FFN (intermediate 18432)  -> one solid slab per layer
  * layers 3-60 use DeepSeekMoE                       -> 256 routed experts + 1 shared expert
  * per MoE layer a token activates top-8 routed experts out of 256, drawn from 4 of the
    8 expert groups (n_expert_groups=8, topk_group=4)
  * the shared expert is always active, so it is a collar wrapped around the residual stream

Output is plain .forma text; run it with `a3d gen.forma`.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random

# ---- DeepSeek-V3 config (see config.json of the released weights) -------------------------------
LAYERS = 61            # n_layers
DENSE_LAYERS = 3       # first 3 layers keep a dense FFN, the remaining 58 are DeepSeekMoE
ROUTED_EXPERTS = 256   # n_routed_experts
SHARED_EXPERTS = 1     # n_shared_experts
TOP_K = 8              # num_experts_per_tok
EXPERT_GROUPS = 8      # n_expert_groups
TOPK_GROUP = 4         # topk_group
GROUP_SIZE = ROUTED_EXPERTS // EXPERT_GROUPS

# ---- schematic geometry (mm) -------------------------------------------------------------------
R = 100.0              # radius of the routed-expert ring
PITCH = 8.0            # vertical distance between layers
EXP_W = 1.15           # unlit expert pillar footprint (thin enough to see the stream through the wall)
EXP_H = 6.0            # unlit expert pillar height
LIT_W = 2.4            # activated expert footprint (slightly larger so it swallows the base pillar)
LIT_H = 7.8
# magnified view: lit experts are pushed out of the wall and made taller so they are not buried in it,
# and the dense/shared parts are halved in height so the residual stream shows between them
LIT_W_D, LIT_H_D, LIT_OUT_D = 4.0, 11.0, 5.0
DENSE_H_D, SHARED_H_D, STREAM_R_D = 3.0, 3.0, 9.0
DENSE_W = 4.0
DENSE_RINGS = ((38.0, 36), (58.0, 54), (78.0, 72))  # (radius, pillar count) per dense layer
STREAM_R = 6.0         # residual stream radius
SHARED_RO, SHARED_RI = 15.0, 8.0
TOKEN_R = 26.0         # larger than the shared-expert collar so the token reads as a bead on the column
Z_BASE = 0.0
TOP_Z = LAYERS * PITCH


def fmt(x: float) -> str:
    s = f"{x:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def polar(i: int, n: int, r: float) -> tuple[float, float]:
    a = 2.0 * math.pi * i / n
    return r * math.cos(a), r * math.sin(a)


def layer_center(i: int) -> float:
    return Z_BASE + i * PITCH + EXP_H / 2.0


def routed_experts_for_layer(layer: int, seed: int) -> list[int]:
    """top-8 routed experts: pick 4 of the 8 groups, then 2 experts inside each chosen group."""
    rng = random.Random(seed * 1000 + layer)
    groups = sorted(rng.sample(range(EXPERT_GROUPS), TOPK_GROUP))
    picked: list[int] = []
    for g in groups:
        picked += rng.sample(range(g * GROUP_SIZE, (g + 1) * GROUP_SIZE), TOP_K // TOPK_GROUP)
    return sorted(picked)


def at_list(positions) -> str:
    return "[" + ",".join(f"({fmt(x)},{fmt(y)},{fmt(z)})" for x, y, z in positions) + "]"


def in_wedge(x: float, y: float, wedge: tuple[float, float] | None) -> bool:
    """True when the point's azimuth (degrees, -180..180) falls inside the cut-away sector."""
    if not wedge:
        return False
    return wedge[0] <= math.degrees(math.atan2(y, x)) <= wedge[1]


MATS = {
    "stream_on": 'color=(0.55,0.86,1.0),emissive=(0.30,0.70,1.0),metallic=0.1,roughness=0.35',
    "stream_off": 'color=(0.20,0.26,0.34),metallic=0.1,roughness=0.6',
    "expert": 'color=(0.21,0.25,0.33),metallic=0.35,roughness=0.55',
    "lit": 'color=(1.0,0.56,0.12),emissive=(1.0,0.42,0.05),metallic=0.1,roughness=0.35',
    "shared": 'color=(0.13,0.78,0.62),emissive=(0.05,0.45,0.35),metallic=0.2,roughness=0.4',
    "shared_todo": 'color=(0.09,0.24,0.24),metallic=0.2,roughness=0.6',
    "dense": 'color=(0.44,0.35,0.80),metallic=0.25,roughness=0.5',
    "router": 'color=(0.96,0.96,0.99),emissive=(0.55,0.60,0.70),metallic=0.1,roughness=0.3',
    "embed": 'color=(0.11,0.15,0.28),metallic=0.3,roughness=0.6',
    "head": 'color=(0.95,0.79,0.26),metallic=0.4,roughness=0.35',
    "token": 'color=(1.0,0.93,0.42),emissive=(1.0,0.86,0.25),metallic=0.0,roughness=0.3',
}


def mat(name: str) -> str:
    return f'mat("{name}",{MATS[name]})'


def tower_script(token_layer: int | None = None, seed: int = 7,
                 detail: bool = False, wedge: tuple[float, float] | None = None) -> str:
    """Full 61-layer model. token_layer=None renders every layer fully lit (static overview).

    detail=True is the magnified variant: no embedding/LM-head end plates, a thin layer marker instead
    of the wide halo, and lit experts pushed out of the wall so they stay visible. wedge=(a0, a1) in
    degrees drops the *unlit* expert wall inside that sector so the interior is visible; lit experts
    keep their true angular position.
    """
    L: list[str] = []
    A = L.append
    A("# DeepSeek-V3 inference schematic: 61 layers, 3 dense + 58 MoE, 256 routed + 1 shared, top-8.")
    A(f"# token_layer={token_layer} detail={detail} wedge={wedge}")

    dense_h, shared_h, stream_r = (DENSE_H_D, SHARED_H_D, STREAM_R_D) if detail else (EXP_H, EXP_H, STREAM_R)

    # residual stream: split at the token so the part already travelled reads brighter
    z_lo, z_hi = -12.0, TOP_Z + 12.0
    if token_layer is None:
        A(f'stream = cyl({fmt(stream_r)},{fmt(z_hi - z_lo)},segs=32,axis=z) '
          f'| move(0,0,{fmt((z_hi + z_lo) / 2)}) | {mat("stream_on")}')
    else:
        zt = layer_center(token_layer)
        A(f'stream_done = cyl({fmt(stream_r)},{fmt(zt - z_lo)},segs=32,axis=z) '
          f'| move(0,0,{fmt((zt + z_lo) / 2)}) | {mat("stream_on")}')
        A(f'stream_todo = cyl({fmt(stream_r)},{fmt(z_hi - zt)},segs=32,axis=z) '
          f'| move(0,0,{fmt((zt + z_hi) / 2)}) | {mat("stream_off")}')

    # embedding (vocab 129280) at the bottom, LM head at the top; rings so the tower stays visible
    if not detail:
        A(f'embed = pipe({fmt(R + 14)},{fmt(R - 4)},3,segs=96,axis=z) | move(0,0,{fmt(z_lo - 3)}) | {mat("embed")}')
        A(f'head = pipe({fmt(R + 14)},{fmt(R - 4)},3,segs=96,axis=z) | move(0,0,{fmt(z_hi + 3)}) | {mat("head")}')

    # dense FFN layers: every intermediate unit is computed for every token, so they are drawn as a
    # filled field of pillars (contrasting with the MoE wall, where only 8 of 256 fire)
    field = [(x, y, layer_center(i)) for i in range(DENSE_LAYERS)
             for r_, n_ in DENSE_RINGS for k in range(n_)
             for (x, y) in (polar(k, n_, r_),)]
    A(f'_dense = box({fmt(DENSE_W)},{fmt(DENSE_W)},{fmt(dense_h)}) | {mat("dense")}')
    A(f'inst(_dense, at={at_list(field)}, name="dense_ffn", group="dense")')

    # routed experts: 256 per MoE layer, replicated up the tower
    moe = list(range(DENSE_LAYERS, LAYERS))
    wall = [(x, y, layer_center(i)) for i in moe for k in range(ROUTED_EXPERTS)
            for (x, y) in (polar(k, ROUTED_EXPERTS, R),) if not in_wedge(x, y, wedge)]
    A(f'_expert = box({fmt(EXP_W)},{fmt(EXP_W)},{fmt(EXP_H)}) | {mat("expert")}')
    A(f'inst(_expert, at={at_list(wall)}, name="routed_experts", group="moe")')

    # shared expert: always active, so a collar on the stream in every MoE layer. Layers the token
    # has not reached yet stay dim, which makes the ascent readable in the animation.
    done = [i for i in moe if token_layer is None or i <= token_layer]
    todo = [i for i in moe if token_layer is not None and i > token_layer]
    for tag, idx, material in (("shared_expert", done, "shared"), ("shared_expert_todo", todo, "shared_todo")):
        if not idx:
            continue
        A(f'_{tag} = pipe({fmt(SHARED_RO)},{fmt(SHARED_RI)},{fmt(shared_h)},segs=48,axis=z) | {mat(material)}')
        A(f'inst(_{tag}, at={at_list([(0, 0, layer_center(i)) for i in idx])}, '
          f'name="{tag}", group="moe")')

    # activated experts: top-8 per MoE layer, revealed as the token climbs
    lit_w, lit_h, lit_r = (LIT_W_D, LIT_H_D, R + LIT_OUT_D) if detail else (LIT_W, LIT_H, R)
    lit: list[tuple[float, float, float]] = []
    for i in moe:
        if token_layer is not None and i > token_layer:
            continue
        for k in routed_experts_for_layer(i, seed):
            x, y = polar(k, ROUTED_EXPERTS, lit_r)
            lit.append((x, y, layer_center(i)))
    if lit:
        A(f'_lit = box({fmt(lit_w)},{fmt(lit_w)},{fmt(lit_h)}) | {mat("lit")}')
        A(f'inst(_lit, at={at_list(lit)}, name="activated_experts", group="moe")')

    # the token itself: a bead on the residual stream plus a halo ring sitting on its layer, because
    # the 256-expert wall hides anything that stays inside it
    if token_layer is not None:
        zt = layer_center(token_layer)
        A(f'token = sphere({fmt(TOKEN_R)}) | move(0,0,{fmt(zt)}) | {mat("token")}')
        halo_ri = R + 12 if detail else R + 2
        A(f'token_halo = pipe({fmt(R + 16)},{fmt(halo_ri)},1.6,segs=96,axis=z) '
          f'| move(0,0,{fmt(zt + EXP_H / 2 + 1.6)}) | {mat("token")}')

    return "\n".join(L) + "\n"


def layer_script(seed: int = 7) -> str:
    """One MoE layer exploded: what a single token actually does inside it."""
    L: list[str] = []
    A = L.append
    A("# One DeepSeekMoE layer exploded along Z. Token enters at the bottom, leaves at the top.")
    gap = 46.0

    A(f'token_in = box(26,26,6) | {mat("stream_on")}')

    # --- MLA: the token's query attends over the compressed KV latent of the earlier tokens
    z = gap
    A(f'query = box(10,10,22) | move(0,0,{fmt(z)}) | {mat("stream_on")}')
    n_ctx = 6
    ctx = [(-75.0 + 30.0 * j, 0.0, z) for j in range(n_ctx)]
    A(f'_ctx = sphere(6.5) | {mat("lit")}')
    A(f'inst(_ctx, at={at_list(ctx)}, name="kv_latent", group="mla")')

    # --- residual add + RMSNorm
    z += gap
    A(f'norm_add = box(44,44,2.5) | move(0,0,{fmt(z)}) | {mat("dense")}')

    # --- router: 256 slots scored, top-8 picked out of 4 of the 8 expert groups
    z += gap
    picked = routed_experts_for_layer(DENSE_LAYERS, seed)
    A(f'_slot = box(1.15,1.15,10) | {mat("expert")}')
    A(f'inst(_slot, at={at_list([(*polar(k, ROUTED_EXPERTS, R), z) for k in range(ROUTED_EXPERTS)])}, '
      f'name="router_slots", group="router")')
    A(f'_pick = box(2.4,2.4,12) | {mat("lit")}')
    A(f'inst(_pick, at={at_list([(*polar(k, ROUTED_EXPERTS, R), z) for k in picked])}, '
      f'name="top8", group="router")')
    A(f'router_hub = cyl(13,12,segs=48,axis=z) | move(0,0,{fmt(z)}) | {mat("router")}')

    # --- the 8 routed experts and the 1 shared expert fire in parallel
    z_fire = z + gap
    A(f'_fire = box(6,6,30) | {mat("lit")}')
    A(f'inst(_fire, at={at_list([(*polar(k, ROUTED_EXPERTS, R), z_fire) for k in picked])}, '
      f'name="routed_fire", group="experts")')
    A(f'shared_fire = cyl(10,30,segs=48,axis=z) | move(0,0,{fmt(z_fire)}) | {mat("shared")}')
    for n, k in enumerate(picked):
        x, y = polar(k, ROUTED_EXPERTS, R)
        A(f'route_{n} = tube([(0,0,{fmt(z)}),({fmt(x)},{fmt(y)},{fmt(z_fire)})],r=0.9) | {mat("router")}')

    # --- weighted sum back onto the residual stream
    z_out = z_fire + gap
    A(f'token_out = box(26,26,6) | move(0,0,{fmt(z_out)}) | {mat("stream_on")}')
    A(f'spine = cyl(2.2,{fmt(z_out)},segs=24,axis=z) | move(0,0,{fmt(z_out / 2)}) | {mat("stream_on")}')
    return "\n".join(L) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))
    ap.add_argument("--frames", type=int, default=0, help="also emit token-ascent frames (0 = none)")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    with open(os.path.join(a.out, "tower.forma"), "w", encoding="utf-8") as f:
        f.write(tower_script(None, a.seed))
    with open(os.path.join(a.out, "layer.forma"), "w", encoding="utf-8") as f:
        f.write(layer_script(a.seed))
    for i in range(a.frames):
        with open(os.path.join(a.out, f"frame_{i:03d}.forma"), "w", encoding="utf-8") as f:
            f.write(tower_script(i, a.seed))

    print(json.dumps({"out": a.out, "tower": "tower.forma", "layer": "layer.forma", "frames": a.frames,
                      "layers": LAYERS, "dense_layers": DENSE_LAYERS, "moe_layers": LAYERS - DENSE_LAYERS,
                      "routed_experts": ROUTED_EXPERTS, "top_k": TOP_K}, indent=2))


if __name__ == "__main__":
    main()
