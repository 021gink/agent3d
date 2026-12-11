# agent3d 集成开发 · 进度与断点（唯一真相来源）

> 每次恢复工作时**先读本文件**。每完成一个小任务：更新本文件 → 运行
> `python3 checkpoint.py <任务ID> "<说明>"`（在仓库根目录）→ 压缩包落到仓库内的 `.checkpoints/`（已被 git 忽略，
> 可用 `A3D_CHECKPOINT_DIR` 改位置）。下文的 `agent3d-dev/`、`public/agent3d-checkpoints/` 是开发期的旧布局，仅作历史记录。

## 目录约定

| 路径 | 作用 |
| --- | --- |
| `public/agent3d/` | 上游 `021gink/agent3d` 原样副本（含备份 README 与 zip），只读参考 |
| `public/three-live/` | 上游 `google/three-live` 原样副本，只读参考 |
| `agent3d-dev/agent3d-backup-20261211-030646/` | 备份 zip 解压结果（补丁、调研探针、MANIFEST） |
| `agent3d-dev/agent3d/` | **工作树**：所有开发都在这里 |
| `agent3d-dev/checkpoint.py` | 打包脚本 |
| `public/agent3d-checkpoints/` | 检查点 zip、`LATEST.json`、`HISTORY.jsonl` |

## 从断点恢复

1. 读本文件"里程碑"表，找到第一个未完成（`[ ]` 或 `[~]`）的任务；再看 `public/agent3d-checkpoints/LATEST.json` 的
   task 是否比本表更新（中断可能发生在"打包后、改表前"），若是，先解压该包比对工作树，避免重写已完成的模块。
2. 如果 `agent3d-dev/agent3d/` 丢失：读 `public/agent3d-checkpoints/LATEST.json`，
   `unzip public/agent3d-checkpoints/<zip> -d agent3d-dev` 即可还原工作树与本文件。
3. 运行环境（沙箱重启后需重建，均在 `~/.cache`，不在仓库里）：
   - Python 依赖：`uv venv -p 3.12 ~/.cache/agent3d/venv && VIRTUAL_ENV=~/.cache/agent3d/venv uv pip install numpy scipy trimesh==5.2.2 manifold3d pillow networkx shapely mapbox-earcut rtree`
   - three-live CLI v1.5.1：`mkdir -p ~/.cache/three-live/v1.5.1 && curl -sSLf -o ~/.cache/three-live/v1.5.1/three-live-cli https://github.com/google/three-live/releases/download/v1.5.1/three-live-cli-linux-x86_64 && chmod +x ~/.cache/three-live/v1.5.1/three-live-cli`
     （sha256 `e23b4e72c06d14da3e6c28c1508c16d8dd207bc58c9543c1c2c83b07837f6bc3`）
   - Tripo CLI：`npm i -g tripo-cli@0.11.6`（无真实密钥，只用本地模拟服务器验证）
4. 冒烟：`cd agent3d-dev/agent3d && bin/a3d list`

## 基线

| 仓库 | 备份基线提交 | 本次下载时上游 HEAD |
| --- | --- | --- |
| agent3d | `0285901` | `455b9a1`（只新增了备份文件本身，代码与快照一致，已逐文件哈希比对） |
| three-live | `99f0735` | `7020a7c`（未修改，仅作参考） |

备份 zip 的 MANIFEST 校验：23 个文件，0 个不一致。

## 里程碑

状态：`[x]` 完成 · `[~]` 进行中 · `[ ]` 未开始

### M0 恢复与基础设施
- [x] M0.1 下载两个仓库到 `public/`，解压备份到 `agent3d-dev/`，校验 MANIFEST
- [x] M0.2 建立 PROGRESS.md 与 checkpoint.py
- [x] M0.3 让快照恢复可运行（实测 `bin/a3d list` 37 个工具、`gen.primitive` 正常）：`core._load_all()` 对尚未写完的集成模块容错（只跳过"该模块文件不存在"，其余导入错误照常暴露）

### M1 three-live 集成（`agent3d/live.py`）
- [x] M1.1 CLI 发现：`A3D_THREE_LIVE` → PATH → `~/.cache/three-live/<ver>/`；版本固定 v1.5.1
- [x] M1.2 `live.validate`（`validate --json` → 结构化诊断，TLxxx 编码 + 严重级别汇总）
- [x] M1.3 `live.compile`（`.js/.html/.glb` → GLB/USDZ，编译后用 glbio 做结构检查）
- [x] M1.4 `live.render`（PNG 联络图 / GIF 转台）与 `live.sim`（交互模拟）

### M2 XR 特性（`agent3d/xr.py`）
- [x] M2.1 `xr.traits`：用 glbio 无损写入节点 `extras.xr`（只改 JSON 块）
- [x] M2.2 `xr.check`：XR 就绪检查（尺度、三角形预算、贴图尺寸、外部引用、未知 trait 键）
- [x] M2.3 `xr.usdz`：GLB → USDZ（经 three-live convert）

