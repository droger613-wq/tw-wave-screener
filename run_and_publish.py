# -*- coding: utf-8 -*-
"""執行造浪多空轉折掃描 (v1 或 v2)，並將精簡排行榜發佈至 docs/ 供 GitHub Pages 與 Gemini 讀取。"""
import argparse
import datetime
import os
import re
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TZ_TAIPEI = datetime.timezone(datetime.timedelta(hours=8))


def parse_report(output_text, version):
    """從腳本標準輸出擷取檔頭資訊、市場寬度與完整排行榜。"""
    lines = output_text.splitlines()

    # 1. 擷取【造浪多空轉折】標頭至第一段空行（含資料日、比對基準、市場寬度摘要）
    header_lines = []
    in_header = False
    data_date = ""
    for line in lines:
        s = line.strip()
        if not in_header:
            if s == "【造浪多空轉折】":
                in_header = True
            continue
        if s.startswith("資料日："):
            data_date = s.split("資料日：", 1)[1].strip()
        if s == "" and header_lines:
            break
        # 若 v1 沒有空行就接第一檔股票（數字開頭），及時停止
        if re.match(r"^\d{4}\s", s) and "｜" in s:
            break
        header_lines.append(line)

    # 2. 擷取 🏆 今日完整排行榜 🏆 至 ✅ 全市場之前
    board_lines = []
    in_board = False
    for line in lines:
        s = line.strip()
        if not in_board:
            if "🏆 今日完整排行榜 🏆" in s:
                in_board = True
            continue
        if s.startswith("===="):
            continue
        if s.startswith("✅ 全市場"):
            break
        board_lines.append(line)

    if not board_lines:
        raise ValueError(f"無法從 {version} 輸出中解析出「🏆 今日完整排行榜 🏆」區塊")

    if not data_date:
        m = re.search(r"資料日[：:]\s*(\d{4}-\d{2}-\d{2})", output_text)
        data_date = m.group(1) if m else datetime.datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d")

    return {
        "data_date": data_date,
        "header_lines": header_lines,
        "board_lines": board_lines,
    }


def _extract_meta(md_path):
    """從現有 *_latest.md 讀取資料日與更新時間，更新另一版時不覆蓋既有時間。"""
    if not os.path.exists(md_path):
        return "尚未產出", "-"
    data_date, updated_at = "未知", "-"
    with open(md_path, encoding="utf-8") as fh:
        for _ in range(15):
            line = fh.readline()
            if not line:
                break
            if line.startswith("- **資料日**："):
                data_date = line.split("：", 1)[1].strip()
            elif line.startswith("- **更新時間（台灣時間）**："):
                updated_at = line.split("：", 1)[1].strip()
    return data_date, updated_at


def update_index_html(docs_dir):
    v1_date, v1_upd = _extract_meta(os.path.join(docs_dir, "v1_latest.md"))
    v2_date, v2_upd = _extract_meta(os.path.join(docs_dir, "v2_latest.md"))

    html = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>台股造浪多空轉折每日報表</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; max-width: 720px; margin: 40px auto; padding: 0 20px; line-height: 1.6; color: #222; }}
    h1 {{ border-bottom: 2px solid #eee; padding-bottom: 10px; }}
    .card {{ border: 1px solid #ddd; border-radius: 8px; padding: 16px 20px; margin: 16px 0; background: #fafafa; }}
    .card h2 {{ margin-top: 0; font-size: 1.2em; }}
    a {{ color: #0969da; text-decoration: none; font-weight: 600; }}
    a:hover {{ text-decoration: underline; }}
    .meta {{ color: #555; font-size: 0.95em; }}
  </style>
</head>
<body>
  <h1>台股【造浪多空轉折】雲端每日報表</h1>
  <p>本頁面由 GitHub Actions 每個交易日定時產出，供 Gemini 網頁版「任務」直接讀取分析。</p>

  <div class="card">
    <h2>📈 v1 寬鬆版（週一至五 16:30 更新）</h2>
    <p class="meta">最新資料日：{v1_date} ｜ 更新時間：{v1_upd}</p>
    <p><a href="./v1_latest.md">開啟 v1_latest.md</a></p>
  </div>

  <div class="card">
    <h2>🚀 v2 升級版含籌碼（週一至五 21:30 更新）</h2>
    <p class="meta">最新資料日：{v2_date} ｜ 更新時間：{v2_upd}</p>
    <p><a href="./v2_latest.md">開啟 v2_latest.md</a></p>
  </div>
</body>
</html>
"""
    with open(os.path.join(docs_dir, "index.html"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(html)


def publish_from_output(version, output_text, base_dir=BASE_DIR):
    parsed = parse_report(output_text, version)
    docs_dir = os.path.join(base_dir, "docs")
    os.makedirs(docs_dir, exist_ok=True)

    now_tst = datetime.datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")
    title = (
        "台股【造浪多空轉折】v1 寬鬆版每日報表"
        if version == "v1"
        else "台股【造浪多空轉折】v2 升級版每日報表（含市場寬度・信用・三大法人）"
    )

    md_parts = [
        f"# {title}",
        "",
        f"- **版本**：`{version}`",
        f"- **資料日**：{parsed['data_date']}",
        f"- **更新時間（台灣時間）**：{now_tst}",
        "",
        "## 基本資訊與市場寬度",
        "",
        "```text",
        *parsed["header_lines"],
        "```",
        "",
        "## 今日完整排行榜",
        "",
        *parsed["board_lines"],
        "",
    ]

    md_path = os.path.join(docs_dir, f"{version}_latest.md")
    with open(md_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(md_parts))

    update_index_html(docs_dir)
    return md_path, parsed["data_date"]


def main():
    parser = argparse.ArgumentParser(description="執行造浪掃描並更新 docs/ 最新 Markdown 報表")
    parser.add_argument("--version", required=True, choices=("v1", "v2"), help="選擇掃描版本")
    parser.add_argument("--date", default=None, help="指定資料日 YYYY-MM-DD（選填）")
    args = parser.parse_args()

    script_path = os.path.join(BASE_DIR, args.version, "scripts", "wave_screener.py")
    cmd = [sys.executable, script_path]
    if args.date:
        cmd.extend(["--date", args.date])

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.stdout:
        print(proc.stdout)
    if proc.stderr:
        print(proc.stderr, file=sys.stderr)

    if proc.returncode != 0:
        sys.exit(proc.returncode)

    md_path, data_date = publish_from_output(args.version, proc.stdout)
    print(f"✅ 已發布 {args.version} 報表 ({data_date}) 至：{md_path}")


if __name__ == "__main__":
    main()
