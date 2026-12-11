#!/usr/bin/env bash
# Idempotent environment bootstrap. Installs live OUTSIDE the repo ($A3D_CACHE, default ~/.cache/agent3d)
# and do NOT survive a fresh sandbox: rerun this script at the start of every new session.
#
#   bash setup.sh                 core stack (~1.2 GB venv + picopie/PicoGK 6 MB + forma 3 MB, ~1-2 min)
#   bash setup.sh --with-ml       + torch CPU / transformers (needed by img.relief, img.triposr)  (~1.5 GB)
#   bash setup.sh --with-triposr  + TripoSR source (pinned commit) and 1.6 GB weights (implies --with-ml)
#   bash setup.sh --with-blender  + Blender 4.2 LTS binary (look.apply bake, render.studio, FBX/USD)  (~1 GB)
#   bash setup.sh --with-web      + three.js 0.170.0 + Playwright Chromium (render.web, web.package)  (~250 MB, needs node >= 18)
#   bash setup.sh --with-live     + google/three-live CLI v1.5.1 (live.*, xr.usdz)  (~100 MB, checksum-pinned on linux-x86_64)
#   bash setup.sh --with-tripo    + tripo-cli 0.11.6 from npm (tripo.*; needs node >= 18 and TRIPO_API_KEY to generate)
#   bash setup.sh --all
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
A3D_HOME="${A3D_CACHE:-$HOME/.cache/agent3d}"
VENV="$A3D_HOME/venv"
TRIPOSR_COMMIT="107cefdc244c39106fa830359024f6a2f1c78871"
TRIPOSR_SHA256="429e2c6b22a0923967459de24d67f05962b235f79cde6b032aa7ed2ffcd970ee"
BLENDER_SERIES="4.2"
THREE_VERSION="0.170.0"
PLAYWRIGHT_RANGE="^1.48.0"
FORMA_VERSION="0.4.6"
FORMA_SHA256_X86_64="28716daf052b2cbb61773b75af420fb7f5ccf04e3617fb230baa583d2966fcd4"
# Must match THREE_LIVE_VERSION in agent3d/live.py and TRIPO_CLI_VERSION in agent3d/tripo.py.
THREE_LIVE_VERSION="1.5.1"
THREE_LIVE_SHA256_LINUX_X86_64="e23b4e72c06d14da3e6c28c1508c16d8dd207bc58c9543c1c2c83b07837f6bc3"
TRIPO_CLI_VERSION="0.11.6"
WITH_ML=0; WITH_TRIPOSR=0; WITH_BLENDER=0; WITH_WEB=0; WITH_LIVE=0; WITH_TRIPO=0
for a in "$@"; do
  case "$a" in
    --with-ml) WITH_ML=1 ;;
    --with-triposr) WITH_ML=1; WITH_TRIPOSR=1 ;;
    --with-blender) WITH_BLENDER=1 ;;
    --with-web) WITH_WEB=1 ;;
    --with-live) WITH_LIVE=1 ;;
    --with-tripo) WITH_TRIPO=1 ;;
    --all) WITH_ML=1; WITH_TRIPOSR=1; WITH_BLENDER=1; WITH_WEB=1; WITH_LIVE=1; WITH_TRIPO=1 ;;
    *) echo "unknown option $a" >&2; exit 2 ;;
  esac
done
mkdir -p "$A3D_HOME"
say() { echo "[setup] $*" >&2; }

# 1. System libraries for OSMesa rendering, Open3D, pymeshlab, Blender.
SYS_PKGS_RPM="mesa-libGL mesa-libEGL mesa-libOSMesa mesa-libGLU libX11 libXi libXrender libXxf86vm libXfixes libXext libxkbcommon libSM libICE libgomp"
SYS_PKGS_DEB="libgl1 libegl1 libosmesa6 libglu1-mesa libx11-6 libxi6 libxrender1 libxxf86vm1 libxfixes3 libxext6 libxkbcommon0 libsm6 libice6 libgomp1"
# PyOpenGL dlopens all three; a missing libGLU surfaces later as an opaque ImportError, so probe them all up front.
# The listing is captured once and matched in-process. Piping it into `grep -q` is wrong under pipefail: grep exits
# at the first match, a long listing then kills ldconfig with SIGPIPE, and the pipeline's non-zero status reads as
# "library missing" for a library that is installed.
NEED_LIBS=()
if command -v ldconfig >/dev/null; then
  LIBS_ALL="$(ldconfig -p 2>/dev/null || true)"
  [[ -n "$LIBS_ALL" ]] || say "note: 'ldconfig -p' printed nothing; treating libGL / libGLU / libOSMesa as missing"
  for lib in libGL libGLU libOSMesa; do
    lib_re="(^|[[:space:]])${lib}\.so"
    [[ $LIBS_ALL =~ $lib_re ]] || NEED_LIBS+=("$lib")
  done