### M3 Tripo 集成（`agent3d/tripo.py`）
- [x] M3.1 CLI 发现与环境（`TRIPO_API_KEY` 只检查是否存在，从不记录）
- [x] M3.2 `tripo.plan`（`make --dry-run --json`，不扣费）与 `tripo.balance`
- [x] M3.3 `tripo.generate`（提交 → 轮询 → 下载，`--no-wait` 返回任务号）与 `tripo.task`（恢复/查询）
- [x] M3.4 用调研阶段的模拟服务器做端到端测试

### M4 交付门禁（`agent3d/ship.py`）
- [x] M4.1 `ship.check`：汇总 glbio.problems + qa/xr 指标，按预设（web/mobile/xr）给出通过/失败
- [x] M4.2 `ship.bundle`：输出目录 + `manifest.json`（每个文件字节数与 SHA-256）

### M5 工程化
- [x] M5.1 `sys.doctor` 的 TOOL_NEEDS 补齐新工具；探测 three-live / tripo
- [x] M5.2 `setup.sh --with-live --with-tripo`
- [x] M5.3 `tests/selftest.py` 增加新工具用例（xr/live/tripo/ship 共 38 例）；GitHub Actions CI（`.github/workflows/selftest.yml`）

### M6 文档与验收
- [x] M6.1 README / SKILL.md / references 更新
- [x] M6.2 端到端：gen → xr.traits → live.validate → ship.check → ship.bundle（`examples/xr_delivery/run.sh`）

**全部里程碑完成。** 最终交付包：`public/agent3d-final-*.zip`（见日志首条）。

## 工作日志（最新在上）

- M6.2 完成（项目收尾）：`examples/xr_delivery/run.sh` 9 步全过（gen → qa → xr.traits → xr.check → live.sim 断言 `xrTrait:grab:geometry_0` 与 `select:geometry_0` → xr.usdz → ship.check(xr, require_traits) → ship.bundle → ship.verify）。另测：pipe.run 中 `ship.check --fail true` 对无 trait 的模型返回 PROCESSING_FAILED，后续 xr.usdz 不执行；篡改包内文件后 ship.verify 报 `1 changed`（INPUT_INVALID）。注意：`live.sim` 的 target 不支持 `*`，要用真实节点名（`gen.*` 单网格为 `geometry_0`）。

- M6.1 补充：逐个用 `describe` 核对文档中 14 个新工具的参数名（全部一致），补 `references/pipeline.md` 工具表 9 行 + pipe.run 门禁用法、AGENTS.md（使用流程、固定版本、mock 规则、CI）、README MCP 分组 `xr,live,tripo,ship`（已用 `A3D_MCP_GROUPS=xr,ship` 实测 tools/list）。

- M6.1 完成：README（第二条流水线图、依赖、安装、XR/three-live/Tripo/交付用法、4 个新工具组）、SKILL.md（交付门禁、XR、Tripo 计费规则）、新增 `skills/agent3d/references/xr-live-tripo.md`。另：tripo.* 标记 `runs_locally=False`（MCP openWorldHint=true），MCP 只读注解加入 xr.check/ship.check/ship.verify/tripo.plan/tripo.balance，CLI `--category` 帮助补 `live`。已实测 MCP tools/list。

- 恢复点（M5.3 已改表但中断于打包前）：重跑 selftest 确认 79/0/20，补打 M5.3 包。修复：`checkpoint.py --help` 曾被当成任务号打包（并按 KEEP=12 挤掉了最早的 M1.2 包，HISTORY 仍有记录），现在任务号必须以字母数字开头。

- M5.3 完成（M5 收尾）：完整 `selftest.py --quick`：**79 通过 / 0 失败 / 20 跳过**（跳过项为未安装的可选依赖：Blender、torch、ffmpeg、OSMesa 等），无未覆盖工具。CI 两个 job：core-only 与 integrations（`setup.sh --with-live --with-tripo`，Tripo 走模拟服务器、不用任何密钥）。沙箱修复：`sudo dnf install mesa-libGL mesa-libGLU libX11 ...` 后 pymeshlab/open3d 正常（沙箱重启后需重装）。

- M5.1/M5.2 完成：sys.doctor 的 TOOL_NEEDS 覆盖全部 16 个新工具，能力项 `three_live` / `tripo` / `tripo_key`。`setup.sh --with-live`（按平台选资产，linux-x86_64 校验 SHA-256，失败不留半成品，支持 `A3D_THREE_LIVE_URL` 镜像）与 `--with-tripo`（npm 装到 ~/.cache/tripo，版本已对则跳过），`--all` 包含两者。已在临时 HOME 实测全新安装与校验失败路径。

- M4 完成：`ship.py`——`ship.check`（web/mobile/xr 预设，复用 xr.readiness + 文件大小 + 可选必须带 trait；非 xr 预设忽略落地警告）、`ship.bundle`（扁平复制、同名冲突拒绝、非空且非旧包目录拒绝、旧包原地替换并清理过期文件、GLB 过门禁否则需 --force 并记入 manifest、manifest 最后原子写入）、`ship.verify`（缺失/改动/多余文件检测）。额外加了 ship.verify（原计划没有），便于检查点/交付物完整性校验。selftest 新增 8 例。

