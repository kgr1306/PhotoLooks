# PhotoLooks

在瀏覽器裡幫 Lightroom Classic 的照片調色。AI 看照片設計濾鏡，你用滑鼠調濃淡，滿意再寫回 Lightroom 的虛擬副本。

- **秒推薦**：加入照片後，程式依明暗和顏色馬上從濾鏡庫挑幾個。在本機算，不用 AI。
- **AI 設計濾鏡**：AI 為每張照片設計 3 個濾鏡，附上理由。
- **照參考圖調色**：給一張喜歡的圖，AI 學它的顏色和明暗，再拿成品比對修正一次。
- **濾鏡庫**：喜歡的濾鏡可以存起來，套到任何照片。內建 10 種。
- **看到的是 Lightroom 算的**：預覽由 Lightroom 匯出；拖動時先混合顯示，停手後換成實際畫面。
- **原圖不動**：只寫進它自己建立的虛擬副本，寫完會讀回確認。你手動改過的副本不會被覆蓋。

> 這是個人專案，只在 Windows 11、Lightroom Classic 16.0.1、lightroom-mcp 0.27.0 上測過。其他版本可能不能用。請先備份編目，並用測試編目試。

## 需要什麼

| 項目 | 說明 |
|---|---|
| Windows、Lightroom Classic | 目前不支援 macOS |
| [lightroom-mcp](https://github.com/Automaat/lightroom-mcp) | 讓程式操作 Lightroom 的外掛，照它的說明裝好並按「Start Server」 |
| [Node.js](https://nodejs.org/) 20 以上 | lightroom-mcp 需要 |
| [uv](https://docs.astral.sh/uv/) | 安裝 Python 與套件 |
| 一個看得懂圖片的 AI | 見下方「換成自己的 AI」 |

## 安裝

1. 下載這個專案並放到你要的資料夾。
2. 把 `config.example.json` 複製成 `config.json`，刪掉用不到的 `providers`。
3. 在 Lightroom 建一份測試編目，把它的路徑寫進 `config.json` 的 `catalogs`。**程式只會寫入這裡列出的編目。** 相對路徑從你的使用者資料夾算起。
4. 雙擊 `start.cmd`。第一次會自動安裝套件，需要幾分鐘。

`lightroom-mcp` 的位置：預設先找使用者資料夾裡的 `lightroom-mcp-main`，沒有就用 `npx` 執行 npm 套件（這個方式還沒實測）。要自己指定，就在 `config.json` 加：

```json
"lightroom_mcp": ["node", "D:/tools/lightroom-mcp/server/dist/index.js"]
```

## 使用

1. 開 Lightroom 的測試編目，匯入照片。
2. 雙擊 `start.cmd`，瀏覽器會打開介面。黑色視窗要留著。
3. 在 Lightroom 選 1–10 張照片，再到介面點左上角的檔名 →「加入 Lightroom 選取的照片」。
4. 先看「秒推薦」；想要更適合這張的，按「請 AI 設計」；或到「模仿一張圖的風格」分頁選一張圖，按「照參考圖調色」。
5. 拖右邊的方盤（左右是色彩、上下是色調）和濃度滑桿。
   在大圖上長按左鍵會顯示原圖，放開就回到調色結果。
6. 按「套用到 Lightroom」。結果在名稱開頭是 `PL-WORK-` 的虛擬副本。
7. 用完按右上角「關閉」。

Lightroom 裡另外會有 `PL-RENDER-` 開頭的副本，是用來算預覽的，請不要改它。

## 換成自己的 AI

在 `config.json` 的 `providers` 設定，介面的「AI」選單就會出現。內建 `claude` 和 `codex`，設成 `null` 就是停用。

| type | 適用 | 必填 |
|---|---|---|
| `claude` | Claude Code 命令列工具，先執行 `claude auth login` | 無 |
| `codex` | Codex 命令列工具，先執行 `codex login` | 無 |
| `openai` | 任何 OpenAI 相容的服務，包括雲端 API，以及 Ollama、LM Studio 等本機服務 | `base_url`、`model` |
| `command` | 你自己寫的程式 | `command` |

- 模型一定要**看得懂圖片**，而且能輸出 JSON。
- **金鑰不要寫進 `config.json`。** 在 Windows 的「編輯您的帳戶的環境變數」新增一個變數，再把變數名稱填在 `api_key_env`。設定後要重新開啟 `start.cmd`。
- 服務不支援 JSON Schema 時，把 `json_mode` 改成 `object` 或 `none`。服務需要其他參數時，寫在 `extra`。
- 目前只有 `claude` 實際調過照片；`openai` 和 `command` 用模擬服務測過，`codex` 還沒實際呼叫過。

### 自己寫程式（`command`）

程式會在一個暫存資料夾裡執行：

- 圖片：`photo.jpg`；參考圖調色時多 `reference.jpg`，第二輪再多 `result.jpg`。
- 輸出格式：`schema.json`。
- 要求：從標準輸入（UTF-8）讀取。
- 回答：把符合 `schema.json` 的 JSON 印到標準輸出。

回答不合規則時，程式會附上錯誤原因再問一次。

### 告訴 AI 你的喜好

新增 `taste.md`，用一般文字寫你喜歡和不喜歡的感覺，每次推薦都會附上。沒有這個檔就用中性的預設。

## 隱私

- 介面只在本機（127.0.0.1）開啟，別台電腦連不進來。
- 秒推薦在本機計算，不會傳出照片。按下「請 AI 設計」或「照參考圖調色」並確認後，才會把長邊 1000px 的縮圖傳給你選的 AI。不含檔名和拍攝資訊。
- `config.json`、`taste.md`、存下的濾鏡（`looks/`）、照片預覽和工作紀錄都不進 Git。

## 遇到問題

- **連不上 Lightroom**：確認它開著、外掛已啟動、沒有對話框擋住，再點一下它的視窗。
- **目前編目不在寫入白名單**：開著的編目和 `catalogs` 寫的不同。
- **被改過**：你在 Lightroom 動過那張副本，依畫面的選項處理。
- **匯出卡住**：有 AI 蒙版的舊照片可能跳出「建議的 AI 更新」，到 Lightroom 選不更新。

## 開發

```powershell
uv sync
uv run pytest
git config core.hooksPath .githooks
```

## 授權

[MIT](LICENSE)。本專案與 Adobe、Anthropic、OpenAI 無關。
