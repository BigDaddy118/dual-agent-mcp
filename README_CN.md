# dual-agent-mcp

[English](README.md) | [简体中文](README_CN.md)

**单界面双 Agent 协作 MCP 桥接与 CLI 工具**：让你只需在 **Antigravity / Cursor / Claude Desktop / Windsurf** 等唯一前台界面发消息，即可自动调度后台 **Codex CLI（独立审计官）** 与按需调用 **DeepSeek / 任意 OpenAI 兼容模型（脱敏润色与公式复查）**，内置 **5 道可配置安全阀**。

彻底告别在多个 AI 桌面端之间手动复制传话，避免单一模型的“确认偏误”，同时严防企业原始数据与私密路径外泄。

<p align="center">
  <img src="assets/architecture.svg" alt="dual-agent-mcp 架构图" width="100%" />
</p>

---

## 核心特性

- **单界面闭环协作**：前台 Agent 负责探索分析、写代码、看波形图/PDF/表格与汇总交付；后台自动调用 Codex 独立重跑校验与审查，减少人工来回搬运。
- **5 道可配置安全阀**：
  1. **防死循环熔断**：在 `state/rounds.json` 持久化记录每个 `task_id` 的自动调用次数（默认上限 `2` 轮），超限直接返回 `[BLOCKED]` 交回人工拍板，批准后用 `codex_reset_rounds` 重置。
  2. **写边界硬约束 + Git 事后校验**：默认 `--sandbox read-only`；可写模式自动前置允许/禁写目录声明，并在执行前后快照 `git status` 自动揪出越权改动（`FORBIDDEN_PATH_TOUCHED` / `OUTSIDE_ALLOWED_SCOPE`）。
  3. **工作目录锁定**：子进程 `cwd` 固定锁定在配置的目标项目根目录。
  4. **脱敏纯文本强隔离**：`text_polish` 无文件系统权限，在发起任何 HTTP 请求前自动拦截本地路径（Windows/POSIX/UNC）、原始数据与密钥文件引用（`.csv`/`.xlsx`/`.parquet`/`.env`/`.pem` 等）、多行原始遥测大表、常见密钥特征及超长输入（默认 `12,000` 字）；且审计日志**仅记字数/耗时元数据，不落盘正文**。
  5. **跨平台与 Stdio 协议纯净**：自动兼容 Windows `codex.cmd` 与 UTF-8 中文编码，提示词走 `stdin` 避开命令行长度与转义坑；MCP 模式下严禁向 `stdout` 打印普通日志。
- **一套引擎 + 双入口（同时覆盖本机与云端）**：
  - **本机模式（MCP Server）**：注册到 `mcp_config.json`，复用本机 `~/.codex` 登录态（零额外 API 费），涉密原始数据不出本机。
  - **云端容器模式（CLI）**：在 Antigravity「远程（云端环境）」等云端容器内通过 `/env-setup` 自动安装，直接用同名 CLI 跑通完全一致的安全闭环。

---

## 内置 5 大工具（MCP 与 CLI 通用）

| 工具名 | CLI 子命令 | 用途 |
|---|---|---|
| `codex_run` | `dual-agent-mcp run` | 同步调用 `codex exec`（默认只读，适合 1–4 分钟规划/审查） |
| `codex_start_job` | `dual-agent-mcp start` | 启动独立后台异步长任务（适合重型复核脚本，避免 MCP 超时） |
| `codex_check_job` | `dual-agent-mcp check` | 查询异步任务状态、退出码、耗时、越权检查结果与日志尾部 |
| `codex_reset_rounds` | `dual-agent-mcp reset` | 经人工拍板后手动清零某 `task_id` 的熔断计数 |
| `text_polish` | `dual-agent-mcp polish` | 按需调用 DeepSeek / 本地 Ollama / vLLM 做脱敏纯文本润色或公式复查（内置 `academic_polish`、`patent_cn`、`math_check`、`technical_en`，支持在 TOML 扩展） |

---

