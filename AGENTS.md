# Agent Instructions

- 不需要 TDD 开发，避免过度防御与过度设计。

## 离线测试配置隔离

- 同步上游后保留 `tests/__init__.py` 的临时配置目录和真实配置写入保护。使用项目虚拟环境执行 `python -X utf8 run_test.py tests/TestCombatCheck.py` 或 `run_tests.ps1`，每个模块使用独立进程。新增截图测试从 `tests.offline` 导入 `config`，禁止把桌面配置传给 `TaskTestCase`。
- 测试截图的技能键位可能和玩家相反，`load_chars()` 会经 `load_hotkey()` 自动保存键位。新配置文件沿用 `Config.config_folder`，不要直接写入项目的 `configs/`。合入后复核 `TestOfflineProfile`、`TestCombatCheck`、`TestKey` 和实际键位文件未被改写。

## 保留 EchoDesk 的 CPU E-Core 动态输入 OCR

- 同步任何上游时保留官方完整版 `openvino`，不要换成 `openvino-minimal`，也不要同时安装两者。2026-12-23 已选用完整版 `2026.5.1`。升级时选用兼容项目 Python 和 Windows x64 的最新稳定版，并同步锁定 `pyproject.toml`、`requirements.txt`、`requirements-dev.txt`。
- 核对 `.github/scripts/install_dependencies.py` 的迁移方向。两种发行包共用导入目录，已有精简版时先卸载它再安装完整版。2026-12-26 起 `src/ocr.py` 已改用 OpenVINO `CPU` 动态输入（FP32，混合架构优先 `SCHEDULING_CORE_TYPE=ECORE_ONLY`、非混合架构自动回退 `ANY_CORE`，`CPU_RUNTIME_CACHE_CAPACITY=64`），不再使用核显、独显、NPU 或磁盘 `.cl_cache`。
- 更新 OCR 依赖、安装脚本或后端后，用项目虚拟环境运行 `python -X utf8 scripts/validate_ocr_backend.py`。核实检测和识别模型都在真实 CPU 上以动态输入执行、在混合架构上命中 `ECORE_ONLY` 并通过全部样图检查，同时验证非混合架构的 `ANY_CORE` 回退路径。
- EchoDesk 已于 2026-12-26 全链路移除冗余的旧版声骸 YOLO 模块（`OpenVinoYolo8Detect.py`、`OnnxYolo8Detect.py`、`nms.py`、`assets/echo_model/echo.onnx` 及 `BaseWWTask` / `FarmEchoTask` / `NightmareNestTask` / `CultivationTask` / `FarmMapTask` 中的 YOLO 调用）；同步上游时不要再把声骸 YOLO 代码或权重带回。

## 检查两个上游

用户说「检查上游更新」「同步上游」时，分别检查这两个源码上游并报告结果。

