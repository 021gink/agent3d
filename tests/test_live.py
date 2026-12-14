"""Regressions for staged three-live artifacts, USDZ packaging and report isolation."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
import zipfile
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent3d import glbio, live
from agent3d.core import ToolError


def make_usdz(path: Path, *, root_name="scene.usda", compressed=False, aligned=True, corrupt=False):
    """Write a small USDZ-like ZIP and optionally break one contract for a regression."""
    with zipfile.ZipFile(path, "w") as archive:
        for name, payload in ((root_name, b"#usda 1.0\n"), ("asset.bin", b"\x00\x01\x02\x03")):
            offset = archive.fp.tell()
            extra = b""
            if aligned:
                length = (- (offset + 30 + len(name.encode("utf-8")))) % 64
                if 0 < length < 4:
                    length += 64
                if length:
                    extra = struct.pack("<HH", 0x1986, length - 4) + b"\x00" * (length - 4)
            info = zipfile.ZipInfo(name)
            info.extra = extra
            info.compress_type = zipfile.ZIP_DEFLATED if compressed else zipfile.ZIP_STORED
            archive.writestr(info, payload)
    if corrupt:
        raw = path.read_bytes()
        payload = b"#usda 1.0\n"
        assert payload in raw
        path.write_bytes(raw.replace(payload, b"!usda 1.0\n", 1))


def make_glb(path: str):
    glbio.write_glb(path, {"asset": {"version": "2.0"}, "nodes": [], "scenes": [{"nodes": []}], "scene": 0}, None)


class LiveDeliveryRegressions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_convert_validates_glb_before_replacing_existing_output(self):
        source = self.root / "scene.js"
        source.write_text("// placeholder", encoding="utf-8")
        out = self.root / "scene.glb"
        out.write_bytes(b"old-known-good")

        def broken(args, timeout, what):
            Path(args[args.index("-o") + 1]).write_bytes(b"not a GLB")
            return 0, "{}", ""

        with patch("agent3d.live.run_cli", side_effect=broken):
            with self.assertRaises(ToolError):
                live.convert(str(source), str(out), "glb", 30)
        self.assertEqual(out.read_bytes(), b"old-known-good")

        def valid(args, timeout, what):
            make_glb(args[args.index("-o") + 1])
            return 0, "{}", ""

        with patch("agent3d.live.run_cli", side_effect=valid):
            live.convert(str(source), str(out), "glb", 30)
        self.assertEqual(glbio.problems(*glbio.read_glb(out)), [])

    def test_usdz_requires_usd_root_alignment_stored_payloads_and_valid_crc(self):
        valid = self.root / "valid.usdz"
        make_usdz(valid)
        stats = live.usdz_stats(str(valid))
        self.assertTrue(stats["root_is_usd"])
        self.assertTrue(stats["crc_verified"])
        self.assertEqual(stats["aligned_entries"], 2)

        for filename, kwargs in (
            ("bad-root.usdz", {"root_name": "image.png"}),
            ("bad-align.usdz", {"aligned": False}),
            ("compressed.usdz", {"compressed": True}),
            ("bad-crc.usdz", {"corrupt": True}),
        ):
            bad = self.root / filename
            make_usdz(bad, **kwargs)
            with self.subTest(filename=filename), self.assertRaises(ToolError):
                live.usdz_stats(str(bad))

    def test_render_is_decoded_before_replace_and_three_frame_gif_is_accepted(self):
        source = self.root / "scene.js"
        source.write_text("// placeholder", encoding="utf-8")
        out = self.root / "render.gif"
        out.write_bytes(b"old-render")

        def broken(args, timeout, what):
            Path(args[args.index("-o") + 1]).write_bytes(b"not a GIF")
            return 0, "", ""

        with patch("agent3d.live.run_cli", side_effect=broken):
            with self.assertRaises(ToolError):
                live.live_render(str(source), str(out), "iso", 128, 128, False, False, True,
                                 3, None, None, None, 30)
        self.assertEqual(out.read_bytes(), b"old-render")

        def valid(args, timeout, what):
            target = Path(args[args.index("-o") + 1])
            frames = [Image.new("RGB", (32, 32), color=(i * 60, 0, 0)) for i in range(3)]
            frames[0].save(target, format="GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
            return 0, "", ""

        with patch("agent3d.live.run_cli", side_effect=valid):
            result = live.live_render(str(source), str(out), "iso", 128, 128, False, False, True,
                                      3, None, None, None, 30)
        self.assertEqual(result["stats"]["size"], [32, 32, 3])
        with Image.open(out) as image:
            self.assertEqual(image.n_frames, 3)

    def test_concurrent_simulations_use_isolated_staging_and_valid_json_reports(self):
        source = self.root / "scene.js"
        source.write_text("// placeholder", encoding="utf-8")
        strip = self.root / "snapshots.gif"
        report = self.root / "simulation.json"
        barrier = threading.Barrier(2)
        stage_candidates = []
        cli_strip_candidates = []
        original_staged_output = live.staged_output
        lock = threading.Lock()

        from contextlib import contextmanager
        @contextmanager
        def record_stage(path):
            with original_staged_output(path) as candidate:
                with lock:
                    stage_candidates.append(candidate)
                yield candidate

        def fake_run(args, timeout, what):
            target = Path(args[args.index("--output-strip") + 1])
            with lock:
                cli_strip_candidates.append(str(target))
            frames = [Image.new("RGB", (16, 16), color=(i * 80, 0, 0)) for i in range(2)]
            frames[0].save(target, format="GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
            barrier.wait(timeout=10)
            return 0, json.dumps({"durationSec": 1, "ticksSimulated": 60, "triggeredEvents": [], "bodies": []}), ""

        results = []
        errors = []
        def invoke():
            try:
                results.append(live.live_sim(str(source), 1.0, [], [0, 30, 60], str(strip), str(report), None, 30))
            except Exception as exc:  # surfaced in the assertion below
                errors.append(exc)

        with patch("agent3d.live.staged_output", side_effect=record_stage), patch("agent3d.live.run_cli", side_effect=fake_run):
            threads = [threading.Thread(target=invoke) for _ in range(2)]
            for thread in threads: thread.start()
            for thread in threads: thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads), "concurrent calls did not finish")
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertTrue(report.exists())
        self.assertIn("ticksSimulated", json.loads(report.read_text(encoding="utf-8")))
        with Image.open(strip) as image:
            self.assertEqual(image.n_frames, 2)
        # Each concurrent writer stages its report and strip in a private temporary directory.
        self.assertEqual(len(stage_candidates), 4)
        self.assertEqual(len(set(stage_candidates)), len(stage_candidates))
        self.assertEqual(len(cli_strip_candidates), 2)
        self.assertEqual(len(set(cli_strip_candidates)), 2)
        self.assertTrue(set(cli_strip_candidates).issubset(set(stage_candidates)))


if __name__ == "__main__":
    unittest.main()
