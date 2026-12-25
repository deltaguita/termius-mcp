# termius-mcp

[English](README.md) · 繁體中文 · [简体中文](README.zh-CN.md)

**讓 AI agent 透過你平常用的 Termius 操作伺服器。** 不必換 SSH 工具，也不必交出帳號密碼：agent 直接在你的
Termius 分頁裡輸入指令，你全程看得到。

**而且大幅節省 token。** agent 拿到的是乾淨的文字，不是截圖：一個簡短的指令可以[省下 73–99% 的 token](#為節省-token-而設計)。

你可以這樣交代：

> 查 web-1、web-2、db-1 的磁碟用量，告訴我哪一台最吃緊。
>
> 用 sudo 重啟 web-1 的 nginx，再確認有正常起來。
>
> 把 build.tar.gz 上傳到 staging，然後執行部署腳本。

## 為節省 token 而設計

讓 agent 自己操作 Termius，它只能看截圖：Termius 把終端畫在 canvas 上，整頁 HTML 有 34 萬 4 千個字元，
**指令輸出卻一個字都不在裡面**。termius-mcp 直接讀終端的文字，只回傳結果。

| 指令 | 一張截圖 | termius-mcp | 節省 |
|---|---|---|---|
| `uptime` | 1,363–4,752 tokens | **55 tokens** | **96–99%** |
| `systemctl status ssh` | 1,363–4,752 tokens | **277 tokens** | **80–94%** |
| `df -h` | 1,363–4,752 tokens | **363 tokens** | **73–92%** |

- **字元少 74%。** 連續執行五個指令，每次都重讀整個分頁要 98,314 個字元，termius-mcp 只回傳 25,225 個。
- **只留重點。** 顏色控制碼、重複的空行、提示字元和指令回顯都會去掉。
- **長輸出有上限。** 最多回傳 200 行，保留開頭和結尾，並註明省略了幾行。

以上在真實主機上量測；[量測方法與限制](docs/how-it-works.md#token-use)（英文）。

| | |
|---|---|
| 平台 | macOS，在 Termius 10.1.3 測試過 |
| 支援的工具 | Claude Code、Codex 和其他 MCP client |
| 需要先安裝 | [uv](https://docs.astral.sh/uv/) |

> [!WARNING]
> Termius 必須開著 debug port 才能使用。開啟期間，**這台 Mac 上的任何程式都能讀到你解密後的主機、密碼和私鑰**。
> 使用前請先讀 [SECURITY.md](SECURITY.md)（英文），用完後正常重新啟動 Termius。

本專案依賴 Termius 未公開的內部結構，Termius 更新後可能失效。這不是 Termius 官方產品。

## 安裝

**1. 用 debug port 重新啟動 Termius。** 這會中斷目前的連線，請先存好工作。

```bash
osascript -e 'quit app "Termius"'; sleep 2
open -na Termius --args --remote-debugging-port=9222
```

**2. 把 server 加到你的 AI 工具。**

Claude Code plugin（在 Claude Code 裡輸入）：

```text
/plugin install termius-mcp --marketplace deltaguita/termius-mcp
```

Claude Code，不用 plugin：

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

請保留 `git+https://` 網址。本專案沒有發布到 PyPI，直接執行 `uvx termius-mcp` 不會跑到這份程式。

**3. 確認安裝成功。** 對 agent 說：「列出我的 Termius 主機」，應該會看到你儲存的主機。

## 功能

- **真正的 exit code**：指令執行完會回傳輸出和 `exit=N`，不是看畫面猜的。
- **一次操作多台主機**：同一個指令最多可跑 20 台已儲存的主機，每台各自回報結果。
- **用 sudo 不必交出密碼**：由 Termius 自己輸入它儲存的密碼，agent 看不到。
- **腳本和檔案**：可以跑多行腳本，大小檔案都能雙向傳輸。
- **分頁不會越積越多**：為任務開的分頁用完就關，以前留下的也能列出來清掉。
- **多個 agent 共用一個 Termius**：每個分頁只接受認領它的 agent 輸入。
- **文字準確**：輸出直接讀自終端機緩衝區，背景分頁也讀得到，不靠截圖或 OCR。

不能連到沒有存在 Termius 裡的位址，也不能開啟本機終端機。

## 該用哪個工具

| 我想… | 使用 | 說明 |
|---|---|---|
| 在一台或多台主機執行指令 | `run_on_host` | 自動連線，用完自動關分頁 |
| 執行多行腳本 | `run_script` | 不用處理引號 |
| 傳小型文字檔或設定檔 | `put_file`、`get_file` | 經由終端機傳輸，用 md5 核對 |
| 傳大檔案 | `sftp_put`、`sftp_get` | 除非指定，否則不會覆蓋遠端檔案 |
| 找主機或已開啟的分頁 | `list_hosts`、`list_terminal_sessions` | 可用名稱、群組、標籤或 OS 搜尋主機 |
| 查看存了哪些金鑰和帳號 | `list_keychain` | 只列名稱 |
| 讀取分頁內容 | `read_terminal` | 可以只讀新增的部分 |
| 在同一個 shell 做好幾步 | 先 `connect_host`，再 `run_command` | 保留目前目錄和環境變數 |
| 回答提示或按 ctrl-c | `send_text`、`send_key` | |
| 使用已經開著的分頁 | `claim_terminal`、`release_terminal` | 避免其他 agent 同時輸入 |
| 清理舊分頁 | `close_terminal` | 不帶參數只會列出清單 |

參數、回傳內容和會拒絕的情況，請看 [docs/tools.md](docs/tools.md)（英文）。

## 安全

- **執行前由你核准**：只有 `list_hosts`、`list_keychain`、`list_terminal_sessions` 和 `read_terminal`
  適合自動核准，其他工具請保留人工確認。
- **限制可用的主機**：用 `TERMIUS_CONNECT_ALLOW` 指定 agent 能開啟哪些主機。
- **新的 host key 由你決定**：agent 會回報指紋，等你確認。
- **不會盲目輸入**：分頁忙碌、無法確定是哪一個，或已被別人認領時，一律拒絕輸入。
- **不要在 agent 使用中的分頁打字**：你和它的輸入會混在一起。

細節請看 [SECURITY.md](SECURITY.md) 和[輸入檢查的運作方式](docs/how-it-works.md#input-safety-model)（英文）。

## 設定

| 環境變數 | 預設 | 說明 |
|---|---|---|
| `TERMIUS_CONNECT_ALLOW` | 所有已儲存的主機 | agent 能開啟的主機名稱，以逗號分隔 |
| `TERMIUS_HOSTKEY` | `ask` | 首次連線的 host key：`ask` 由你確認，`add` 自動接受並記住，`once` 只接受這次。已變更的 key 一律不接受 |
| `TERMIUS_CDP_PORT` | `9222` | Debug port |

完整設定請看 [docs/configuration.md](docs/configuration.md)（英文）。

## 疑難排解

| 看到的訊息 | 處理方式 |
|---|---|
| `debug port 9222 is not open` | 結束 Termius，再照步驟 1 啟動。從 Dock 開啟不會打開 debug port |
| `a first-time host-key prompt … is waiting` | 在 Termius 核對指紋並回答提示，再請 agent 重試 |
| `tab … is blocked` | 有指令還沒跑完。讓 agent 送出 `ctrl-c`，或由你自己處理完 |
| `both panes of Termius' SFTP screen are in use` | 在 Termius 的 SFTP 畫面關掉其中一邊 |
| Termius 更新後不能用 | [開 issue](https://github.com/deltaguita/termius-mcp/issues) 並附上 Termius 版本 |

## 更多文件

以下文件為英文：[工具](docs/tools.md) · [設定](docs/configuration.md) · [運作原理](docs/how-it-works.md) ·
[開發](docs/development.md) · [安全](SECURITY.md) · [更新紀錄](CHANGELOG.md) · [MIT 授權](LICENSE)