| 来源 | 仓库和分支 | 合入方式 |
| --- | --- | --- |
| 主上游 `upstream` | [ok-oldking/ok-wuthering-waves](https://github.com/ok-oldking/ok-wuthering-waves)，`master` | 沿用 EchoDesk 现有的源码合入方式，以主分支实际合入的官方提交和文件为基准。 |
| 次上游 `coco` | [wk321425/coco-ww](https://github.com/wk321425/coco-ww)，`main` | 按用户选定的功能逐项移植，保留来源提交链接。coco 基于 ok-ww v3.8.0 的源码快照，Git 历史独立。 |

`origin` 是 EchoDesk 自己的发布远端。`scripts/Update-EchoDesk.ps1` 从 `origin/master` 获取已经整合的 EchoDesk 版本。`wk321425/coco-ww-char-code` 是队伍代码工坊数据源。

先直接查询两条远端分支。这样新检出也能检查，且本地远端跟踪引用的刷新时间不会影响结果。

```powershell
git ls-remote --exit-code https://github.com/ok-oldking/ok-wuthering-waves.git refs/heads/master
git ls-remote --exit-code https://github.com/wk321425/coco-ww.git refs/heads/main
```

- 官方上游按主分支的合入记录和文件差异确认待同步内容。需要完整历史或差异时，可在可写的临时 Git 仓库取对应分支。
- coco 优先查看上次审阅提交到新分支头的增量，同时保留此前待选功能。对照当前 EchoDesk 代码识别重复实现、共用模块冲突和依赖。检查时只汇报，用户选定功能后逐项合入，并记录实际移植的来源提交。
- 两边都有选定更新时，可以在同一轮维护中处理。先合入官方更新，再按当前接口移植选定的 coco 功能，最后运行集成验证。
- 角色默认代码按角色选择，仅在当前阵容没有匹配的队伍代码时使用。匹配队伍后沿用它自己的代码和切换方式。

### 检查基线

- 2027-01-02，官方 `0e4f9b7d636327953be3598b0bee27ebc245b5c9`（v4.0.8）功能同步。升级 `ok-script 3.0.40`，新增 `3840x2160` 窗口缩放、每日任务下手动启动的一次性活动任务[方块对决](https://github.com/ok-oldking/ok-wuthering-waves/commit/a12c9ba)与五种语言翻译、[刷 4C 列表滚动与图鉴缩放](https://github.com/ok-oldking/ok-wuthering-waves/commit/30490c5)（保留 EchoDesk 周常真名与特殊梦魇）、[聚落残余进度续刷](https://github.com/ok-oldking/ok-wuthering-waves/commit/33bd766)、[窄屏 Boss 血条顶边定位](https://github.com/ok-oldking/ok-wuthering-waves/commit/2916e79)、[奖励弹窗有界 ESC 重试](https://github.com/ok-oldking/ok-wuthering-waves/commit/f151529)、[自动战斗角色短暂识别缺失重试](https://github.com/ok-oldking/ok-wuthering-waves/commit/e421640)（与 `CURRENT_CHAR_MISSING` 重置协同）、[周常乐园微字过滤](https://github.com/ok-oldking/ok-wuthering-waves/commit/b051149)（保留 4K 闪光星标保护）、无音区后缀 `I?` 及 Windows 管理员 [MCP 启动器](https://github.com/ok-oldking/ok-wuthering-waves/commit/fd518af)（`launch_mcp.py` 适配 `echodesk`）。跳过 Apple Silicon macOS 模块与打包、官方发布日志、`patches/pr1977/` 与审核技能删除；继续沿用源码发布、`dependency-overrides.txt`、完整版 OpenVINO 2026.5.1 与 CPU 动态 OCR。[官方增量](https://github.com/ok-oldking/ok-wuthering-waves/compare/002ad54...0e4f9b7)
- 2027-01-02，已审阅并移植 coco `e16f60fd30b5ecaf102fd02c3a3b5fb2c5d32a09`（v4.0.18 后）全部选定增量：导出与工坊「定位」四选一、自动打本全自动简化与矩阵三档重打、工坊索引自动同步（保留现有纯 HTTPS 请求，不引入 jsDelivr 镜像）及角色代码页 44px 双行头像卡片与搜索排序（保留本地未激活存档项）。本轮只做离线验证。[coco 增量](https://github.com/wk321425/coco-ww/compare/66dee3d...e16f60f)

- 2026-12-31，官方 `002ad5447616458a5a7274367df271b8ecd605a1`（v4.0.4）功能同步。[云鸣潮启动](https://github.com/ok-oldking/ok-wuthering-waves/commit/002ad54)升级 ok-script 3.0.38，[连续两次走不到宝箱](https://github.com/ok-oldking/ok-wuthering-waves/commit/eff5336)触发原有退本重试，[日常培养提示](https://github.com/ok-oldking/ok-wuthering-waves/commit/115882b)区分简中识别失败和任务未加载，五种语言更新对应提示。沿用 EchoDesk 源码发布、依赖覆盖、完整版 OpenVINO 2026.5.1 和 CPU 动态 OCR。[官方增量](https://github.com/ok-oldking/ok-wuthering-waves/compare/da015fa...002ad54)
- 2026-12-31，已审阅 coco `66dee3da82aab8b89148727aba631134bb7cdec7`（v4.0.16），移植选定的第 1～8 项。第 9 项[只读存档切换](https://github.com/wk321425/coco-ww/commit/41015d0)沿用本地目录换名和失败回滚，补 Windows 只读目录反复切换测试。本轮只做离线验证。[coco 增量](https://github.com/wk321425/coco-ww/compare/3a0f01e...66dee3d)

- 2026-12-30，官方 `da015fa8507c8709c63881c4ca69fd4116876bd3`（v4.0.3）功能同步。接入[自动主线与人工接管](https://github.com/ok-oldking/ok-wuthering-waves/commit/a591a2c)，主线仅离线验证。简中界面不变，其他四种语言仅收录主线增量。[4C 头像持久化](https://github.com/ok-oldking/ok-wuthering-waves/commit/92c82c8)和[强化截图保护](https://github.com/ok-oldking/ok-wuthering-waves/commit/f497d49)沿用本地实现并补回归。升级 ok-script 3.0.37，保留 dependency-overrides.txt、完整版 OpenVINO 2026.5.1 和 CPU 动态 OCR。[官方增量](https://github.com/ok-oldking/ok-wuthering-waves/compare/d038f29...da015fa)
- 2026-12-30，已审阅并移植 coco `3a0f01e9f50c9f0b495589316b4f040299e8c945`（v4.0.15）全部功能增量。包含实景光标、标点编辑、矩阵 S3、场内防误重开、刷 4C 重开和 Qt 退出清理。沿用 EchoDesk 源码版本。[coco 增量](https://github.com/wk321425/coco-ww/compare/a87973b...3a0f01e)

- 2026-12-29，官方 `master` 仍为 `d038f299d7966261f8914f04f107f2fa627fd729`。已审阅并移植 coco `a87973b80b83763dff30d843c81146a7c4da6405`（v4.0.13）全部功能增量，含悬浮大地图、预装声骸路线、NVIDIA 录屏兼容修复、路线工坊及 [Windows 短路径测试修正](https://github.com/wk321425/coco-ww/commit/a87973b)。沿用 EchoDesk 源码版本与现有 HTTPS 工坊设置。[coco 增量](https://github.com/wk321425/coco-ww/compare/8a15a9b...a87973b)

- 2026-12-28，官方 `d038f299d7966261f8914f04f107f2fa627fd729`（v4.0.2 后）功能同步。包含 `ok-script 3.0.35`（保留完整版 `openvino==2026.5.1` 及 CPU E-Core 动态输入 OCR，继续不带回声骸 YOLO）、低于 1080p 协奏环缩放、1440p 宝箱图标原尺寸回退、七日签到逐份领取（网格置信度下限放宽至 0.85）与先约电台结算弹窗关闭、登录后 1 分钟月卡检测、副本未达宝箱退本重试、周常乐园 6000 分上限区分（在 `GardenTask._garden_status(guide=True)` 过滤高度低于最大框高 38% 的 1440p/4K 装饰微字与星标闪光，防止官方 #1983 误拒）、角色培养（`OpenCC` 繁简统一、提前开放确认、换行声骸名与 6 次翻页、第 8 卡裁切定位、`game_lang` 判定）、换声骸深色单选占比判定、手动标准声骸融合（保留严格文本校验，4K 缩图用 `INTER_AREA`）、按图标/名称多选聚落与单选无音区（含新联邦首组序号修复，4K→1080p 缩图改用 `INTER_AREA`，并在 `TargetEditor.py` 加自退让兼容垫片以在 `ok-script 3.0.35` 下直接启用行内编辑器与 Boss 联动）、云鸣潮刷 4C 出错重启与鼠标锁定模式，以及刷 4C 全优点融合（官方 37 张透明头像选择器 + 全部 12 位周常真名 + `_weekly_portrait`/`_field_portrait` 纳入 `default_config` 持久化与磁盘旧名称启动前迁移 + 战斗配置自动联动与重置恢复 + 直入副本/提前开放核心短语容错确认 + 芬莱克专用走位，同时保留梦魇残象按名称选择、非 16:9 回退 `boss_book`、进本补点重试、残血判定与 `echo_hunt` 拾取验证）。[官方增量](https://github.com/ok-oldking/ok-wuthering-waves/compare/5f5d58f...d038f29)
- 2026-12-28，已审阅并移植 coco `8a15a9b9c67a7767637109228ea100bf0ecb3045`（v4.0.11 后）全部选定功能：悬浮按键框修复开打误读 `_in_team` 崩溃与后台窗口贴层显示（保留 `_AsyncLiveLog` 与子会话守卫）、自动打本配队表精简（合并「类别/来源」「代码」两列至 `PickCombo.set_tag` 右侧小字、保留「共鸣链」列、表高自适应、问题行橙色感叹号与复选框 16px 间距，保持跟随 Windows 系统主题色）、独立侧栏页签「抽卡记录」（`src/coco/gacha/` 与 `src/coco/gui/GachaTab.py`，仅只读磁盘 `Client.log` 与官方唤取接口，武器图标按需缓存自 `static.nanoka.cc`）。跳过版本号提交及强制锁定全局金色主色。[coco 增量](https://github.com/wk321425/coco-ww/compare/1173c59...8a15a9b)

- 2026-12-24，官方 `5f5d58f31bf7d23aaf177919d0eb76dcf4aa87bf`（v4.0.1）功能同步。包含原生安娜识别与热熔副C手法、爱弥斯双人治疗队留场输出、日常启动领取签到与版本邮件、先约电台免费奖励弹窗安全关闭、登录等待更新与重启复用、移除已结束的 3.8 GalGame 和拉海洛方块活动，以及 `ok-script 3.0.34` 与 `pyappify 1.0.30`（保留完整版 `openvino==2026.5.1`）。沿用 EchoDesk 源码发布流程。[官方增量](https://github.com/ok-oldking/ok-wuthering-waves/compare/7f3c4ce...5f5d58f)
- 2026-12-24，已审阅 coco `1173c59d69e363e996103f260a1f976623a72c0c`（v2.0.10 后），已移植选定功能：安娜双模态版迁入 coco 加固版（与原生版分家，默认使用原生版）、穗穗/清宵/秧秧·玄翎补放声骸加固版、`Client.log` 逐字节 XOR 混淆日志解码与 `LiveLog`（仅只读磁盘日志文件，继续严格遵守不访问游戏进程内存的要求）、`tools/char_fuzz.py` 自动委托真任务方法、悬浮按键框（`src/coco/keybar/`，默认关闭，设置页与首页自动战斗卡片联动）。跳过分类「导出日志」（沿用 `ok-script` 自带一键导出）、内置繁简字表（EchoDesk 已安装 `OpenCC`）、弹窗内嵌修改及 README/版本/关于页改动。[coco 增量](https://github.com/wk321425/coco-ww/compare/53d6501...1173c59)

- 2026-12-22，官方 `7f3c4ced8a7496d6491d8f1247f34c639ae1ec37`（v3.8.38）功能同步。包含无铭探索者副本重开、先约电台和培养库存核对、云游戏窗口与输入，以及配置迁移模块。登录态导入、导出均须单独选择，沿用 EchoDesk 源码发布流程。[官方增量](https://github.com/ok-oldking/ok-wuthering-waves/compare/b382a7f...7f3c4ce)
- 2026-12-22，已审阅 coco `53d650129052ea7611c0438a73845bb4f441de24`（v2.0.9），已移植选定的第 1～7 项。跳过桌面快捷方式、图标和更新说明样式。此前未选的繁体识别、弹窗和关于页仍待选。非明文日志解析继续暂缓，复盘仅处理明文文件。日志文件读取与游戏进程内存访问是不同操作，继续遵守不访问游戏进程内存的要求。[coco 增量](https://github.com/wk321425/coco-ww/compare/4929140...53d6501)

- 2026-12-20，官方 `b382a7f53999c4ed53590706864e0550e501aca4`（v3.8.36）功能同步。包含声骸主副词条、图鉴和复活、日常培养、多账号、云游戏、兑换码及精简依赖。保留 EchoDesk 源码发布流程。[官方增量](https://github.com/ok-oldking/ok-wuthering-waves/compare/c4d6967...b382a7f)
- 2026-12-20，已审阅 coco `49291402b044c289411ce8f5f762e42feaabf971`（v2.0.4）。本轮选定第 1～7 项，复盘只支持明文日志。未选繁体识别和弹窗、关于页改动。用户要求不引入 coco 的游戏进程内存操作。[coco 增量](https://github.com/wk321425/coco-ww/compare/a78d986...4929140)

- 2026-12-11，官方 `c4d69678495a4747a40d33a51477d56739e0968e`（v3.8.26 后的 `master`）合入主分支。同步副本内重登日常、芬莱克副本续刷、培养材料、GalGame 和拉海方块重试、YOLO 回退、云游戏浏览器顺序及依赖更新。暗色冷却补读沿用 EchoDesk 的实际技能槽位识别。[官方增量](https://github.com/ok-oldking/ok-wuthering-waves/compare/3b508b8...c4d6967)
- 2026-12-08，官方 `3b508b8bf663e93542e34efc49e57c428c2730be`（v3.8.21）合入主分支。同步了重锁时先等待再刷新画面、月卡检查的防重入、战斗日志级别和 `ok-script 3.0.19`，沿用 EchoDesk 按实际技能槽位重读冷却时间和深塔开战识别的实现。[官方增量](https://github.com/ok-oldking/ok-wuthering-waves/compare/e061da6...3b508b8)
- 2026-12-02，官方 `e061da6976ea1fe999922ca3d3b40015d394ade8`（v3.8.19）合入主分支。同步了大世界刷声骸复活续刷、复活弹窗与月卡识别、每日培养目标回退和活跃度读取、多账号登录，以及 `ok-script 3.0.17`。[官方增量](https://github.com/ok-oldking/ok-wuthering-waves/compare/069e8f7...e061da6)
- 2026-11-29，官方 `069e8f71cd1932f6a842e16aafc150b694917004`（v3.8.18 后的 `master`）合入主分支。同步了莉莉、拉海方块、每日活跃度和 Windows 子会话，含 `ok-script 3.0.15b2` 和 `pyappify 1.0.21`。EchoDesk 使用现有源码发布流程，官方打包工作流及发布日志由官方仓库维护。[官方增量](https://github.com/ok-oldking/ok-wuthering-waves/compare/cf60eb9...069e8f7)
- 2026-11-29，已审阅 coco `617e09afe232ddf62c4b854f8869308e791cf807`（v1.0.11）。这个版本的独立功能已按下列记录移植。[coco 增量](https://github.com/wk321425/coco-ww/compare/cd8c76e...617e09a)
- 2026-11-30，coco 的换队重识别和跑轴复盘更新已移植，后续审阅基线为 `ceec915cb501599945cfa6952b818eba68a687e7`（v1.0.11 后的 `main`）。[本轮增量](https://github.com/wk321425/coco-ww/compare/617e09a...ceec915)
- 2026-12-11，coco `a78d9860b05edee3b39e64cc750b802cc2ab22d3`（v2.0.1）已移植。包含自动深塔、终焉矩阵、冥歌海墟、角色库、首页入口、标准队及命座排序、矩阵疲劳和工坊上传教程。MCP 端口冲突修复由 `ok-script 3.0.26` 提供。[coco 增量](https://github.com/wk321425/coco-ww/compare/ceec915...a78d986)

### EchoDesk 中的 coco 功能

- 队伍导出与双源工坊支持[「定位」四选一](https://github.com/wk321425/coco-ww/commit/8923a93)（椰果/进阶/轮椅/海墟上半；英文键用 `Simple` 避开方块对决 `Easy` 翻译冲突，序列化值仍为 `wheelchair`）。双源工坊顶部新增定位筛选下拉并在右侧详情与单元格悬停展示定位，单元格标题保持简洁；自动打本按定位识别轴，海墟上半轴仅限海墟上半使用。
- 自动打本[全自动模式简化](https://github.com/wk321425/coco-ww/commit/8ed1568)并[隐藏手动干预项](https://github.com/wk321425/coco-ww/commit/2d27438)（隐藏进阶/通用开关、默认增幅与避怪抗，增幅列显示禁用态「自动」但保留本地手选值）。矩阵全自动改用三档自动重打（[椰果 2 次 → 进阶 2 次 → 轮椅保底](https://github.com/wk321425/coco-ww/commit/cd53552) · [进阶两次](https://github.com/wk321425/coco-ww/commit/10cb10a)），移除 3 个重打次数数值框。
- [工坊索引自动同步](https://github.com/wk321425/coco-ww/commit/5dbcbb6)由 `src/coco/endgame/workshop_sync.py` 在打开自动打本页与三本开打前后台节流拉取（保留 EchoDesk 现有 HTTPS 工坊源，不引入 jsDelivr），并以 CRC32 指纹检测内容变化。
- 角色代码页队伍列表升级为 [44px 双行头像卡片](https://github.com/wk321425/coco-ww/commit/ad51ec7)（状态点 + 38px 主C头像 + 32px×2 队友头像 + 粗体主C/淡色队友、同主C分组分隔线、中英文多词搜索及修正「长离」读音的拼音排序），同时保留 EchoDesk 底部本地未激活存档项与独立控件测试（[轻量列表测试](https://github.com/wk321425/coco-ww/commit/e16f60f)）。

- 矩阵奇点扩张支持[全自动算力支援](https://github.com/wk321425/coco-ww/commit/0277176)和[配队表指定支援与整行拖动](https://github.com/wk321425/coco-ww/commit/66dee3d)。每期最多两组，每组三名限定五星，消耗所选角色全部疲劳。全自动启动时由玩家确认，手动在增幅列选择。拖动仅限按配队表打的同一子模式，队员、轴和支援一起移动。
- 自动打本增加 46 张实拍卡面和[头像匹配、1080p 疲劳识别](https://github.com/wk321425/coco-ww/commit/e38d1cf)。矩阵[过滤异常低分、动态估分与重打](https://github.com/wk321425/coco-ww/commit/222920b)，适配[六链绯洛穗估分下限](https://github.com/wk321425/coco-ww/commit/6520298)、[绯洛穗进阶轴](https://github.com/wk321425/coco-ww/commit/9de37d9)及[爱琳莫选轴、按表出战和操作重试](https://github.com/wk321425/coco-ww/commit/4d120e3)。仅宿主机本地深塔、矩阵、海墟启动时尝试切前台，失败时提示并继续。
- [打本指定导入轴](https://github.com/wk321425/coco-ww/commit/0277176)由 EchoDesk 的候选目录、代码指纹和开战快照共同处理。日常选内置且未手改时，打本可单独选完整的导入副本。保留手改优先、工坊激活限制和版本校验，任务结束不改日常模式。

- [实景导航和路线编辑](https://github.com/wk321425/coco-ww/commit/3209afd)支持 Alt+J 实地标点、5 秒内再按撤回、拖动修正和路线导入导出。画面光标[仍在测试，默认关闭](https://github.com/wk321425/coco-ww/commit/2adade4)。仅在前台游戏定位时由地图子进程读取相对鼠标位移，不引回手动录制。高度数据为 `assets/map_overlay/heights.npz`。精简 OpenCV 缺少 video 模块，`look.py` 使用局部窗口重采样实现稀疏金字塔光流。
- [矩阵 S3](https://github.com/wk321425/coco-ww/commit/5f45417)更新圆头像、角色列表强化、通常与特殊回路及词条。三个自动打本共用画幅检查与[场内防误重开](https://github.com/wk321425/coco-ww/commit/2816399)。[刷 4C](https://github.com/wk321425/coco-ww/commit/1b61c5c)为无归的谬误区分副本与大世界，保留无铭探索者主动靠近和芬莱克专用拾取。`src/gui/qt_compat.py` 补充分辨率提示与[退出前清理三个事件过滤器](https://github.com/wk321425/coco-ww/commit/5272045)。
- 独立侧栏「悬浮大地图」默认关闭，代码位于 `src/coco/mapoverlay/` 与 `src/coco/gui/Map*.py`。仅对本机前台 16:9 游戏窗口截图定位，不读进程内存，不向游戏发送按键。地区名识别按需使用 `src.ocr.create_line_recognizer` 的 CPU 动态输入策略。云游戏及子会话暂停悬浮窗，仍可管理路线。9 张底图和 7 套共 8 条预装路线在 `assets/map_overlay/`，个人设置及地图数据在 `configs/MapOverlay.json` 和 `configs/map_overlay/`。路线工坊读取 `routes.json`，投稿由用户在 GitHub 提交。[悬浮大地图](https://github.com/wk321425/coco-ww/commit/350e568) · [预装路线](https://github.com/wk321425/coco-ww/commit/bca0683) · [录屏兼容](https://github.com/wk321425/coco-ww/commit/50db3c1) · [路线工坊](https://github.com/wk321425/coco-ww/commit/7c2541f)
- 独立侧栏页签「抽卡记录」（`src/coco/gacha/`、`src/coco/gui/GachaTab.py`）支持只读磁盘 `Client.log`（含 XOR 解码）或粘贴链接读取官方唤取记录、本地分号持久化、统计与抽卡预期曲线、五星与垫抽手动补录、导入导出及五星武器图标按需缓存。[抽卡记录](https://github.com/wk321425/coco-ww/commit/1cca0bd)
- 悬浮按键框（`src/coco/keybar/`）在战斗时以点击穿透方式于游戏画面上方/下方显示当前角色按键序列与进度条，默认关闭，设置页「Basic Options」与首页自动战斗卡片开关双向同步，借助 `_AsyncLiveLog` 实时统计普攻段数，游戏切至后台仍按 Z-order 贴紧游戏窗口上方显示且不再因开打锁怪崩溃。[悬浮按键框](https://github.com/wk321425/coco-ww/commit/48aad97) · [后台贴层与崩溃修复](https://github.com/wk321425/coco-ww/commit/83a3356) · [提回游戏上方](https://github.com/wk321425/coco-ww/commit/8a15a9b)
- 自动打本配队表精简掉「类别/来源」「代码」两列并入「用哪份轴」右侧小字（`PickCombo.set_tag`），保留「共鸣链」列，表格高度随行数自适应、问题行位置列带橙色感叹号，并排勾选框间距加大至 16px（保持跟随 Windows 系统主题色）。[配队表精简](https://github.com/wk321425/coco-ww/commit/f9b2ed6)
- 穗穗、清宵、秧秧·玄翎补放声骸逻辑均置于 `src/coco/characters/` 加固版中（原生版保持官方行为）；`tools/char_fuzz.py` 通过 `FakeTask.__getattr__` 自动委托 `BaseCombatTask` 方法并区分 `FakeTaskGap`。[补放声骸](https://github.com/wk321425/coco-ww/commit/d0f6081) · [穗穗测试](https://github.com/wk321425/coco-ww/commit/6fd74d9) · [压测自动委托](https://github.com/wk321425/coco-ww/commit/f421acb)
- 游戏 4.0 新角色安娜原生版采用官方热熔副C手法（`src/char/Anna.py`），coco 双模态版（按队友切换主攻/辅助）位于 `src/coco/characters/anna.py` 供「角色默认代码」切换（默认原生版），头像统一采用官方 `char_anna` 模板，自动打本支持双模态。绯雪、洛瑟菈、穗穗的更新仅用于加固版。重新识别队伍时，切人冷却期间低置信度的头像暂时保留原角色。[安娜](https://github.com/wk321425/coco-ww/commit/934f26e) · [三人打法](https://github.com/wk321425/coco-ww/commit/422b689) · [绯雪归刃](https://github.com/wk321425/coco-ww/commit/2ac19ea) · [洛瑟菈关闭解放](https://github.com/wk321425/coco-ww/commit/9fb1c85) · [头像复核](https://github.com/wk321425/coco-ww/commit/8cece5d)
- 刷四费声骸支持沙多里斯、刻托和波莱莫斯，优先点击图鉴滚动条，旧序号按原列表迁移。队伍内置代码通过本地历史摘要识别旧副本，保存手改成员时保留其他成员的导入代码。[图鉴](https://github.com/wk321425/coco-ww/commit/473fe9d) · [内置副本](https://github.com/wk321425/coco-ww/commit/c543d1b)
- 海墟按信物剩余次数、伤害构成、海域特性和怪物抗性配队，支持上下半场寻路及失败重试。深塔、矩阵、海墟共用开战确认和倒地记录。复盘按 EchoDesk 的录制格式处理跨局收尾与缩放拖动。[海墟配队](https://github.com/wk321425/coco-ww/commit/4300d9b) · [寻路与重试](https://github.com/wk321425/coco-ww/commit/448523b) · [逐怪抗性](https://github.com/wk321425/coco-ww/commit/924f9ac) · [打本、队伍与复盘修复](https://github.com/wk321425/coco-ww/commit/801698b)

- 「自动打本」增加全自动分析、按怪物词条和增幅卡估分、进阶轴重打与普通轴保底、总分达到目标停止、深塔抗性与疲劳配队。沿用本地队伍存档和任务级代码覆盖。[分析与战斗修复](https://github.com/wk321425/coco-ww/commit/385f5b4) · [模态与共鸣链](https://github.com/wk321425/coco-ww/commit/eb34e61) · [深塔](https://github.com/wk321425/coco-ww/commit/18169ee) · [期望重打](https://github.com/wk321425/coco-ww/commit/9b0c345) · [起手位](https://github.com/wk321425/coco-ww/commit/a526b9f) · [重开](https://github.com/wk321425/coco-ww/commit/ad6f8d7) · [目标分](https://github.com/wk321425/coco-ww/commit/00fd52d) · [怪物词条](https://github.com/wk321425/coco-ww/commit/4adc89d) · [进阶轴保底](https://github.com/wk321425/coco-ww/commit/a7bccda)
- 队伍导出与工坊支持结构化详情，跑轴记录与悬浮按键框支持只读解析明文与客户端 XOR 混淆的 `Client.log`（绝不读取进程内存、不留存敏感原文），复盘将本局事件写入录制目录下的 `events.game.json`。[队伍详情](https://github.com/wk321425/coco-ww/commit/0b43196) · [日志复盘](https://github.com/wk321425/coco-ww/commit/b318ed5) · [实时日志](https://github.com/wk321425/coco-ww/commit/48aad97)

- 「角色默认代码」可以逐个角色选择 EchoDesk 原生版或 coco 加固版。先按完整阵容匹配本地队伍代码，再找角色默认版本。独立角色实现和源提交、日期放在 `src/coco/characters/`。原生版日期优先从当前 Git 历史读取，加固版日期对应移植的源文件提交。[原生角色加固](https://github.com/wk321425/coco-ww/commit/0025424)
- 「角色代码」中的同队存档放在 `configs/custom_team_variants/`。工坊可在后台按当前阵容批量拉取，用户切换存档时才应用代码。[同队多版本](https://github.com/wk321425/coco-ww/commit/a50d6ff) · [角色排列](https://github.com/wk321425/coco-ww/commit/ef403ca)
- 「自动战斗」任务卡内的按 F 开战默认关闭。刷四费声骸支持在简中游戏客户端按 Boss 名称选择，其他语言使用列表位置。[F 键与拾取判定](https://github.com/wk321425/coco-ww/commit/a117082) · [Boss 名称识别](https://github.com/wk321425/coco-ww/commit/080cdfd) · [进本补点](https://github.com/wk321425/coco-ww/commit/d0f448f) · [残血判断](https://github.com/wk321425/coco-ww/commit/9eecc82)
- 「跑轴记录」任务默认关闭。录制与回放文件保存在 `logs/axis_runs/`。首页快捷按钮使用现有任务入口，战斗面板读取本地录制数据。[快捷主页与面板](https://github.com/wk321425/coco-ww/commit/cb5e5c3) · [回放](https://github.com/wk321425/coco-ww/commit/5db642a)
- 输入方式可选 `SendInput`。暂停和前台失焦时清理战斗过程中由 EchoDesk 发出的长按。队伍代码可使用 `src.combat.MacroKit`，导出 ZIP 时内嵌实现。`tools/char_fuzz.py` 可在离线模拟中检查卡死与松键。[前台输入](https://github.com/wk321425/coco-ww/commit/e2399d9) · [暂停处理](https://github.com/wk321425/coco-ww/commit/1bc4c6b) · [MacroKit](https://github.com/wk321425/coco-ww/commit/db0569d)
- v1.0.11 的协奏识别补上 HUD 刻度和同色背景检查，录制可保存协奏区域原图，穗穗加固版施放 E 后只切一次人。侧键配置和复活传送等待沿用现有实现，莉莉使用本轮合入的官方修复。[协奏、录制和角色改动](https://github.com/wk321425/coco-ww/commit/7c4b632)
- MacroKit 在观察到队伍 HUD 持续消失 16 秒后，于下一个宏标记交回战斗框架。等满协奏时跳过没有队伍 HUD 的画面。[HUD 退出保护](https://github.com/wk321425/coco-ww/commit/6b4ca95)
- Windows 子会话中的拉海方块和宏长按走子会话输入。按 F 开战仅适用于宿主机前台游戏窗口。
- 跑轴记录只通过任务调用记录自动战斗，可选记录其他战斗任务。已移除手动录制和热键轮询，旧手动模式升级后关闭录制，历史记录可继续复盘。「记录战斗时序诊断」默认关闭，开启后用于复盘与两局对比。
- 自动战斗复核队伍头像，确认成员更换或识别出原先未知的角色后重新匹配队伍代码。同队代码热重载保留角色状态。[换队重识别](https://github.com/wk321425/coco-ww/commit/24fc455) · [热重载与当前角色恢复](https://github.com/wk321425/coco-ww/commit/11df4a7)
- 跑轴复盘从本地记录统计切人耗时和自动 F，切人计时扣除队伍 HUD 消失的时段。两局对比可查看圈速、切人和角色站场差异，优先使用同队记录作为基准。[诊断与对比](https://github.com/wk321425/coco-ww/commit/944d8d7) · [基准局选择](https://github.com/wk321425/coco-ww/commit/ceec915)
- 「自动打本」按角色库和共鸣链推荐队伍，通过现有工坊下载轴到同队存档。打本时按任务选择代码，常规战斗继续按当前生效的队伍和角色默认代码匹配。海墟上下半使用现有头像复核识别换队。[自动打本](https://github.com/wk321425/coco-ww/commit/9858ef0) · [配队与疲劳规则](https://github.com/wk321425/coco-ww/commit/400658b) · [上传教程](https://github.com/wk321425/coco-ww/commit/43e144a)
- 同步时优先在 `src/coco/` 更新移植功能，核对 `config.py` 与现有任务的接入点。工坊继续使用现有 HTTPS 请求。后台窗口激活修正和异常截图已由 EchoDesk 当前使用的 ok-script 提供。
- 用户已跳过预置队伍功能（第 6 项）。队伍轴继续从工坊获取。[工坊索引](https://github.com/wk321425/coco-ww-char-code/blob/190a832/teams.json)
