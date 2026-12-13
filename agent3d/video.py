"""video.frames (ffmpeg + sharpness selection) and video.sfm (pycolmap CPU structure-from-motion)."""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile

import numpy as np

from .core import P, ToolError, log, path_value, require, staged_output, tool

IMG_EXT = (".jpg", ".jpeg", ".png")


def _ffprobe_duration(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", path],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise ToolError("INPUT_INVALID", f"ffprobe cannot read {path}", details={"stderr": p.stderr[-800:]})
    try:
        return float(json.loads(p.stdout)["format"]["duration"])
    except (KeyError, ValueError):
        raise ToolError("INPUT_INVALID", "video has no duration (not a video?)")


def _pick_frames(times, sharp, count, duration):
    if len(times) <= count:
        return list(range(len(times)))
    best = {}
    for i, t in enumerate(times):
        window = min(count - 1, int(t * count / duration))
        if window not in best or sharp[i] > sharp[best[window]]:
            best[window] = i
    return sorted(best.values())


@tool("video.frames", level="stable",
      summary="Extract N well-spread, sharp frames from a video (ffmpeg decode, Laplacian-variance sharpness pick per time window).",
      requires=["ffmpeg", "opencv"],
      limits=["Selection is by sharpness and time only (no overlap/parallax analysis).", "Frames are written as JPEG (q=2).",
              "Never samples faster than the source; short clips return fewer than count frames instead of duplicates."],
      params=[P("input", "path_in", required=True, help="video file"), P("out_dir", "dir_out", required=True),
              P("count", "int", 60, min=2, max=1000), P("oversample", "int", 3, min=1, max=10, help="candidates per kept frame"),
              P("max_size", "int", 1280, min=128, max=4096, help="long-edge pixels")])
def frames(input, out_dir, count, oversample, max_size):
    import cv2

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):  # ffprobe missing used to surface as FileNotFoundError/INTERNAL
        raise ToolError("DEPENDENCY_MISSING", "ffmpeg/ffprobe not on PATH")
    input = os.path.abspath(input)
    dur = _ffprobe_duration(input)
    if not np.isfinite(dur) or dur <= 0:
        raise ToolError('INPUT_INVALID', 'invalid video duration')
    n = count * oversample
    with tempfile.TemporaryDirectory() as td:
        # The fps filter duplicates frames across gaps in VFR footage. Select real frames only.
        step = dur / n
        vf = (f"setpts=PTS-STARTPTS,select='isnan(prev_selected_t)+gt(floor(t/{step}),floor(prev_selected_t/{step}))',"
              f"showinfo=checksum=0,scale='if(gt(iw,ih),min({max_size},iw),-2)':'if(gt(iw,ih),-2,min({max_size},ih))'")
        p = subprocess.run(['ffmpeg', '-nostdin', '-nostats', '-v', 'info', '-i', input, '-map', '0:v:0',
                            '-vf', vf, '-fps_mode', 'passthrough', '-frames:v', str(n), '-q:v', '2',
                            os.path.join(td, 'c%05d.jpg')], capture_output=True, text=True)
        if p.returncode != 0:
            raise ToolError("PROCESSING_FAILED", "ffmpeg decode failed", details={"stderr": p.stderr[-1500:]})
        cands = sorted(glob.glob(os.path.join(td, "c*.jpg")))
        if len(cands) < 2:
            raise ToolError("INPUT_INVALID", f"video yielded {len(cands)} frames")
        times = [float(t) for t in re.findall(r'\bpts_time:\s*([-+\d.eE]+)', p.stderr)][:len(cands)]
        if len(times) != len(cands) or not np.isfinite(times).all() or np.any(np.diff(times) <= 0):
            raise ToolError('PROCESSING_FAILED', 'could not align source timestamps with decoded frames')
        sharp = []
        for c in cands:
            g = cv2.imread(c, cv2.IMREAD_GRAYSCALE)
            if g is None:
                raise ToolError('PROCESSING_FAILED', 'unreadable candidate frame')
            sharp.append(float(cv2.Laplacian(g, cv2.CV_64F).var()))
        picked = _pick_frames(times, sharp, count, dur)
        outs = []
        for k, i in enumerate(picked):
            dst = os.path.join(out_dir, f"frame_{k:04d}.jpg")
            with staged_output(dst) as candidate:
                shutil.copyfile(cands[i], candidate)
            outs.append(dst)
    manifest = os.path.join(out_dir, "frames.json")
    with staged_output(manifest) as candidate, open(candidate, 'w') as f:
        json.dump({'source': input, 'duration_s': dur,
                   'frames': [{'file': os.path.basename(o), 't_s': times[i], 'sharpness': round(sharp[i], 1)}
                              for o, i in zip(outs, picked)]}, f, indent=1)
    for old in os.listdir(out_dir):
        if re.fullmatch(r'frame_\d{4}\.jpg', old) and int(old[6:10]) >= len(outs):
            os.unlink(os.path.join(out_dir, old))
    s = np.array([sharp[i] for i in picked])
    w = []
    if np.median(s) < 50:
        w.append(f"frames are blurry (median Laplacian var {np.median(s):.0f} < 50); SfM will likely fail")
    return {"outputs": outs + [manifest], "warnings": w,
            "stats": {"frames": len(outs), "duration_s": round(dur, 3), "candidates": len(cands),
                      "sharpness_median": round(float(np.median(s)), 1), "sharpness_min": round(float(s.min()), 1)}}


