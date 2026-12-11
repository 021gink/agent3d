#!/usr/bin/env bash
# End-to-end XR delivery: gen -> qa -> xr.traits -> xr.check -> live.sim -> xr.usdz -> ship.check -> ship.bundle -> ship.verify.
# Needs the core install plus three-live (bash setup.sh --with-live). No cloud calls, no credits.
#
#   bash examples/xr_delivery/run.sh [workdir]      (default: a fresh directory under ${TMPDIR:-/tmp})
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
A3D="$ROOT/bin/a3d"
W="${1:-$(mktemp -d "${TMPDIR:-/tmp}/a3d_xr_delivery.XXXXXX")}"
mkdir -p "$W"

step() {
  local name="$1"; shift
  if ! "$A3D" "$@" > "$W/$name.json" 2> "$W/$name.log"; then
    echo "FAIL $name (see $W/$name.json)" >&2
    cat "$W/$name.json" >&2
    exit 1
  fi
  echo "ok   $name"
}

step gen      gen.hardsurface --preset gear --out "$W/gear.glb"
step qa       qa.check --input "$W/gear.glb"
step traits   xr.traits --input "$W/gear.glb" --out "$W/gear_xr.glb" \
                --traits '{"*": {"grab": "1-hand", "dimensions": true}}'
step xr_check xr.check --input "$W/gear_xr.glb" --preset mobile-ar --fail true
step sim      live.sim --input "$W/gear_xr.glb" \
                --actions '[{"at": 0.2, "type": "select", "target": "geometry_0"}]' \
                --expect_events '["xrTrait:grab:geometry_0", "select:geometry_0"]'
step usdz     xr.usdz --input "$W/gear_xr.glb" --out "$W/gear.usdz"
step ship     ship.check --input "$W/gear_xr.glb" --preset xr --require_traits true --fail true
step bundle   ship.bundle --files "[\"$W/gear_xr.glb\", \"$W/gear.usdz\"]" --out_dir "$W/release" --preset xr
step verify   ship.verify --bundle "$W/release" --fail true

echo "release: $W/release (manifest.json lists bytes + SHA-256 per file)"
