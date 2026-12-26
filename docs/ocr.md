# EchoDesk OCR 运行与验证

## 当前策略

[OCR 后端](../src/ocr.py) 使用完整的 `openvino==2026.5.1`。文字检测和识别均在 CPU 上运行，保留模型的动态输入，使用 FP32 和延迟优先调度。每个模型的 CPU 动态形状缓存容量为 64，常用尺寸可重复使用。没有磁盘 `.cl_cache`，核显、独显和 NPU 均不参与推理。

混合架构优先使用 `ECORE_ONLY`。如果运行时不接受该提示，会使用 CPU 插件默认调度。非混合架构可以回退到 `ANY_CORE`。初始化会分别读取两个模型的实际调度、线程数、精度和执行设备。两者的调度不同会标为 `MIXED`。OpenCV 继续使用默认线程设置。

## 检查运行状态

- 首页给出调度概览，关于页展示具体模型信息。启动日志中搜索「OCR 后端已就绪」，核对执行设备、线程、动态输入、精度、形状缓存和自检结果。
- 两个尺寸的启动自检都通过后才报告就绪。遇到初始化问题时先确认安装的是完整发行包。完整包和 `openvino-minimal` 共用导入目录，迁移时应先卸载精简版再安装完整版。
- [应用配置](../config.py) 通过 `install_ocr_backend()` 接入框架的 OCR 工厂。升级框架时确认预处理和解码仍沿用框架实现，检测与识别均调用 `_DynamicPredictor`。保留异步队列的 `wait_all()`，原生推理失败时 Python 回调可能不会执行。

## 离线验证

在项目根目录用 PowerShell 运行以下命令。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 run_test.py tests.TestOCRBackend
.\.venv\Scripts\python.exe -B -X utf8 scripts/validate_ocr_backend.py
```

[验证脚本](../scripts/validate_ocr_backend.py) 用真实 CPU 模型检查默认路径、模拟不支持 E 核调度的回退路径，以及仅识别模型回退的情况。检查报告保存在 `cache/ocr-validation/installed-backend-validation.json`。31 个标注文本全部命中说明这些样例通过，实战中的遮挡、时序和其他画面仍需单独验证。

修改 OCR 依赖时同步更新 `pyproject.toml`、`requirements.txt`、`requirements-dev.txt` 和 [依赖安装脚本](../.github/scripts/install_dependencies.py) 的迁移逻辑。不要直接修改虚拟环境中的框架文件。
