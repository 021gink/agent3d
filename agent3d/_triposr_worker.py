"""Subprocess body for img.triposr. Not a public tool; invoked as `python -m agent3d._triposr_worker <json>`."""
import gc
import json
import os
import resource
import sys
import time
import types


def main():
    a = json.loads(sys.argv[1])
    os.environ["U2NET_HOME"] = a["u2net"]
    import numpy as np
    import torch
    from skimage import measure

    torch.manual_seed(0)
    torch.set_num_threads(os.cpu_count() or 1)

    def _mc(vol, thr):  # drop-in for torchmcubes (needs a CUDA/C++ build we avoid)
        v, f, _, _ = measure.marching_cubes(vol.detach().cpu().numpy(), float(thr))
        return torch.from_numpy(v.copy()).float(), torch.from_numpy(f.astype(np.int64).copy())

    sys.modules["torchmcubes"] = types.SimpleNamespace(marching_cubes=_mc)
    sys.path.insert(0, a["src"])
    from omegaconf import OmegaConf
    from PIL import Image
    from tsr.system import TSR
    from tsr.utils import remove_background, resize_foreground

    t0 = time.time()
    cfg = OmegaConf.load(os.path.join(a["md"], "config.yaml"))
    OmegaConf.resolve(cfg)
    model = TSR(cfg)
    sd = torch.load(os.path.join(a["md"], "model.ckpt"), map_location="cpu", mmap=True, weights_only=True)
    model.load_state_dict(sd)
    del sd
    model.eval()
    model.renderer.set_chunk_size(8192)
    t_load = time.time() - t0

    img = Image.open(a["input"])
    if a["remove_bg"]:
        import rembg

        img = remove_background(img.convert("RGB"), rembg.new_session("u2netp"))
    img = img.convert("RGBA")
    img = resize_foreground(img, a["fg"])
    arr = np.asarray(img).astype(np.float32) / 255.0
    arr = arr[:, :, :3] * arr[:, :, 3:4] + (1 - arr[:, :, 3:4]) * 0.5
    img = Image.fromarray((arr * 255).astype(np.uint8))

    t1 = time.time()
    with torch.no_grad():
        codes = model([img], device="cpu")
    t_enc = time.time() - t1
    # Free everything not needed for density/color queries before allocating the grid.
    for name in ("image_tokenizer", "tokenizer", "backbone", "post_processor"):
        if hasattr(model, name):
            setattr(model, name, None)
    gc.collect()

    t2 = time.time()
    with torch.no_grad():
        mesh = model.extract_mesh(codes, True, resolution=int(a["resolution"]))[0]
    t_mesh = time.time() - t2
    mesh.export(a["out"])
    with open(a["res"], "w") as f:
        json.dump({"t_load_s": round(t_load, 1), "t_encode_s": round(t_enc, 1), "t_mesh_s": round(t_mesh, 1),
                   "peak_rss_mb": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
                   "resolution": int(a["resolution"]), "model": "stabilityai/TripoSR"}, f)


if __name__ == "__main__":
    main()
