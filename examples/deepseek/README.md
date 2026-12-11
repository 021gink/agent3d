# DeepSeek-V3 token flow

| file | what it does |
|---|---|
| `gen_deepseek.py` | writes the Forma-Pipe scripts (61-layer tower, one MoE layer) |
| `build.py` | drives `a3d gen.forma` -> `out/` (scripts in `scripts/`, both ignored by git) |
| `build2.py` | legible 16:9 rebuild with a 12-layer magnification |
| `experiment.py` | method-of-difference experiment -> `exp/`; set `A3D_EXTRA_LD_LIBRARY_PATH` if OSMesa lives outside the loader path |
| `web/` | the 44 s three.js film (`index.html`, `main.js`) and its frame capture (`capture.mjs`) |

## Web film

`web/index.html` loads three.js **r170 from jsDelivr** (`three@0.170.0`, the version `setup.sh --with-web`
installs). Serve the folder over http and open it; add `?free` for orbit controls:

```bash
cd examples/deepseek/web && python3 -m http.server 8000   # http://127.0.0.1:8000/?free
```

Frame capture needs Playwright and three from `setup.sh --with-web`. It serves the jsDelivr URLs from that
local copy, so it works offline and always uses the same build:

```bash
node examples/deepseek/web/capture.mjs examples/deepseek/web/_args.json        # 7 probe stills -> web/_probe/
node examples/deepseek/web/capture.mjs examples/deepseek/web/_args_full.json   # 1056 frames  -> out3/frames/
```

Paths in `_args*.json` are relative to the args file. `node_modules` may be given there; otherwise
`$A3D_WEB_NODE_MODULES`, then `~/.cache/agent3d/web/node_modules` is used.