## 3 分钟快速上手

### 环境准备

- Python 3.11+ 与 [`uv`](https://docs.astral.sh/uv/)
- Node.js 与 OpenAI Codex CLI：
  ```bash
  npm install -g @openai/codex
  codex --version
  ```
  - **本机使用**：直接复用你已有的 `~/.codex` 桌面登录态（如未登录，在终端运行一次 `codex login`）。
  - **云端无头环境**：在环境变量 / Secrets 中配置 `OPENAI_API_KEY`。
- *（可选）* `DEEPSEEK_API_KEY` 或本地 OpenAI 兼容模型地址（如 Ollama `http://127.0.0.1:11434/v1`）。未配置时 `text_polish` 会优雅返回提示，**完全不影响 Codex 工具正常运行**。

### 1. 克隆并自检

```bash
git clone https://github.com/BigDaddy118/dual-agent-mcp.git
cd dual-agent-mcp
uv sync --extra dev
uv run dual-agent-mcp doctor
```

### 2. 配置项目写边界（公私隔离，推荐）

复制 [bridge.example.toml](bridge.example.toml) 到本机私有路径（或仓库内被 `.gitignore` 忽略的 `bridge.local.toml`），配置你的目标项目目录与写边界：

```toml
[bridge]
workspace = "C:/path/to/your-project"
state_dir = "./state"
logs_dir = "./logs"
max_rounds = 2

[boundaries]
allowed_write_paths = ["docs/reviews/", "audit/"]
forbidden_paths = ["data/raw/", "secrets/", ".env"]
enforce_git_boundary_check = true

[polish]
base_url = "https://api.deepseek.com"
model = "deepseek-chat"
api_key_env = "DEEPSEEK_API_KEY"
```

### 3. 注册到 Antigravity / Cursor / Claude Desktop

在客户端的 `mcp_config.json`（Antigravity 为 `~/.gemini/config/mcp_config.json`）中合并加入：

```json
{
  "mcpServers": {
    "dual_agent_mcp": {
      "command": "uv",
      "args": [
        "--directory",
        "C:\\path\\to\\dual-agent-mcp",
        "run",
        "dual-agent-mcp",
        "serve"
      ],
      "env": {
        "DUAL_AGENT_CONFIG": "C:\\path\\to\\your-private-config.toml"
      }
    }
  }
}
```

> **安全建议**：API Key 请存放在操作系统用户环境变量中，切勿明文写入 `mcp_config.json` 或任何 Git 仓库文件。

---

## 在 Antigravity「远程（云端环境）」中使用（CLI 模式）

1. 将 [templates/antigravity/environment.json](templates/antigravity/environment.json) 放入目标仓库的 `.agents/environment.json`（或通过 `/env-setup` 配置）。
2. 在 Antigravity **Project Settings → Environment / Network Secrets** 中填入 `OPENAI_API_KEY`（以及可选的 `DEEPSEEK_API_KEY`）。
3. 将 [templates/skills/dual-agent-relay/SKILL.md](templates/skills/dual-agent-relay/SKILL.md) 放入技能目录，让前台 Agent 遵循标准双边闭环 SOP。
4. 在云端终端中直接调用：
   ```bash
   dual-agent-mcp doctor --json
   dual-agent-mcp run --task-id TASK-01 "核对测试覆盖率并检查边界条件。"
   dual-agent-mcp start --task-id TASK-01 "重跑完整校验脚本并输出审查报告。"
   dual-agent-mcp check --job-id <job_id>
   dual-agent-mcp polish --goal patent_cn "本发明提出一种分层能量管理方法……"
   ```

> **数据保密建议**：涉及企业原始台账或未脱敏敏感数据时，请始终在 **「此计算机」本地模式** 运行并配置 `forbidden_paths`，不要将敏感原始数据上传至云端容器或外部 API。

---

## 本地开发与测试

```bash
uv sync --extra dev
uv run ruff check .
uv run pytest -v
```

## 开源协议

[MIT](LICENSE)
