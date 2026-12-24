# termius-mcp

[English](README.md) · [安裝](#安裝) · [安全說明（英文）](SECURITY.md) · [更新紀錄（英文）](CHANGELOG.md)

**讓 AI agent 透過你平常用的 Termius 操作伺服器。** 不必換 SSH 工具，也不必交出帳號密碼：
agent 直接在你的 Termius 分頁裡輸入指令，你全程看得到。

你可以這樣交代：

> 查 web-1、web-2、db-1 的磁碟用量，告訴我哪一台最吃緊。
>
> 用 sudo 重啟 web-1 的 nginx，再確認有正常起來。
>
> 在 staging 跑這個腳本，告訴我 exit code。

## 特色

- **真正的 exit code**：指令執行完會回傳輸出和 `exit=N`，不是看畫面猜的。
- **一次操作多台主機**：同一個指令最多可跑 20 台已儲存的主機，每台各自回報結果。
- **用 sudo 不必交出密碼**：由 Termius 自己輸入它儲存的密碼，agent 和這個 server 都看不到。
- **腳本和檔案**：可以直接跑多行腳本，也可以雙向傳檔並比對 md5。
- **多個 agent 共用一個 Termius**：每個分頁只接受認領它的 agent 輸入。

只能連到 Termius 裡已儲存的主機，agent 不能自己指定位址。文字直接讀自終端機緩衝區，不靠截圖或 OCR。

> **使用前請先讀 [SECURITY.md](SECURITY.md)。** Termius 必須開啟 debug port 才能使用。開啟期間，
> 這台電腦上的任何程式都能讀到你解密後的主機、密碼和私鑰。

僅支援 macOS，在 Termius 10.1.3 驗證過，不會阻擋其他版本。這個專案依賴 Termius 未公開的內部結構，
Termius 更新後可能失效。本專案不是 Termius 官方產品。

## 安裝

需要先安裝 [uv](https://docs.astral.sh/uv/)。

1. 用 debug port 重新啟動 Termius。這會中斷目前的連線，請先存好工作：

   ```bash
   osascript -e 'quit app "Termius"'; sleep 2
   open -na Termius --args --remote-debugging-port=9222
   ```

   用完後結束 Termius 再正常開啟，就會關閉 debug port。

2. 把 server 加到你的 AI 工具。

   **Claude Code plugin**（在 Claude Code 裡輸入）：

   ```
   /plugin install termius-mcp --marketplace deltaguita/termius-mcp
   ```

   **Claude Code，不用 plugin：**

   ```bash
   claude mcp add termius -s user -- uvx --from git+https://github.com/deltaguita/termius-mcp termius-mcp
   ```

   **Codex**（`~/.codex/config.toml`）：

   ```toml
   [mcp_servers.termius]
   command = "uvx"
   args = ["--from", "git+https://github.com/deltaguita/termius-mcp", "termius-mcp"]
   ```

   請保留 `git+https://` 網址。本專案沒有發布到 PyPI，直接執行 `uvx termius-mcp` 不會跑到這份程式。

3. 只對讀取類工具（`list_*`、`read_terminal`）設定自動核准。會輸入或執行指令的工具請保留人工確認。

## 常用設定

| 環境變數 | 預設 | 說明 |
|---|---|---|
| `TERMIUS_CDP_PORT` | `9222` | Debug port |
| `TERMIUS_HOSTKEY` | `ask` | 首次連線的 host key：`ask` 回報指紋、由你在 Termius 確認；`add` 自動接受並記住；`once` 只接受這次。已變更的 key 一律不接受 |
| `TERMIUS_CONNECT_ALLOW` | 未設定 | 限制 agent 能開啟的主機，以逗號分隔主機名稱；未設定則允許所有已儲存的主機 |

完整的工具清單、設定和安全機制請看[英文 README](README.md)。