@tool("video.sfm", level="experimental",
      summary="Multi-view images (or a video) -> camera poses + SPARSE colored point cloud via COLMAP (pycolmap, CPU SIFT, incremental mapping).",
      requires=["pycolmap", "ffmpeg (if input is a video)"],
      limits=["SPARSE only: dense MVS (PatchMatch) requires CUDA and is unavailable here; no mesh is produced.",
              "Needs a static, textured scene with good overlap and parallax. Fails on blank walls, reflective/transparent objects, pure rotation.",
              "Scale is arbitrary (no metric scale); orientation is the first camera's frame, not gravity-aligned.",
              "CPU SIFT + matching: ~1-5 s per image on 2 vCPUs; capped at 300 images.",
              "post.pc2mesh on this output gives a very rough surface at best."],
      params=[P("input", "str", required=True, help="directory of images, or a video file"),
              P("out_dir", "dir_out", required=True),
              P("matcher", "str", "auto", choices=["auto", "sequential", "exhaustive"], help="auto: sequential for video, exhaustive for <= 60 images"),
              P("max_image_size", "int", 1280, min=320, max=3200),
              P("single_camera", "bool", True, help="all images share intrinsics (true for one video/phone)"),
              P("frames", "int", 80, min=8, max=300, help="frames to extract when input is a video"),
              P("max_features", "int", 4096, min=500, max=16000)])
