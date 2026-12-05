# LINE 群組 AI 聊天機器人（自己做）

把一個 AI 拉進 LINE 群組，三個人一起聊天。做法：開一個 LINE 官方帳號當機器人，
後面接 Claude 或 ChatGPT 的 API，訊息透過 webhook 傳回來、AI 回完再用 reply token 送回去。

**先知道的三件事**
- 2024 年 9 月之後，Messaging API 頻道不能直接在 Developers Console 開，必須先建 LINE 官方帳號、再從官方帳號管理後台啟用 Messaging API，頻道會自動產生。
- 一個群組一次只能有一個官方帳號；想換機器人要先把舊的踢掉。
- 用 reply token 回覆的訊息是免費的，不計入官方帳號每月訊息額度（免費方案每月 200 則是算「主動推播」的）。只有你自己花錢買 AI API 的用量要付費，閒聊的話一個月通常幾十塊台幣。

---

## 第一步：在 LINE 後台建官方帳號、開 Messaging API

1. 到 [LINE Official Account Manager](https://manager.line.biz/)，用 LINE Business ID 登入，建立官方帳號（名字就是機器人在群組裡顯示的名字，頭像之後也可以換）。
2. 進該帳號 → 設定 → Messaging API → 點「啟用 Messaging API」，選一個 Provider（沒有就新建一個，名字隨便取）。啟用後頻道就自動建立了。
3. 到 [LINE Developers Console](https://developers.line.biz/console/)，打開剛剛的 Provider 和頻道：
   - **Basic settings** 頁面，複製 **Channel secret**。
   - **Messaging API** 頁面，滑到最下面，點 **Issue** 發一組 **Channel access token（long-lived）**，複製起來。
   - 同一頁找到 **Allow bot to join group chats**，打開（預設是關的，沒開就邀不進群組）。
   - 官方帳號管理後台 → 設定 → 回應設定，把**問候訊息**和**自動回應訊息**都關掉，不然它們會搶在你的機器人前面回話。
4. 這兩個金鑰（Channel secret、Channel access token）跟密碼一樣重要，**不要貼在聊天室、不要傳上 GitHub**。

## 第二步：拿一組 AI API 金鑰（二選一）

- **Claude（推薦，中文聊天自然）**：到 [console.anthropic.com](https://console.anthropic.com/) 註冊、儲值一點額度，建立 API key。
- **ChatGPT**：到 [platform.openai.com](https://platform.openai.com/) 同樣建立 API key 並儲值。
- 兩家都是用多少付多少，群組閒聊的量很小。`app.py` 預設走 Claude，改 `AI_PROVIDER=openai` 就換邊。

## 第三步：把程式部署上網（要有一個公開的 HTTPS 網址）

最簡單是 Render 免費方案：

1. 把這個資料夾推上你自己的 GitHub repo。
2. 到 [Render](https://render.com/) → New → Blueprint，貼上 repo 連結（它會讀 `render.yaml`）。
3. 部署完成後，在 Render 的 **Environment** 頁面填入 `.env.example` 裡的變數（照著填，不要把值寫進程式碼）。
4. 記下 Render 給你的網址，例如 `https://line-ai-bot-xxxx.onrender.com`，webhook 就用 `https://line-ai-bot-xxxx.onrender.com/callback`。

**注意冷啟動問題**：Render 免費方案閒置會休眠，LINE 送訊息來時要等它醒來（約 30–60 秒），可能超過 reply token 的有效時間而回覆失敗。測試階段沒關係；要正式長期用，建議升級成付費方案（約每月 7 美元起，機器一直醒著），或改用 Railway、Fly.io、家裡的電腦／NAS 24 小時開著。也可以先用 [ngrok](https://ngrok.com/) 在本機測試。

本機測試：
```bash
pip install -r requirements.txt
cp .env.example .env   # 填好金鑰
python app.py          # 跑在 http://localhost:8000
```

## 第四步：把 webhook 接上 LINE，驗證通過

1. 回到 Developers Console → 頻道 → **Messaging API** 頁面，**Webhook URL** 填 `https://你的網址/callback`，按 **Update**。
2. 按 **Verify**：LINE 會送一個空的測試請求，你的伺服器回 200 就顯示 Success。
3. 打開 **Use webhook**。
4. 如果 Verify 失敗，先看伺服器的 log：常見原因是金鑰沒填、網址打錯、或是伺服器還在睡覺（免費方案冷啟動）。

## 第五步：邀進群組，開始聊天

1. 在 Messaging API 頁面掃 QR code，把機器人加為好友，先一對一傳一句話測試它會不會回。
2. 在 LINE 群組裡點邀請成員，把機器人邀進來。
3. 群組裡要 **@機器人** 它才會回（不然它會對每一句都接話，太吵）。一對一則是每句都回。
4. 覺得它話太多或太少，改 `.env` 裡的 `SYSTEM_PROMPT`，重部署就好。

## 檔案說明

| 檔案 | 用途 |
|---|---|
| `app.py` | 全部邏輯：驗簽名、收訊息、問 AI、回覆；群組只回 @，一對一全回 |
| `requirements.txt` | Flask、requests、gunicorn |
| `.env.example` | 環境變數範本，複製成 `.env` 後填入 |
| `render.yaml` | Render 一鍵部署設定 |
| `README.md` | 就是這份說明 |

## 常見問題

- **機器人進群組後完全不回話**：先檢查「Allow bot to join group chats」有沒有開、Use webhook 有沒有開、Verify 有沒有成功；再看伺服器 log 有沒有收到 LINE 的請求。
- **一對一會回，群組不會回**：群組一定要 @ 它。LINE 送來的訊息裡有 mention 資料，`app.py` 就是靠 `isSelf` 判斷。
- **回覆有時候漏掉**：通常是伺服器冷啟動太慢，reply token 過期。參考第三步的說明換成一直醒著的主機。
- **對話紀錄會不會外流**：訊息會經過你的伺服器和你選的 AI 服務商（Anthropic 或 OpenAI）。不要拿來聊密碼、帳號這類東西；`app.py` 的對話紀錄只放記憶體，重開就清空。
