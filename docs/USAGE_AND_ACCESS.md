# 使用与访问说明（本地版）

这份文档说明：
- 如何在**本地**使用翻译助手完成论文翻译
- 其他智能体如何稳定调用（含缺参协商）
- 如何做一键健康检查与调试输出

## 1) 拉仓库后的初始化

Windows（PowerShell）：

```powershell
.\scripts\bootstrap.ps1
```

Linux / WSL：

```bash
bash ./scripts/bootstrap.sh
```

初始化后，把待翻译 PDF 放到 `papers_repo/`。

可先做一次本地冒烟检查：

```powershell
.\scripts\smoke_check.ps1
```

若当前机器没有本地 vLLM，可用 CI 兼容模式：

```powershell
.\scripts\smoke_check.ps1 -SkipLlmCheck
```

## 2) 本地 LLM 地址

默认使用本机 OpenAI-compatible endpoint：
- `http://127.0.0.1:5000/v1`

如果你使用局域网、Tailscale 或其他本地模型地址，请通过 `--base-url` 或环境变量传入，不要把个人 endpoint 或 API key 提交到仓库。

连通性检查：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:5000/v1/models" -Method GET
```

## 3) 直接运行翻译（CLI）

### 方式 A：主入口

```powershell
python .\paper_translate_agent.py `
  --mode pipeline `
  --pdf ".\papers_repo\sample.pdf" `
  --out-dir ".\artifacts\pipeline_local_demo" `
  --translator openai `
  --base-url "http://127.0.0.1:5000/v1" `
  --model auto
```

### 方式 B：模块入口

```powershell
python -m app.main ".\papers_repo\sample.pdf" `
  --out-dir ".\artifacts\pipeline_local_demo" `
  --base-url "http://127.0.0.1:5000/v1" `
  --model auto
```

说明：
- `app.main` 默认 `--base-url=http://127.0.0.1:5000/v1`
- 也可设置环境变量：`$env:OPENAI_BASE_URL="http://127.0.0.1:5000/v1"`

## 4) 作为 MCP 工具服务给其他智能体调用

### 方式 A：stdio

```powershell
python .\paper_translate_agent.py --mode mcp-stdio
```

### 方式 B：HTTP

```powershell
python .\paper_translate_agent.py --mode mcp-http --mcp-host 127.0.0.1 --mcp-port 8787
```

可用端点：
- `GET /health`
- `POST /tools/list`
- `POST /tools/call`
- `POST /mcp`（JSON-RPC）

### 一步执行工具（推荐给其他 agent）

新增 MCP 工具：`run_local_translate_agent`

作用：把“参数合并 + 本地 LLM 约束 + 运行 + 日志回传”打包成一次调用。
默认走本地配置（`config/agent.defaults.yaml`），并默认 `local_only=true`，避免误用公网模型地址。

最小调用示例（HTTP）：

```powershell
$body = @{
  name = "run_local_translate_agent"
  arguments = @{
    pdf_path = "papers_repo/sample.pdf"
    out_dir = "artifacts/agent_sample"
    skip_compile = $true
  }
} | ConvertTo-Json -Depth 8

Invoke-RestMethod -Uri "http://127.0.0.1:8787/tools/call" `
  -Method POST -ContentType "application/json" -Body $body
```

也可直接用脚本调用 MCP：

```powershell
.\scripts\mcp_run_translate_agent.ps1 -PdfPath "papers_repo/sample.pdf" -SkipCompile
```

对应 `.bat`：

```cmd
scripts\mcp_run_translate_agent.bat papers_repo\sample.pdf artifacts\mcp_sample http://127.0.0.1:8787 http://127.0.0.1:5000/v1
```

## 5) 推荐调用顺序：先预检，再执行

1. `preflight_validate`（校验参数是否完整）
2. 若缺参，按 `need_more_info.questions` 补齐参数
3. 再调用 `run_pipeline`
4. 最后调用 `get_artifacts`

## 6) 给“其他智能体”用的固定配置构建器

新增工具：`build_pipeline_invocation`

作用：输出一套可直接执行的调用包，减少上游 agent 自己拼参数导致的错误。

最少输入：
- `pdf_path`

可选输入：
- `endpoint_profile`: `local` / `lan` / `tailscale`
- `out_dir`、`model`、`provider` 等覆盖项

输出包含：
- `resolved_run_pipeline_arguments`
- `workflow`（`preflight_validate -> run_pipeline -> get_artifacts`）
- `http_examples` / `jsonrpc_examples`
- `console_output.steps`

## 7) 参数优先级与缺参协商

参数来源优先级（高 -> 低）：
- 调用参数
- 环境变量（`PDF_AGENT__<TOOL>__<PARAM>`）
- YAML 默认值（`config/agent.defaults.yaml`）

缺参模式：
- `soft`（默认）：`ok=true` + `status=need_more_info`
- `hard`：`ok=false` + `error_code=MISSING_INPUT`

## 8) 调试工具（带控制台状态输出）

### 健康检查

```powershell
python -m app.debug_tools.diagnose --profile quick
```

CI 兼容命令（跳过 `/v1/models`）：

```powershell
python -m app.debug_tools.diagnose --profile quick --skip-llm-check
```

### 完整检查 + JSON 报告

```powershell
python -m app.debug_tools.diagnose --profile full --json-out ".\artifacts\debug_report.json"
```

### 本地翻译运行器（阶段状态输出）

```powershell
python -m app.debug_tools.local_translate_runner ".\papers_repo\sample.pdf" `
  --out-dir ".\artifacts\local_runner_demo" `
  --base-url "http://127.0.0.1:5000/v1" `
  --model auto `
  --json-report ".\artifacts\local_runner_demo\run_report.json"
```

### 一键脚本（跨 agent 通用）

Windows:

```powershell
.\scripts\run_translate_agent.ps1 -PdfPath ".\papers_repo\sample.pdf" -SkipCompile
```

或直接用 `.bat`（无需调整 PowerShell 执行策略）：

```cmd
scripts\run_translate_agent.bat papers_repo\sample.pdf artifacts\agent_sample http://127.0.0.1:5000/v1 auto true
```

Linux/WSL:

```bash
bash ./scripts/run_translate_agent.sh ./papers_repo/sample.pdf
```

## 9) CI 场景差异说明

- 本地默认会检查：`/v1/models` 连通性。
- CI 默认使用：`--skip-llm-check`，仅跳过 LLM 连通性检查，其余 registry / stdio / http 检查照常执行。
- 这样可以保证：CI 不依赖私有或本地网络环境，结果可复现。

协作规范见：`CONTRIBUTING.md`。
