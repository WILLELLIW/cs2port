# 参与贡献（Contributing to cs2port）

欢迎提交映射规则补充、实体修复 Pass、插件实现、缺陷报告或测试样例。提交前请先阅读以下工程约定与版权红线。

## 开发环境搭建

项目要求 Python 3.10 及以上版本，推荐使用独立虚拟环境以可编辑模式安装开发依赖：

```powershell
pip install -e ".[dev]"
# 如需测试本地 ONNX PBR 推理插件：
pip install -e ".[dev,onnx]"
# 如需打包 Windows 独立分发版：
pip install -e ".[dev,packaging]"
```

提交 PR 前，请确保本地静态检查与单元测试全部通过：

```powershell
ruff check src tests
mypy src
pytest -v
```

## 版权与资产红线（强制）

1. **禁止提交第三方地图与 Valve 原版资产**：仓库中不得包含任何未经书面授权的第三方 `.bsp`/`.vmf`/`.vpk` 地图、材质、模型、音频，也不得提交 CS:GO、CS:S、HL2 或 CS2 游戏本体文件。
2. **示例图与单测夹具必须原创或明确许可**：`tests/fixtures/` 与 `examples/ze_cs2port_showcase/` 仅存放仓库原创的最小几何体、合成音频与脚本（MIT/CC0）。实测第三方地图请放在本地 `work/maps/` 目录（已写入 `.gitignore`）。
3. **禁止提交大体积模型权重**：自定义 `.onnx` 权重文件由用户通过 `--onnx-model` 本地加载，不进入 Git 历史。

## 架构与扩展约束

1. **确定性主干优先**：所有核心迁移逻辑都应以可读、可单测的确定性 Pass 或 YAML 规则实现（位于 `mappings/`、`src/cs2port/passes/` 与 `src/cs2port/emitters/`），不要把可确定解决的问题交给概率模型。
2. **可选插件隔离**：AI 辅助能力通过 `src/cs2port/plugins/base.py` 定义的协议接入：
   - `PbrEnhancerPlugin`（例如 `src/cs2port/plugins/onnx_pbr/`）：在基础贴图解码后生成法线与粗糙度，未安装 `onnxruntime` 时必须无痛退回启发式后端。
   - `VScriptTranslatorPlugin`：用于重写 `cs_script` 存根中的复杂 Squirrel 逻辑，输出必须经 `tsc` 对照官方 `point_script.d.ts` 校验。
3. **GUI 保持薄壳**：`src/cs2port/gui/` 仅负责拼接参数并调用 `cs2port` CLI 子进程，不在界面层复制管线代码。
4. **实机验证优于猜测**：修改 `.vmat`、`.vmdl` 或 `.vmap` KV2 写出格式时，需对照本地 CS2 原生已编译资产（可用 `resourceinfo.exe` 查看）并在 `resourcecompiler.exe` 中验证编译通过，同时补充对应回归单元测试。

## 常见贡献方向

- **补充映射表**：在 `mappings/materials/csgo_to_cs2.yaml`、`mappings/models/csgo_to_cs2.yaml` 与 `mappings/entities/source1_to_cs2.yaml` 中添加已实机验证的 CS:GO → CS2 原生对照项。
- **扩展 VScript 转译规则**：在 `src/cs2port/emitters/vscript_ts.py` 中补充常见 ZE/Surf Squirrel API 到 `cs_script/point_script` 的模式翻译。
- **扩充黄金基准夹具**：在 `tests/fixtures/` 中添加原创最小测试图（如 `kz_`、`jb_`、`mg_` 典型机关），运行 `cs2port benchmark` 确认无回归。
