# termius-mcp

[English](README.md) · [繁體中文](README.zh-TW.md) · 简体中文

**让 AI agent 通过你平时用的 Termius 操作服务器。** 不用换 SSH 工具，也不用交出账号密码：agent 直接在你的
Termius 标签页里输入命令，你全程看得到。

**而且大幅节省 token。** agent 拿到的是干净的文字，不是截图：一条简短的命令可以[省下 73–99% 的 token](#为节省-token-而设计)。

你可以这样吩咐：

> 查一下 web-1、web-2、db-1 的磁盘用量，告诉我哪台最紧张。
>
> 用 sudo 重启 web-1 的 nginx，再确认它正常启动了。
>
> 把 build.tar.gz 上传到 staging，然后运行部署脚本。

## 为节省 token 而设计

让 agent 自己操作 Termius，它只能看截图：Termius 把终端画在 canvas 上，整页 HTML 有 34 万 4 千个字符，
**命令输出却一个字都不在里面**。termius-mcp 直接读取终端的文字，只返回结果。

| 命令 | 一张截图 | termius-mcp | 节省 |
|---|---|---|---|
| `uptime` | 1,363–4,752 tokens | **55 tokens** | **96–99%** |
| `systemctl status ssh` | 1,363–4,752 tokens | **277 tokens** | **80–94%** |
| `df -h` | 1,363–4,752 tokens | **363 tokens** | **73–92%** |

- **字符少 74%。** 连续执行五条命令，每次都重读整个标签页要 98,314 个字符，termius-mcp 只返回 25,225 个。
- **只留重点。** 颜色控制码、重复的空行、提示符和命令回显都会去掉。
- **长输出有上限。** 最多返回 200 行，保留开头和结尾，并注明省略了几行。

以上在真实主机上测量；[测量方法与限制](docs/how-it-works.md#token-use)（英文）。

| | |
|---|---|
| 平台 | macOS，在 Termius 10.1.3 上测试过 |
| 支持的工具 | Claude Code、Codex 和其他 MCP 客户端 |
| 需要先安装 | [uv](https://docs.astral.sh/uv/) |

> [!WARNING]
> Termius 必须开着调试端口才能使用。开启期间，**这台 Mac 上的任何程序都能读到你解密后的主机、密码和私钥**。
> 使用前请先读 [SECURITY.md](SECURITY.md)（英文），用完后正常重启 Termius。

本项目依赖 Termius 未公开的内部结构，Termius 更新后可能失效。这不是 Termius 官方产品。

## 安装

**1. 用调试端口重新启动 Termius。** 这会断开当前的连接，请先保存好工作。

```bash
osascript -e 'quit app "Termius"'; sleep 2
open -na Termius --args --remote-debugging-port=9222
```

**2. 把 server 添加到你的 AI 工具。**

Claude Code 插件（在 Claude Code 里输入）：

```text
/plugin install termius-mcp --marketplace deltaguita/termius-mcp
```

Claude Code，不用插件：

```bash
claude mcp add termius -s user -- uvx --from git+https://github.com/deltaguita/termius-mcp termius-mcp
```

Codex（`~/.codex/config.toml`）：

```toml
[mcp_servers.termius]
command = "uvx"
args = ["--from", "git+https://github.com/deltaguita/termius-mcp", "termius-mcp"]
```

其他工具：

```json
{
  "mcpServers": {
    "termius": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/deltaguita/termius-mcp", "termius-mcp"]
    }
  }
}
```

请保留 `git+https://` 地址。本项目没有发布到 PyPI，直接运行 `uvx termius-mcp` 不会运行这份代码。

**3. 确认安装成功。** 对 agent 说：“列出我的 Termius 主机”，应该能看到你保存的主机。

## 功能

- **真正的退出码**：命令执行完会返回输出和 `exit=N`，不是看屏幕猜的。
- **一次操作多台主机**：同一条命令最多可在 20 台已保存的主机上运行，每台分别返回结果。
- **用 sudo 不用交出密码**：由 Termius 自己输入它保存的密码，agent 看不到。
- **脚本和文件**：可以运行多行脚本，大小文件都能双向传输。
- **标签页不会越积越多**：为任务打开的标签页用完就关，以前留下的也能列出来清理。
- **多个 agent 共用一个 Termius**：每个标签页只接受认领它的 agent 输入。
- **文字准确**：输出直接读自终端缓冲区，后台标签页也读得到，不靠截图或 OCR。

不能连接没有保存在 Termius 里的地址，也不能打开本地终端。

## 该用哪个工具

| 我想… | 使用 | 说明 |
|---|---|---|
| 在一台或多台主机上运行命令 | `run_on_host` | 自动连接，用完自动关闭标签页 |
| 运行多行脚本 | `run_script` | 不用处理引号 |
| 传小型文本或配置文件 | `put_file`、`get_file` | 通过终端传输，用 md5 校验 |
| 传大文件 | `sftp_put`、`sftp_get` | 除非指定，否则不会覆盖远程文件 |
| 查找主机或已打开的标签页 | `list_hosts`、`list_terminal_sessions` | 可按名称、分组、标签或 OS 搜索主机 |
| 查看保存了哪些密钥和账号 | `list_keychain` | 只列名称 |
| 读取标签页内容 | `read_terminal` | 可以只读新增的部分 |
| 在同一个 shell 里做好几步 | 先 `connect_host`，再 `run_command` | 保留当前目录和环境变量 |
| 回答提示或按 ctrl-c | `send_text`、`send_key` | |
| 使用已经打开的标签页 | `claim_terminal`、`release_terminal` | 避免其他 agent 同时输入 |
| 清理旧标签页 | `close_terminal` | 不带参数只会列出清单 |

参数、返回内容和会拒绝的情况，请看 [docs/tools.md](docs/tools.md)（英文）。

## 安全

- **执行前由你批准**：只有 `list_hosts`、`list_keychain`、`list_terminal_sessions` 和 `read_terminal`
  适合自动批准，其他工具请保留人工确认。
- **限制可用的主机**：用 `TERMIUS_CONNECT_ALLOW` 指定 agent 能打开哪些主机。
- **新的主机密钥由你决定**：agent 会报告指纹，等你确认。
- **不会盲目输入**：标签页正忙、无法确定是哪一个，或已被别人认领时，一律拒绝输入。
- **不要在 agent 正在使用的标签页里打字**：你和它的输入会混在一起。

细节请看 [SECURITY.md](SECURITY.md) 和[输入检查的工作方式](docs/how-it-works.md#input-safety-model)（英文）。

## 设置

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `TERMIUS_CONNECT_ALLOW` | 所有已保存的主机 | agent 能打开的主机名称，用逗号分隔 |
| `TERMIUS_HOSTKEY` | `ask` | 首次连接的主机密钥：`ask` 由你确认，`add` 自动接受并记住，`once` 只接受这一次。已变更的密钥一律不接受 |
| `TERMIUS_CDP_PORT` | `9222` | 调试端口 |

完整设置请看 [docs/configuration.md](docs/configuration.md)（英文）。

## 常见问题

| 看到的信息 | 处理方法 |
|---|---|
| `debug port 9222 is not open` | 退出 Termius，再按步骤 1 启动。从 Dock 打开不会开启调试端口 |
| `a first-time host-key prompt … is waiting` | 在 Termius 里核对指纹并回答提示，再让 agent 重试 |
| `tab … is blocked` | 有命令还没运行完。让 agent 发送 `ctrl-c`，或者由你自己处理完 |
| `both panes of Termius' SFTP screen are in use` | 在 Termius 的 SFTP 界面关掉其中一边 |
| Termius 更新后不能用 | [提交 issue](https://github.com/deltaguita/termius-mcp/issues) 并附上 Termius 版本 |

## 更多文档

以下文档为英文：[工具](docs/tools.md) · [设置](docs/configuration.md) · [工作原理](docs/how-it-works.md) ·
[开发](docs/development.md) · [安全](SECURITY.md) · [更新日志](CHANGELOG.md) · [MIT 许可证](LICENSE)