def sfm(input, out_dir, matcher, max_image_size, single_camera, frames, max_features):
    input = path_value(input, 'input')  # may be a directory or a video file
    work = tempfile.mkdtemp(prefix='sfm-', dir=out_dir)
    try:
        return _reconstruct(input, work, matcher, max_image_size, single_camera, frames, max_features)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def _reconstruct(input, out_dir, matcher, max_image_size, single_camera, frames, max_features):
    pycolmap = require('pycolmap')
    from .core import run as _run

    if os.path.isdir(input):
        img_dir = input
        is_video = False
    elif os.path.isfile(input):
        img_dir = os.path.join(out_dir, "images")
        os.makedirs(img_dir, exist_ok=True)
        r = _run("video.frames", input=input, out_dir=img_dir, count=frames, max_size=max_image_size)
        if not r["ok"]:
            raise ToolError(r["error"]["code"], "frame extraction failed: " + r["error"]["message"])
        is_video = True
    else:
        raise ToolError("INPUT_NOT_FOUND", f"not a directory or file: {input}")
    names = sorted(f for f in os.listdir(img_dir) if f.lower().endswith(IMG_EXT))
    if len(names) < 3:
        raise ToolError("INPUT_INVALID", f"need >= 3 images, found {len(names)} in {img_dir}")
    if len(names) > 300:
        raise ToolError("RESOURCE_LIMIT", f"{len(names)} images > 300", hint="subsample or use video.frames --count")
    if matcher == "auto":
        matcher = "sequential" if (is_video or len(names) > 60) else "exhaustive"
    db = os.path.join(out_dir, "database.db")
    for name in names:
        path_value(os.path.join(img_dir, name), 'SfM image')
    sparse = os.path.join(out_dir, "sparse")
    os.makedirs(sparse)
    ext = pycolmap.FeatureExtractionOptions()
    ext.max_image_size = int(max_image_size)
    ext.sift.max_num_features = int(max_features)
    ext.num_threads = os.cpu_count() or 1
    reader = pycolmap.ImageReaderOptions()
    reader.camera_model = "SIMPLE_RADIAL"
    mode = pycolmap.CameraMode.SINGLE if single_camera else pycolmap.CameraMode.AUTO
    log(f"sfm: extracting features from {len(names)} images")
    pycolmap.extract_features(db, img_dir, image_names=names, camera_mode=mode, reader_options=reader,
                              extraction_options=ext, device=pycolmap.Device.cpu)
    log(f"sfm: matching ({matcher})")
    if matcher == "sequential":
        po = pycolmap.SequentialPairingOptions()
        po.overlap = 12
        po.quadratic_overlap = True
        pycolmap.match_sequential(db, pairing_options=po, device=pycolmap.Device.cpu)
    else:
        pycolmap.match_exhaustive(db, device=pycolmap.Device.cpu)
    log("sfm: incremental mapping")
    recs = pycolmap.incremental_mapping(db, img_dir, sparse)
    if not recs:
        raise ToolError("PROCESSING_FAILED", "COLMAP could not initialize a reconstruction",
                        hint="more overlap/parallax, more texture, sharper frames; try matcher=exhaustive")
    best_id = max(recs, key=lambda k: recs[k].num_reg_images())
    rec = recs[best_id]
    best_dir = os.path.join(sparse, str(best_id))
    os.makedirs(best_dir, exist_ok=True)
    rec.write(best_dir)
    ply = os.path.join(out_dir, "sparse_points.ply")
    rec.export_PLY(ply)
    cams = []
    for img in rec.images.values():
        if not img.has_pose:
            continue
        cfw = img.cam_from_world() if callable(img.cam_from_world) else img.cam_from_world
        cam = rec.cameras[img.camera_id]
        R = np.asarray(cfw.rotation.matrix())
        t = np.asarray(cfw.translation)
        cams.append({"image": img.name, "camera_id": int(img.camera_id), "model": str(cam.model.name) if hasattr(cam.model, "name") else str(cam.model),
                     "width": int(cam.width), "height": int(cam.height), "params": [float(x) for x in cam.params],
                     "R_cam_from_world": R.round(8).tolist(), "t_cam_from_world": t.round(8).tolist(),
                     "center_world": (-R.T @ t).round(6).tolist()})
    cj = os.path.join(out_dir, "cameras.json")
    with open(cj, "w") as f:
        json.dump({"convention": "x_cam = R @ x_world + t (COLMAP/OpenCV camera: +Z forward, +Y down)", "cameras": cams}, f, indent=1)
    reg = rec.num_reg_images()
    st = {"images": len(names), "registered": int(reg), "registered_ratio": round(reg / len(names), 3),
          "points3D": int(rec.num_points3D()), "mean_reproj_error_px": round(float(rec.compute_mean_reprojection_error()), 4),
          "mean_track_length": round(float(rec.compute_mean_track_length()), 3), "reconstructions": len(recs), "matcher": matcher}
    w = []
    if reg / len(names) < 0.7:
        w.append(f"only {reg}/{len(names)} images registered")
    if len(recs) > 1:
        w.append(f"{len(recs)} disconnected reconstructions; kept the largest")
    return {"outputs": [ply, cj, best_dir], "stats": st, "warnings": w}