- M3.3/M3.4 完成（M3 收尾）：`tripo.generate`（先免费 plan → `max_credits` 护栏 → `--no-wait` 提交 → **立即写 `<out>/tripo_task.json`** → watch → `task get --download` → GLB 检查；链式/多候选走一次阻塞 make；已有日志的 out 一律拒绝，防重复扣费/覆盖；失败任务日志记为 failed，超时保留 submitted 以便续传）、`tripo.task`（按 id 或日志查询/等待/下载）。`tests/tripo_mock.py` 为进程内模拟服务器（prompt 含 FAIL→任务失败，含 BROKE→HTTP 402）。selftest 新增 xr/live/tripo 共 30 例全过。修正：CLI 退出码 6 = 任务失败（不是服务不可用），错误文案含 "credits refunded" 不能按关键字判成余额不足。环境：venv 需按 setup.sh 的方式装 `requirements.txt --override overrides.txt --prerelease=allow`；沙箱缺 libGL，pymeshlab 相关旧用例会失败，与本次无关。

- M3.1/M3.2 完成：`tripo.py`（发现 $A3D_TRIPO→PATH→~/.cache/tripo；关闭统计/更新检查；密钥只判断是否存在并对输出做 `tsk_…`/Bearer 脱敏；拒绝以 /v3 结尾的 TRIPO_API_BASE_URL；CLI 错误 JSON 的 exit_code/http_status 映射到 agent3d 错误码）、`tripo.plan`（dry-run，无密钥可用）、`tripo.balance`。CLI 装在 `~/.cache/tripo`（`npm i --prefix ~/.cache/tripo tripo-cli@0.11.6`）。模拟服务器启动：`cd /tmp/mk && sleep 900 | python3 mock.py`（首行打印端口，需 model.glb/preview.png 在当前目录）。

- M2.3 完成（M2 收尾）：`xr.usdz`（readiness 门禁 → three-live convert → USDZ 包检查；`--force` 把错误降为警告）。sys.doctor 无"未声明工具"警告。下一步 M3（Tripo）：调研探针与模拟服务器在 `agent3d-backup-20261211-030646/research/tripo/`。

- M2.2 完成：`xr.check`（预设 mobile-ar / headset / desktop-xr；检查结构、尺度+单位猜测、落地、三角形/贴图预算、外部资源、必需扩展、未知 trait 键；`--fail` 用于 pipe.run 门禁）。核心逻辑在 `xr.readiness()`，M4 的 ship.check 直接复用。

- M2.1 完成：`xr.py` + `xr.traits`（选择器：节点名 / `#索引` / `*` 场景根；merge|replace；null 删除键；strict 拒绝未知键并给出 did-you-mean）。键表来自 three-live `xr-trait-schema.ts` 的 `CANONICAL_XR_KEYS`。实测 BIN 块逐字节一致、glbio.problems 为空、可再编译为 USDZ。**关键发现**：three-live 编译出的 GLB 里写的是规范化后的键（如 `grabbable: true`），运行时同时接受规范键与旧别名 → `LEGACY_RUNTIME_KEYS`，xr.check 不得把它们当未知键。
  - 注：中断前已有一版 xr.py（检查点 `083337-M2.1`，`*`=所有网格节点、difflib 近似建议，并验证过 `live.sim` 能读到写入的 trait `xrTrait:grab:geometry_0`）。恢复后误写了第二版，已合并：保留同义词表/旧别名，采纳 `*`=所有网格节点与 difflib 回退。**教训：恢复时先比对 LATEST.json 与工作树，再动手。**

- M1.4 完成（M1 收尾）：`live.render`（quad/单视图、grid/annotations、gif 转台、--reference 剪影指标）、`live.sim`（动作校验、snapshot 条带、`expect_events` 行为断言→INPUT_INVALID）。观察：scene.js 的 toggleTransform 在 2 s 模拟中 finalRotation 未变，`moved_bodies` 为空——是 three-live 行为，未深究。

- M1.3 完成：`live.compile`（js/html→glb/usdz、glb→usdz；先 validate 拿行列号；临时文件+改名；GLB 过 glbio.problems，USDZ 检查 zip 头/未压缩/根层）。注意：three-live 会给带 `grab` 的节点自动补 `grabbable` trait。

- M1.1/M1.2 完成：`live.py`（发现 + `live.validate`，fail_on=error|warning|never），sys.doctor 增加 `three_live` 能力。已测：正常/语法错误(TL100→INPUT_INVALID 退出码4)/未知 xr 键(TL201)/错误扩展名/找不到 CLI。

- 2026-12-11 M0.1、M0.2 完成。环境：Python 3.13 系统自带无依赖，另建 3.12 venv；无 Blender；x86_64，2 核 4 GB。
