# 台股【造浪多空轉折】雲端自動化專案（GitHub Actions + GitHub Pages）

本專案將本機的 `/wave_screener` (v1) 與 `/wave_screener_v2` (v2) 打包為可在 GitHub Actions 定時自動執行的雲端架構，並將精簡報表輸出至 `docs/`，讓 **Gemini 網頁版「任務（Tasks）」** 能定時讀取與進行進階新聞分析。

---

## ⏰ 雲端排程時間（週一至週五）

|排程工作|台灣時間|UTC Cron|產出報表|內容說明|
| :--- | :---: | :---: | :--- | :--- |
|**v1 寬鬆版**|16:30|`30 8 * * 1-5`|`docs/v1_latest.md`|盤後技術面排行榜＋寬鬆底部突破（多3）名單|
|**v2 升級版**|21:30|`30 13 * * 1-5`|`docs/v2_latest.md`|嚴格量價防假突破＋市場寬度＋三大法人與融資融券（晚間皆已齊全）|

---

## 🚀 3 步驟完成 GitHub 上線

### 步驟 1：建立 GitHub Repository
1. 登入您的 GitHub，點擊右上角 `+` → **New repository**。
2. 輸入 Repository 名稱（例如 `tw-wave-screener`）。
3. 權限建議選 **Public**（免費版 GitHub Pages 須為 Public，且 Gemini 網頁版才可直接讀取；報表僅含公開台股技術面與法人榜單）。
4. **不要勾選** Add a README / .gitignore，直接建立。

### 步驟 2：將本專案推送至 GitHub
在終端機切換至本專案目錄並推送（將 `<您的帳號>` 與 `<repo名稱>` 換成實際名稱）：
```bash
cd C:\Users\pc2\.gemini\antigravity\scratch\tw-wave-screener
git remote add origin https://github.com/<您的帳號>/<repo名稱>.git
git push -u origin main
```

### 步驟 3：開啟 GitHub Pages 與確認 Actions 權限
1. 進入該 GitHub Repo 的 **Settings → Pages**：
   - **Source**：`Deploy from a branch`
   - **Branch**：`main`，資料夾選 **`/docs`** → 點 **Save**。
2. 進入 **Settings → Actions → General**，確認最下方 **Workflow permissions** 選擇 **Read and write permissions** → 點 **Save**（讓每日掃描結果可以自動寫回 Repo）。
3. 約 1 分鐘後，即可於瀏覽器打開：
   - 首頁：`https://<您的帳號>.github.io/<repo名稱>/`
   - v1 報表：`https://<您的帳號>.github.io/<repo名稱>/v1_latest.md`
   - v2 報表：`https://<您的帳號>.github.io/<repo名稱>/v2_latest.md`

> 💡 **手動測試**：在 Repo 上方點 **Actions** → 選 `Daily Wave Screener v2 (21:30 TST)` → 點右上角 **Run workflow** 即可立即測試執行！

---

## 🤖 Gemini 網頁版「任務」設定範本

打開 [Gemini 網頁版](https://gemini.google.com/app)，輸入框下方切換為 **「任務（Tasks）」**，直接貼上以下任一指令建立排程（記得替換為您的 GitHub Pages 網址）：

### 1. 週一至五 16:45（看 v1 盤後初篩）
> 每個週一至週五下午 16:45，請讀取 `https://<您的帳號>.github.io/<repo名稱>/v1_latest.md` 的內容。整理今日多方與空方 Top 10 的名次變化，列出「底部突破轉強 (多3)」與「加速噴出 (多6)」名單，並挑選其中 3~5 檔有族群效應或焦點題材的個股，搜尋今日盤後新聞簡述轉強原因。若資料日不是今日（例如休市），僅簡短回報休市即可。

### 2. 週一至五 21:45（看 v2 嚴選＋全套籌碼，最推薦）
> 每個週一至週五晚上 21:45，請讀取 `https://<您的帳號>.github.io/<repo名稱>/v2_latest.md` 的內容。
> 1. 摘要今日「市場寬度與體質」（站上 20MA 比例、多空分布變化）。
> 2. 列出「底部突破轉強 (多3)」與「加速噴出 (多6)」全部標的及法人/融資券籌碼。
> 3. 從多方 Top 10 中，重點標註具備「🏦土洋合買」、「🔥法人連買」或「🔄融券回補」且融資未暴增的強勢股，並搜尋這些標的當天的最新新聞或法人動向，最後標註同時出現「⚠法人出貨」需留意追高風險的個股。
