# Claude Code 外部 API（DeepSeek）配置与排障记录

本文记录一次将 **Claude Code** 接入 **DeepSeek**（Anthropic 兼容接口）过程中遇到的问题、原因与处理方式，便于日后查阅或在新机器上复现。

---

## 一、背景与目标

- **工具**：Anthropic [Claude Code](https://docs.anthropic.com/en/docs/claude-code/getting-started) CLI（外部 API /「API Usage Billing」模式）。
- **模型服务**：DeepSeek 官方提供的 **Anthropic API 兼容**网关（非 OpenAI 兼容的 `v1/chat` 地址）。
- **官方文档**：[将 DeepSeek 模型接入 Claude Code](https://api-docs.deepseek.com/zh-cn/guides/anthropic_api)。

核心配置要点（环境变量，以官方文档为准）：

| 变量 | 说明 |
|------|------|
| `ANTHROPIC_BASE_URL` | 必须为 `https://api.deepseek.com/anthropic` |
| `ANTHROPIC_AUTH_TOKEN` | DeepSeek 控制台申请的 API Key（文档中针对 Claude Code 推荐使用此项） |
| `API_TIMEOUT_MS` | 建议 `600000`（10 分钟），避免长输出触发客户端超时 |
| `ANTHROPIC_MODEL` / `ANTHROPIC_DEFAULT_HAIKU_MODEL` | 例如 `deepseek-chat` |
| `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` | 可选设为 `1`，减少非必要请求 |

Python/Anthropic SDK 示例里常用 `ANTHROPIC_API_KEY`；**Claude Code 场景下请优先按文档使用 `ANTHROPIC_AUTH_TOKEN`**，并避免与错误来源的 `ANTHROPIC_API_KEY` 同时冲突。

### 原理图：正常流程

下面用流程图说明 **Claude Code 调用 DeepSeek（Anthropic 兼容）时，理想情况下数据怎么走**；若配置错误，会在哪一环断掉。

```mermaid
flowchart LR
  subgraph env["本机环境"]
    Z["~/.zshrc 等\n加载环境变量"]
    U["用户执行 claude"]
  end
  subgraph cc["Claude Code"]
    CLI["CLI 进程\n(Node / Anthropic 客户端)"]
  end
  subgraph cfg["关键变量"]
    BU["ANTHROPIC_BASE_URL\n= https://api.deepseek.com/anthropic"]
    TK["ANTHROPIC_AUTH_TOKEN\n= DeepSeek 的 Key"]
  end
  subgraph net["网络"]
    HTTPS["HTTPS 请求\n/v1/messages 等"]
    DS["DeepSeek 网关\napi.deepseek.com"]
  end
  Z --> U --> CLI
  BU --> CLI
  TK --> CLI
  CLI --> HTTPS --> DS
  DS -->|"200 + 模型输出"| CLI
```

**要点**：客户端只认 **`ANTHROPIC_BASE_URL`**（不是 `ANTHROPIC_API_BASE`）；请求体/头按 Anthropic 协议发到该 BASE_URL 对应的主机。

---

### 原理图：为何「访问不到」或报错了

同一套组件，在 **配置或代理不对** 时，会在不同环节失败：

```mermaid
flowchart TB
  subgraph ok["正常"]
    A1[Claude Code] --> B1[BASE_URL 指向 DeepSeek]
    B1 --> C1[AUTH_TOKEN 为 DeepSeek Key]
    C1 --> D1[HTTPS 到达 api.deepseek.com]
    D1 --> E1[可用]
  end

  subgraph e1["问题类型 A：鉴权/网关错误"]
    A2[Claude Code] --> B2["BASE_URL 仍是 minimax.chat/v1\n或默认 Anthropic"]
    B2 --> C2[协议/密钥与服务器不匹配]
    C2 --> R1["Invalid API key 等"]
  end

  subgraph e2["问题类型 B：ECONNREFUSED"]
    A3[Claude Code / Node] --> B3["HTTPS_PROXY 指向\n127.0.0.1:7897"]
    B3 --> C3["Clash 未开 → 本机端口\n无进程监听"]
    C3 --> R2["TCP 被拒绝\nECONNREFUSED"]
  end

  subgraph e3["问题类型 C：代理与直连冲突"]
    A4[Claude Code] --> B4["ALL_PROXY=socks5 + NO_PROXY\n未同时生效"]
    B4 --> C4[仍把流量送到本机代理或错误链路]
    C4 --> R3["连接异常 / ECONNREFUSED"]
  end
```

**对应关系简述**：

| 环节出问题 | 典型现象 | 本质 |
|------------|----------|------|
| BASE_URL / Key 与厂商不一致 | `Invalid API key` | 请求发到了「不是给你这把 Key 用」的服务器，或协议不匹配。 |
| 只写了 `ANTHROPIC_API_BASE` | 同上或连默认官方 | SDK **不读**该变量，网关仍错。 |
| 代理关了但环境变量仍指向本机 | `ECONNREFUSED` | 连接目标变成 **127.0.0.1:端口**，无人监听即拒绝（不是「超时」）。 |
| `ALL_PROXY` + Node 对 `NO_PROXY` 支持差 | `ECONNREFUSED` / 异常 | 流量仍误走代理链路。 |

---

### 原理图：Shell 里 OpenClaw 与 `compdef`（与 API 无关的另一类错误）

```mermaid
flowchart TB
  subgraph need["需要顺序"]
    S["source ~/.zshrc"]
    C["compinit\n(加载补全系统)"]
    O["source openclaw.zsh\n(末尾执行 compdef)"]
  end
  S --> C --> O
  C -.->|"若跳过"| X["compdef: command not found"]
```

**要点**：`compdef` 依赖 **`compinit`**；须在加载 OpenClaw 补全脚本**之前**执行 `compinit`。

---

## 二、出现的问题与原因

### 1. `Invalid API key · Fix external API key`

**现象**：在 Claude Code 中输入任意内容都返回鉴权失败类提示。

**原因**：

- 将 **MiniMax** 的 OpenAI 兼容地址（如 `https://api.minimax.chat/v1`）与 **Anthropic 格式**的客户端混用；或模型名使用 `abab6.5s-chat` 等非 Anthropic 兼容路径下的名称。
- 在 `~/.zshrc` 中使用了**非标准变量名** `ANTHROPIC_API_BASE`（常见错误）；Anthropic SDK 识别的是 **`ANTHROPIC_BASE_URL`**，未设置正确网关时请求会发到错误主机，表现为鉴权失败。

**处理**：

- 使用 DeepSeek 时：`ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic`，并设置 `ANTHROPIC_AUTH_TOKEN`。
- 删除或停用错误的 `ANTHROPIC_API_BASE`、`CLAUDE_MODEL` 等与官方文档不一致的导出。
- 不要在 JSON 里依赖非官方说明的 `apiEndpoint` / `apiKey` / `model` 字段作为唯一配置；**以环境变量为准**。

---

### 2. `Unable to connect to API (ECONNREFUSED)`

**现象**：提示无法连接 API，并伴随重试；消息中可能附带 `API_TIMEOUT_MS=600000ms, try increasing it`。

**原因**：

- **`ECONNREFUSED` 表示 TCP 连接被拒绝**，多数情况下与「超时」无关，调大 `API_TIMEOUT_MS` 往往**不能**解决。
- 常见具体原因：
  - 在 `~/.zshrc` 中**固定**设置了 `HTTPS_PROXY=http://127.0.0.1:7897`（或其它本地代理端口），但 **Clash / Verge 等未启动**，请求仍被发往本机代理端口 → 被拒绝。
  - 同时设置 **`ALL_PROXY`（如 socks5）** 时，部分 Node/CLI 对 **`NO_PROXY` 的解析不一致**，仍误走代理，导致连接异常。
  - 仅设置大写 `NO_PROXY` 而程序只认小写 `no_proxy`（或反之）。

**处理**：

1. **条件启用代理**：仅当 `nc -z 127.0.0.1 <端口>` 成功时再导出 `HTTP_PROXY` / `HTTPS_PROXY`；否则 `unset` 相关变量，避免代理未开仍指向 `127.0.0.1`。
2. **取消全局 `ALL_PROXY`**，降低与 Node 生态工具的冲突；终端场景通常 HTTP(S) 代理已足够。
3. **扩大直连列表**，并对 `api.deepseek.com`、`.deepseek.com` 及 Anthropic/MiniMax 等 API 域名设置 **`NO_PROXY` 与 `no_proxy` 一致**，确保大模型请求优先直连（若你所在网络必须全程翻墙才能访问外网，再按需缩小直连列表）。
4. **排查命令**：在同一终端用无代理方式试跑，确认是否为代理问题：

   ```bash
   env -u HTTPS_PROXY -u HTTP_PROXY -u ALL_PROXY -u NO_PROXY -u no_proxy claude
   ```

---

### 3. `command not found: compdef`（OpenClaw 补全）

**现象**：执行 `source ~/.zshrc` 时，加载 `~/.openclaw/completions/openclaw.zsh` 报错，`compdef` 未找到。

**原因**：`compdef` 由 zsh 的 **`compinit`** 提供；macOS 自带 `/etc/zshrc` **不会**自动执行 `compinit`，若用户 `~/.zshrc` 也未初始化补全，则 OpenClaw 脚本末尾的 `compdef` 会失败。

**处理**：在 `source` OpenClaw 补全脚本**之前**增加：

```zsh
autoload -Uz compinit
if ! (( $+functions[compdef] )); then
  compinit -C
fi
```

---

### 4. `No conversation found with session ID: ...`

**现象**：`claude --resume <uuid>` 提示找不到会话。

**原因**：该会话的本地记录已不存在（清理、换机、换目录、或 ID 已过期）。

**处理**：直接运行 `claude` 开新会话；需要续聊时使用**当前终端最新打印**的 resume 命令。

---

## 三、推荐配置结构（摘要）

以下为思路总结，**请勿照抄其中的 API Key**；实际以你本机 DeepSeek 控制台为准。

1. **`~/.zshrc`**
   - 先 `compinit`，再 `source` OpenClaw（若使用）。
   - 代理：条件启用 + 仅 `HTTP(S)_PROXY` + 同步设置 `NO_PROXY`/`no_proxy`。
   - DeepSeek：`ANTHROPIC_BASE_URL`、`ANTHROPIC_AUTH_TOKEN`、`API_TIMEOUT_MS`、`ANTHROPIC_MODEL` 等。

2. **不要在 `~/.zshrc` 中保留**  
   - 错误的 `ANTHROPIC_API_BASE`  
   - 与其它厂商混用的旧 `ANTHROPIC_API_KEY`（除非明确需要且不会冲突）

3. **`~/.claude/settings.json`**  
   - 以官方支持的字段为准；勿依赖未经验证的 `apiEndpoint`/`apiKey`/`model` 自定义键作为唯一配置。

---

## 四、验证步骤建议

1. 新开终端，执行：`source ~/.zshrc`（应无 `compdef` 报错）。
2. 检查环境（可自行 `echo $ANTHROPIC_BASE_URL` 等）。
3. 在项目目录执行：`claude`，确认能正常进入对话且无 `ECONNREFUSED`。

---

## 五、参考链接

- [DeepSeek：将 DeepSeek 模型接入 Claude Code](https://api-docs.deepseek.com/zh-cn/guides/anthropic_api)
- [Claude Code 入门](https://docs.anthropic.com/en/docs/claude-code/getting-started)
- [MiniMax Anthropic API 兼容（若改用 MiniMax）](https://platform.minimaxi.com/docs/api-reference/text-anthropic-api)

---

*文档根据实际排障过程整理，仅供个人备份与团队参考。*
