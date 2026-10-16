# LLM 介面（`dplan.llm`）

## 功能

所有 LLM 呼叫都經過同一個介面 `LLMClient`。換模型或換供應商只要改 `config/settings.yaml`，不用改呼叫端的程式。

| 組件 | 作用 |
|---|---|
| `LLMClient.generate_structured(prompt, schema)` | 送出提示詞，要求回傳符合 Pydantic `schema` 的 JSON，驗證後回傳物件 |
| `GeminiClient` | Gemini 的實作，支援 Vertex AI 和 API key 兩種認證 |
| `FakeLLMClient` | 測試用，依序回傳事先準備好的答案，不會真的呼叫 API |
| `dplan.prompts` | 從 `prompts/` 資料夾讀取提示詞模板，並用 `$名稱` 填入變數 |

固定規則：temperature 一律是 0，只接受 structured output（不解析自由文字），並記錄 token 用量給 `agent_metadata`。

**讀不出來的答案也會重問：** 模型偶爾會把數字寫成一長串 `0000…`，答案被截斷、JSON 不完整。每次呼叫的輸出上限是思考預算 + 16,384 token，失控的輸出會早點被截斷；`ask_checked` 把這種答案當成一次被退回，附上「數字最多 4 位小數」的提醒重問。因為 temperature 是 0，原封不動重問只會得到一樣的結果，所以一定要改提示詞。讀不出來的那次呼叫沒有 token 紀錄，不會算進 `agent_metadata`。

**思考（thinking）：** 預設不思考、直接作答。需要算數的階段可以在 `config/settings.yaml` 的 `llm.thinking_budget` 給思考預算，例如 `decision: 4096`（目前只開給 DecisionModule，因為它要把十幾筆權重變化加總、對上現金額度）。思考 token 算在輸出 token 裡計費；實測 DecisionModule 每次多用約 2,000–3,000 個輸出 token，但通常一次就通過。呼叫時用 `stage=` 指定階段名稱（`market_view`、`inferences`、`decision`），`ask_checked` 會自動帶上。

## 怎麼用

```python
from dplan.llm import make_client
from dplan.prompts import render_prompt
from dplan.settings import load_settings

client = make_client(load_settings().llm)
result = client.generate_structured(render_prompt("ping", echo="hi"), MySchema)

result.output          # MySchema 物件，已經驗證過
result.input_tokens    # 給 agent_metadata 用
result.model_version
```

完整範例見 `scripts/demo_llm.py`：預設離線執行（`FakeLLMClient`），加 `--live` 改呼叫真實模型。

## 第一次設定（Vertex AI）

1. 安裝 [Google Cloud CLI](https://cloud.google.com/sdk/docs/install)，然後登入：
   ```powershell
   gcloud auth application-default login
   ```
2. 在 GCP 專案上啟用 Vertex AI API，並把比賽的 Token credit 兌換到這個專案的帳單帳戶。
3. 在 `config/settings.yaml` 填入 `llm.gemini.project`（GCP 專案 ID）。
4. 列出可用的模型，挑一個填進 `llm.model`：
   ```powershell
   python -m dplan.llm --list-models
   ```
5. 測試連線：
   ```powershell
   python -m dplan.llm --ping
   ```
   看到 `OK: structured output works` 就代表接好了。

想先用 API key 試，就把 `backend` 改成 `api_key`，並設定環境變數 `GOOGLE_API_KEY`。

## 注意

- **錯誤分三種：**
  - `LLMConfigError`：設定或認證有問題。
  - `LLMResponseError`：模型有回應，但格式不符合 schema。
  - `LLMError`：其他呼叫失敗。
- **自動重試只針對暫時性的錯誤：** 流量限制（429）和伺服器錯誤（5xx）會等待後重試，最多 3 次。其他錯誤直接拋出，由 pipeline 決定怎麼處理。
- **改模型或提示詞就是改程式碼：** 必須 commit，這樣 `code_version` 才會跟著變。
- **真實連線測試預設跳過：** 設定 `DPLAN_LIVE_LLM=1` 後執行 `pytest` 才會跑。