else
  say "note: no ldconfig on PATH; system GL libraries are not probed (render.* needs libGL, libGLU and libOSMesa)"
fi
if [[ ${#NEED_LIBS[@]} -gt 0 ]]; then
  PKG_MGR=""
  command -v dnf >/dev/null && PKG_MGR=dnf
  [[ -z "$PKG_MGR" ]] && command -v apt-get >/dev/null && PKG_MGR=apt-get
  if [[ -z "$PKG_MGR" ]]; then
    say "WARN: no dnf/apt-get on PATH; missing ${NEED_LIBS[*]} -> render.* unavailable"
  elif sudo -n true 2>/dev/null; then
    say "installing system libs via $PKG_MGR (missing: ${NEED_LIBS[*]})"
    if [[ $PKG_MGR == dnf ]]; then
      for p in $SYS_PKGS_RPM; do sudo dnf install -y -q "$p" >/dev/null 2>&1 || say "WARN: dnf could not install $p"; done
    else
      sudo apt-get update -qq && sudo apt-get install -y -qq $SYS_PKGS_DEB >/dev/null || say "WARN: apt install failed"
    fi
  else
    say "WARN: $PKG_MGR found but sudo needs a password (or is not permitted); cannot install ${NEED_LIBS[*]} automatically."
    if [[ $PKG_MGR == dnf ]]; then
      say "      run this yourself:  sudo dnf install -y $SYS_PKGS_RPM"
    else
      say "      run this yourself:  sudo apt-get update && sudo apt-get install -y $SYS_PKGS_DEB"
    fi
    say "      until then render.preview / render.turntable return DEPENDENCY_MISSING."
    # Userland fallback, no root required: unpack the .deb payloads into $A3D_HOME/sysroot and point the
    # dynamic loader at them via $A3D_HOME/env.sh, which bin/a3d sources. Only the Mesa GL stack is
    # unpacked, so this stays small; everything else still needs a real install.
    if [[ $PKG_MGR == apt-get ]] && command -v dpkg-deb >/dev/null; then
      DEBS=()
      for lib in "${NEED_LIBS[@]}"; do
        case "$lib" in
          libGL) DEBS+=("libgl1") ;;
          libGLU) DEBS+=("libglu1-mesa") ;;
          libOSMesa) DEBS+=("libosmesa6") ;;
        esac
      done
      SYSROOT="$A3D_HOME/sysroot"; DEBDIR="$A3D_HOME/debs"
      mkdir -p "$SYSROOT" "$DEBDIR"
      if ( cd "$DEBDIR" && apt-get download "${DEBS[@]}" >/dev/null 2>&1 ); then
        for d in "$DEBDIR"/*.deb; do dpkg-deb -x "$d" "$SYSROOT" 2>/dev/null; done
        LIBDIR="$SYSROOT/usr/lib/x86_64-linux-gnu"
        if [[ -d "$LIBDIR" ]]; then
          printf 'export LD_LIBRARY_PATH="%s${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"\n' "$LIBDIR" > "$A3D_HOME/env.sh"
          say "unpacked ${DEBS[*]} into $SYSROOT (userland, no root); render.* should now work"
        else
          say "WARN: userland unpack produced no $LIBDIR; render.* still unavailable"
        fi
      else
        say "WARN: apt-get download ${DEBS[*]} failed (stale apt lists need 'sudo apt-get update'); render.* unavailable"
      fi
    fi
  fi
fi
command -v ffmpeg >/dev/null || say "WARN: ffmpeg not on PATH; video.frames will be unavailable"

# 2. Python 3.11 venv via uv (uv downloads the interpreter if needed).
if ! command -v uv >/dev/null; then
  say "installing uv"; curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null; export PATH="$HOME/.local/bin:$PATH"
fi
[[ -x "$VENV/bin/python" ]] || { say "creating venv $VENV"; uv venv -q --python 3.11 "$VENV"; }
say "installing core requirements"
# requirements.txt pins pyglet==1.4.0b1 explicitly, so this flag is normally redundant; it is kept so a
# transitive re-resolution of pyrender's dependency cannot fail on the pre-release again.
uv pip install -q --python "$VENV/bin/python" --prerelease=allow -r "$HERE/requirements.txt" --override "$HERE/overrides.txt"

# 3. Forma (pure-Rust CAD kernel, GPL-3.0) as a standalone static binary: called via subprocess, never linked.
#    The upstream repo was renamed wrong-nebula/forma -> wrong-nebula/sculta; the old path still redirects,
#    so both are tried. Override with A3D_FORMA_URL to use a mirror, or skip the download entirely by
#    pointing A3D_FORMA at a binary you already have.
FORMA_BIN="$A3D_HOME/bin/forma"
FORMA_OK=0
for c in "${A3D_FORMA:-}" "$FORMA_BIN"; do
  [[ -n "$c" && -x "$c" && "$("$c" --version 2>/dev/null)" == "forma $FORMA_VERSION" ]] && { FORMA_OK=1; FORMA_BIN="$c"; break; }
done
if [[ $FORMA_OK == 0 ]]; then
  case "$(uname -m)" in
    x86_64) FORMA_ARCH=x86_64; FORMA_SHA="$FORMA_SHA256_X86_64" ;;
    aarch64|arm64) FORMA_ARCH=aarch64; FORMA_SHA="" ;;
    *) FORMA_ARCH="" ;;
  esac
  if [[ -n "$FORMA_ARCH" ]]; then
    ASSET="forma-linux-$FORMA_ARCH-musl.tar.gz"
    URLS=()
    [[ -n "${A3D_FORMA_URL:-}" ]] && URLS+=("$A3D_FORMA_URL")
    URLS+=("https://github.com/wrong-nebula/sculta/releases/download/v$FORMA_VERSION/$ASSET")
    URLS+=("https://github.com/wrong-nebula/forma/releases/download/v$FORMA_VERSION/$ASSET")
    say "downloading forma v$FORMA_VERSION ($FORMA_ARCH)"
    mkdir -p "$A3D_HOME/bin"; TMPF="$(mktemp -d)"
    GOT=""
    for url in "${URLS[@]}"; do
      for attempt in 1 2; do
        say "  try $attempt: $url"
        if curl -sSfL --connect-timeout 20 --max-time 300 -o "$TMPF/forma.tgz" "$url"; then GOT="$url"; break; fi
        sleep 3
      done
      [[ -n "$GOT" ]] && break
    done
    if [[ -z "$GOT" ]]; then
      say "ERROR: could not download forma from any of ${#URLS[@]} URL(s); gen.forma / gen.forma_spec / post.features will be unavailable."
      say "       Workarounds: set A3D_FORMA_URL=<mirror url for $ASSET>, or fetch it by hand and export A3D_FORMA=/path/to/forma"
    elif [[ -n "$FORMA_SHA" ]] && ! echo "$FORMA_SHA  $TMPF/forma.tgz" | sha256sum -c --status; then
      say "ERROR: forma checksum mismatch (from $GOT); gen.forma / gen.forma_spec / post.features will be unavailable"
    elif ! tar -xzf "$TMPF/forma.tgz" -C "$TMPF"; then
      say "ERROR: could not unpack forma archive"
    else
      # -print -quit, not `| head -1`: head exits after one line, and under pipefail a find killed by SIGPIPE
      # fails the assignment, which `set -e` turns into a silent abort of the whole script.
      BIN="$(find "$TMPF" -type f -name forma -perm -u+x -print -quit 2>/dev/null)"
      [[ -z "$BIN" ]] && BIN="$(find "$TMPF" -type f -perm -u+x -print -quit 2>/dev/null)"
      if [[ -z "$BIN" ]]; then
        say "ERROR: no executable inside the forma archive"
      else
        install -m 755 "$BIN" "$FORMA_BIN"
        [[ -z "$FORMA_SHA" ]] && say "WARN: no pinned checksum for $FORMA_ARCH; verify the binary yourself"
      fi
    fi
    rm -rf "$TMPF"
  else
    say "WARN: no forma build for $(uname -m)"
  fi
fi

if [[ $WITH_ML == 1 ]]; then
  say "installing ML requirements (CPU torch)"
  uv pip install -q --python "$VENV/bin/python" --index-url https://download.pytorch.org/whl/cpu torch==2.15.0 torchvision==0.29.2
  uv pip install -q --python "$VENV/bin/python" -r "$HERE/requirements-ml.txt" --override "$HERE/overrides.txt"
fi

if [[ $WITH_TRIPOSR == 1 ]]; then
  SRC="$A3D_HOME/triposr_src"; MD="$A3D_HOME/models/triposr"
  if [[ ! -d "$SRC/.git" ]]; then say "cloning TripoSR"; git clone -q https://github.com/VAST-AI-Research/TripoSR.git "$SRC"; fi
  git -C "$SRC" fetch -q --depth 1 origin "$TRIPOSR_COMMIT" 2>/dev/null || true
  git -C "$SRC" checkout -q "$TRIPOSR_COMMIT"
  mkdir -p "$MD"
  [[ -f "$MD/config.yaml" ]] || curl -sSfL -o "$MD/config.yaml" https://huggingface.co/stabilityai/TripoSR/resolve/main/config.yaml
  if [[ ! -f "$MD/model.ckpt" ]] || ! echo "$TRIPOSR_SHA256  $MD/model.ckpt" | sha256sum -c --status; then
    say "downloading TripoSR weights (1.6 GB)"; curl -sSfL -o "$MD/model.ckpt.part" https://huggingface.co/stabilityai/TripoSR/resolve/main/model.ckpt
    echo "$TRIPOSR_SHA256  $MD/model.ckpt.part" | sha256sum -c --status || { say "ERROR: TripoSR checksum mismatch"; exit 8; }
    mv "$MD/model.ckpt.part" "$MD/model.ckpt"
  fi
fi

if [[ $WITH_BLENDER == 1 && ! -x "$A3D_HOME/blender/blender" ]]; then
  # `|| true`: under pipefail a failed listing/grep would otherwise abort setup with no message.
  F=$(curl -s "https://download.blender.org/release/Blender$BLENDER_SERIES/" | grep -oE "blender-$BLENDER_SERIES\.[0-9]+-linux-x64\.tar\.xz" | sort -uV | tail -1 || true)
  [[ -n "$F" ]] || { say "ERROR: could not find a Blender $BLENDER_SERIES linux-x64 release on download.blender.org"; exit 9; }
  say "downloading $F"
  curl -sSfL -o "$A3D_HOME/blender.tar.xz" "https://download.blender.org/release/Blender$BLENDER_SERIES/$F"
  tar -xf "$A3D_HOME/blender.tar.xz" -C "$A3D_HOME" && rm "$A3D_HOME/blender.tar.xz"
  mv "$A3D_HOME"/blender-"$BLENDER_SERIES".*-linux-x64 "$A3D_HOME/blender"
fi

if [[ $WITH_BLENDER == 1 && -x "$A3D_HOME/blender/blender" ]]; then
  if ! "$A3D_HOME/blender/blender" --background --factory-startup --python-expr "import bpy" >/dev/null 2>&1; then
    say "WARN: Blender does not start (missing X11/GL libs?). Install: sudo dnf install -y $SYS_PKGS_RPM"
    say "      or: sudo apt-get install -y $SYS_PKGS_DEB"
  fi
fi

if [[ $WITH_WEB == 1 ]]; then
  if ! command -v node >/dev/null || ! command -v npm >/dev/null; then
    say "WARN: node/npm not on PATH; render.web / web.package (offline) unavailable. Install Node.js >= 18."
  else
    WEB="$A3D_HOME/web"; mkdir -p "$WEB"
    [[ -f "$WEB/package.json" ]] || printf '{"name":"agent3d-web","private":true}\n' > "$WEB/package.json"
    say "installing three@$THREE_VERSION + playwright into $WEB"
    npm install --prefix "$WEB" --silent --no-audit --no-fund "three@$THREE_VERSION" "playwright@$PLAYWRIGHT_RANGE"
    say "installing Playwright Chromium"
    ( cd "$WEB" && npx --yes playwright install chromium >/dev/null ) || say "WARN: chromium download failed"
    HS="$(ls -d "$HOME"/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell 2>/dev/null | tail -1 || true)"
    # Shared objects the headless shell cannot resolve, space separated. ldd's output is captured, not piped into
    # `grep -q`, for the same pipefail / SIGPIPE reason as the ldconfig probe in step 1.
    hs_missing_libs() { awk '/not found/{print $1}' <<<"$(ldd "$HS" 2>/dev/null || true)" | tr '\n' ' '; }
    MISSING=""
    [[ -z "$HS" ]] || MISSING="$(hs_missing_libs)"
    if [[ -n "$MISSING" ]]; then
      if sudo -n true 2>/dev/null && command -v apt-get >/dev/null; then
        ( cd "$WEB" && sudo -n npx --yes playwright install-deps chromium >/dev/null 2>&1 ) || true
      elif sudo -n true 2>/dev/null && command -v dnf >/dev/null; then
        sudo -n dnf install -y -q nspr nss nss-util atk at-spi2-atk at-spi2-core dbus-libs libXcomposite libXdamage \
          libXrandr alsa-lib mesa-libgbm libdrm cups-libs pango cairo >/dev/null 2>&1 || true
      fi
      MISSING="$(hs_missing_libs)"  # re-probe: report what is still missing, not what was missing before the install
      [[ -z "$MISSING" ]] || say "WARN: Chromium still misses libs: $MISSING(render.web unavailable)"
    fi
  fi
fi

if [[ $WITH_LIVE == 1 ]]; then
  # Location is fixed by agent3d/live.py:cached_cli_path(); A3D_THREE_LIVE overrides discovery at run time.
  TL_DIR="$HOME/.cache/three-live/v$THREE_LIVE_VERSION"; TL_BIN="$TL_DIR/three-live-cli"
  case "$(uname -s)-$(uname -m)" in
    Linux-x86_64) TL_ASSET="three-live-cli-linux-x86_64"; TL_SHA="$THREE_LIVE_SHA256_LINUX_X86_64" ;;
    Linux-aarch64|Linux-arm64) TL_ASSET="three-live-cli-linux-aarch64"; TL_SHA="" ;;
    Darwin-arm64) TL_ASSET="three-live-cli-macos-arm64"; TL_SHA="" ;;
    Darwin-x86_64) TL_ASSET="three-live-cli-macos-x86_64"; TL_SHA="" ;;
    *) TL_ASSET="" ;;
  esac
  tl_ok() { [[ -x "$TL_BIN" ]] && { [[ -z "$TL_SHA" ]] || echo "$TL_SHA  $TL_BIN" | sha256sum -c --status; }; }
  if [[ -z "$TL_ASSET" ]]; then
    say "WARN: no three-live CLI build for $(uname -s)-$(uname -m); live.* / xr.usdz unavailable"
  elif tl_ok; then
    say "three-live CLI v$THREE_LIVE_VERSION already installed"
  else
    URL="${A3D_THREE_LIVE_URL:-https://github.com/google/three-live/releases/download/v$THREE_LIVE_VERSION/$TL_ASSET}"
    say "downloading three-live CLI v$THREE_LIVE_VERSION ($TL_ASSET)"
    mkdir -p "$TL_DIR"
    if curl -sSfL --connect-timeout 20 --max-time 600 -o "$TL_BIN.part" "$URL"; then
      if [[ -n "$TL_SHA" ]] && ! echo "$TL_SHA  $TL_BIN.part" | sha256sum -c --status; then
        rm -f "$TL_BIN.part"; say "ERROR: three-live checksum mismatch (from $URL); live.* unavailable"
      else
        chmod +x "$TL_BIN.part" && mv "$TL_BIN.part" "$TL_BIN"
        [[ -z "$TL_SHA" ]] && say "WARN: no pinned checksum for $TL_ASSET; verify the binary yourself"
      fi
    else
      rm -f "$TL_BIN.part"; say "ERROR: could not download $URL; set A3D_THREE_LIVE_URL to a mirror or A3D_THREE_LIVE to a binary"
    fi
  fi
fi

if [[ $WITH_TRIPO == 1 ]]; then
  if ! command -v npm >/dev/null; then
    say "WARN: npm not on PATH; tripo.* unavailable. Install Node.js >= 18."
  else
    TRIPO_DIR="$HOME/.cache/tripo"; mkdir -p "$TRIPO_DIR"
    [[ -f "$TRIPO_DIR/package.json" ]] || printf '{"name":"agent3d-tripo","private":true}\n' > "$TRIPO_DIR/package.json"
    if [[ "$("$TRIPO_DIR/node_modules/.bin/tripo" --version 2>/dev/null || true)" != "$TRIPO_CLI_VERSION" ]]; then
      say "installing tripo-cli@$TRIPO_CLI_VERSION into $TRIPO_DIR"
      npm install --prefix "$TRIPO_DIR" --silent --no-audit --no-fund "tripo-cli@$TRIPO_CLI_VERSION" || say "WARN: npm install tripo-cli failed"
    fi
    [[ -n "${TRIPO_API_KEY:-}" ]] || say "note: TRIPO_API_KEY is not set; tripo.plan works, tripo.generate / balance / task need it"
  fi
fi

say "done. verify with: $HERE/bin/a3d sys.doctor"
