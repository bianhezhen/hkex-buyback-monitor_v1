# HKEX Buyback Monitor — 港股回购公告监控

自动抓取 **港交所股份购回报表（Share Buyback Reports）** 的监控工具。从 HKEX 披露易拉取指定港股或全市场的回购公告，解析 FF305「翌日披露報表」PDF 的回购明细字段，按滚动窗口生成去重的 HTML 报告并可选发送邮件。

[本地报告首页](docs/index.html) · [GitHub Pages 上线步骤](#github-pages-上线步骤) · [配置每日邮件和自选股](#github-actions-定时推送)

参考工程：
- `hkex-monitor-main/` — 权益披露 DI 监控，复用邮件/模板样式
- `annual_report/reports_downloader_buyback_latest.py` + `hkex/HKEXDownloader.py` — HKEX 回购查询参数（`t1code=50000, t2code=50100, t2Gcode=-2`）

---

## 功能概览

| 脚本 | 用途 | 数据源 | 输出 |
|---|---|---|---|
| `run_latest.py` | 每日增量邮件推送（`news_id` 去重） | HKEX 搜索 API | 邮件（SMTP） |
| `send_buyback_mail.py` | 监控 `tickers.txt`，命中即发邮件（摘要 + PDF 详情） | HKEX 搜索 API + PDF | 邮件（SMTP） |
| `generate_html.py` | 按 `tickers.txt` 监控名单抓取，生成摘要 HTML | HKEX 搜索 API | HTML 文件 |
| `generate_all_html.py` | **全市场**一次抓取（`stockId=-1`），秒级 | HKEX 搜索 API（单次请求） | HTML 文件 |
| `generate_detail_html.py` | 下载每个公告 PDF，**解析回购明细字段** | HKEX 搜索 API + PDF | HTML 文件 |

---

## 项目结构

```
hkex-buyback-monitor/
├── fetch_buyback.py          # HKEX 搜索 API 客户端（stockId + titleSearchServlet）
├── parse_buyback_pdf.py      # FF305 翌日披露報表 PDF 解析
├── send_email.py             # HTML 摘要渲染 + 163 SMTP
├── run_latest.py             # 每日增量推送入口（滚动窗口 + news_id 去重）
├── send_buyback_mail.py      # tickers.txt 监控邮件（摘要 + 最新 PDF 详情）
├── generate_html.py          # 摘要 HTML（按 tickers.txt）
├── generate_all_html.py      # 摘要 HTML（全市场）
├── generate_detail_html.py   # 详情 HTML（PDF 解析后）
├── tickers.txt               # 本地自选股，Git 忽略
├── requirements.txt          # httpx + backoff + pdfplumber
├── docs/                     # Pages 首页和两份指定的 HTML 报告
├── data/
│   └── previous_data.json    # 本地去重状态，Git 忽略
└── .github/workflows/
    ├── pages.yml             # 发布静态报告
    └── run_daily.yml         # 自选股增量邮件
```

> 新报告默认写到 `~/HK_Reports/hkex-buyback-monitor/`，可用 `-o` 指定路径。生成报告不会自动替换已发布的快照。

---

## 数据来源

- **搜索接口**：`https://www1.hkexnews.hk/search/titleSearchServlet.do`
  - 回购专用参数：`t1code=50000, t2code=50100, t2Gcode=-2`（取自 `HKEXDownloader.py :: HKParams.BUYBACK_PARAMS`）
  - `stockId=<id>` → 按股票过滤；`stockId=-1` → 全市场一次拉取
- **stockId 解析**：`https://www1.hkexnews.hk/search/prefix.do`（JSONP）
- **PDF 下载**：`https://www1.hkexnews.hk{FILE_LINK}`（各公告的 FILE_LINK 字段）
- **PDF 解析**：`pdfplumber` 提取文本 → 正则匹配 FF305 表单字段

---

## 安装

```bash
pip install -r requirements.txt
```

`requirements.txt` 内容：
```
httpx>=0.27
backoff>=2.2
pdfplumber>=0.10
```

---

## 配置

### 1. 监控股票名单 — `tickers.txt`

首次克隆后，在根目录创建 `tickers.txt`。每行一个港股代码（自动补零为 5 位），`#` 开头为注释：

```
00700
09988
03306
02020
09633
```

> `generate_all_html.py` 不使用此文件，它直接拉全市场。

### 2. 邮件 SMTP

本地发送使用 163 邮箱的 SMTP 服务。将发件地址设为环境变量 `HKEX_EMAIL_SENDER`，或写入项目根目录的 `.email_sender.local`（仅一行邮箱地址，已由 Git 忽略）。环境变量优先。

- `HKEX_EMAIL_PASS` 填写 SMTP 授权码，使用环境变量传入。
- `HKEX_EMAIL_RECEIVERS` 可选，多个地址用英文逗号分隔。留空时发给自己。
- 生成 HTML 和发布 Pages 无需配置邮箱。GitHub 上的定时任务使用独立的 [Actions Secrets](#github-actions-定时推送)。

---

## 使用方法

### 1. `run_latest.py` — 每日增量邮件（全市场 / 指定 ticker，含去重）

默认看回最近 1 天的公告，和 `data/previous_data.json` 做 `news_id` 去重后发邮件。

```bash
# 最近 1 天（昨日新公告，默认）
python3 run_latest.py

# 最近 3 天
python3 run_latest.py 3

# 最近 7 天
python3 run_latest.py 7

# 跳过去重、强制发送窗口内全部公告
python3 run_latest.py 7 --all
```

按[邮件 SMTP](#2-邮件-smtp)配置邮箱。可用 `TICKERS_FILE` 覆盖本地 `tickers.txt` 路径。

### 2. `send_buyback_mail.py` — 监控名单邮件（摘要 + 最新 PDF 详情）

仅在 `tickers.txt` 内命中回购时发邮件；邮件正文包含摘要表，并追加每只股票**最新日期**那条公告的 FF305 详情表（复用 `generate_detail_html.py` 的渲染）。

```bash
# 默认最近 1 天，命中才发
python3 send_buyback_mail.py

# 最近 1 天（显式）
python3 send_buyback_mail.py --days 1

# 最近 7 天
python3 send_buyback_mail.py --days 7

# 无命中也强制发一封空摘要（测试 SMTP 时用）
python3 send_buyback_mail.py --force-send
```

**行为**：
- 无命中 → 直接 `return`，不发邮件（不像 `run_latest.py` 需要维护去重）
- 命中 → 汇总表 + 每只股票最新公告的 PDF 明细一起发
- 不使用 `previous_data.json`，每次都按时间窗口判断

### 3. `generate_html.py` — 摘要 HTML（监控名单模式）

按 `tickers.txt` 逐只查询，适合有明确关注名单场景。并发抓取，默认 20 worker / 10 rps。CLI 与 `generate_detail_html.py` / `generate_all_html.py` 对齐，默认窗口为**本年至今（YTD）**。

```bash
# 默认：YTD（本年 1/1 → 今天），全部 tickers.txt
python3 generate_html.py

# 指定股票（位置参数可多只）
python3 generate_html.py 00700
python3 generate_html.py 00700 09988 03306

# 最近 30 天滚动
python3 generate_html.py --days 30
python3 generate_html.py --days 30 00700 09988

# 显式起止日期
python3 generate_html.py --start 2026-01-01 --end 2026-04-11
python3 generate_html.py --start 2026-03-01 00700

# 自定义输出路径
python3 generate_html.py --days 7 -o mine.html
python3 generate_html.py --start 2026-01-01 00700 -o tencent.html
```

**参数优先级**：`--days` > `--start` > 默认 `YTD`。`--end` 缺省为今天。
**支持的日期格式**：`YYYY-MM-DD` / `YYYY/MM/DD` / `YYYYMMDD`。

默认输出：`~/HK_Reports/hkex-buyback-monitor/hkex_buyback_{START}_{END}.html`

### 4. `generate_all_html.py` — 摘要 HTML（全市场模式）

**一次 HTTP 请求**拉取窗口内全市场回购公告，秒级完成，适合不限股票池的日常巡检。CLI 与 `generate_detail_html.py` 对齐，默认窗口为**本年至今（YTD）**。

```bash
# 默认：YTD（本年 1/1 → 今天）
python3 generate_all_html.py

# 最近 30 天（滚动窗口）
python3 generate_all_html.py --days 30

# 最近 1 天
python3 generate_all_html.py --days 1

# 显式起止日期
python3 generate_all_html.py --start 2026-01-01 --end 2026-04-11

# 只给起始日期，结束默认今天
python3 generate_all_html.py --start 2026-03-01

# 自定义输出路径
python3 generate_all_html.py --days 1 -o today.html
python3 generate_all_html.py --start 2026-01-01 -o custom.html
```

**参数优先级**：`--days` > `--start` > 默认 `YTD`。`--end` 缺省为今天。
**支持的日期格式**：`YYYY-MM-DD` / `YYYY/MM/DD` / `YYYYMMDD`。

默认输出：`~/HK_Reports/hkex-buyback-monitor/hkex_buyback_all_{START}_{END}.html`

> 与 `generate_html.py` 的区别：前者遍历 `tickers.txt` 做 N 次请求；后者一次 `stockId=-1` 拉全市场，速度差 3 个数量级。两个脚本输出的 HTML 结构完全一致，可无缝切换。

### 5. `generate_detail_html.py` — 详情 HTML（PDF 解析）

下载每个公告的 FF305 PDF，解析出 14 列回购明细，渲染成逐日详情表：

| # | 列 | 来源 |
|---|---|---|
| 1 | 日期 | PDF：交易日（附 `周一`-`周日`） |
| 2 | 回購方式 | PDF：`於本交易所進行` / `於其他證券交易所進行` … |
| 3 | 最高價 | PDF：每股最高購回價 |
| 4 | 最低價 | PDF：每股最低購回價 |
| 5 | 成交均價 | 派生：`總金額 / 回購股數` |
| 6 | 回購股數 | PDF：合共購回股份總數 |
| 7 | 回購用於註銷 | PDF：購回股份（擬註銷）數目 |
| 8 | 回購作為庫存股 | PDF：購回股份（擬持作庫存股份）數目 |
| 9 | 總金額 | PDF：合共付出的價格總額 |
| 10 | 本年内至今在交易所購回的股數 | PDF：`(a)` — **自決議日起**累计 |
| 11 | 本年内至今在交易所購回金額 | 派生：窗口內按日期升序**滚动求和**總金額 |
| 12 | 自決議通過以來回購股數佔通過決議時股本百分比 | PDF |
| 13 | 本年内累計回購股數 | 派生：窗口內**按日期升序**逐日累加回購股數 |
| 14 | 年内回購比例 | 派生：`累計回購股數 / 窗口起始日已發行股份總數` |

> **`自決議日累计` vs `窗口累计` 的区别**：列 10/12 是 HKEX PDF 直接报的字段，分子是 2025 年决议日以来的累计；列 13/14 是窗口累计，分子是查询窗口起始日以来的新增回购。
> 如果查询窗口起始 = 日历年初，列 13/14 就是真正的「本年内」指标；如果窗口只覆盖几天，列 13/14 则是「窗口内」指标。
> 分母统一使用**窗口起始那条公告的期初已发行股份总数**（第一章节 A 的开头余额行）。

**CLI 参数**：

```bash
# 默认：YTD（本年 1/1 → 今天），全部 tickers.txt
python3 generate_detail_html.py

# 指定股票（位置参数可多只）
python3 generate_detail_html.py 00700
python3 generate_detail_html.py 00700 09988 03306

# 显式起始日期（结束默认今天）
python3 generate_detail_html.py --start 2026-03-01
python3 generate_detail_html.py --start 2026-03-01 00700

# 完整窗口
python3 generate_detail_html.py --start 2026-01-01 --end 2026-04-11
python3 generate_detail_html.py --start 2026-01-01 --end 2026-04-11 00700 09988

# 滚动 N 天模式（覆盖默认 YTD）
python3 generate_detail_html.py --days 30
python3 generate_detail_html.py --days 30 00700

# 自定义输出路径
python3 generate_detail_html.py --start 2026-01-01 -o custom.html
python3 generate_detail_html.py --days 7 00700 -o tencent.html
```

**参数优先级**：`--days` > `--start` > 默认 `YTD`。`--end` 缺省为今天。

**支持的日期格式**：`YYYY-MM-DD` / `YYYY/MM/DD` / `YYYYMMDD`。

默认输出：`~/HK_Reports/hkex-buyback-monitor/hkex_buyback_detail_{START}_{END}.html`

---

## 并发与性能

`fetch_buyback.py` 实现了生产级的并发客户端：

- **共享 `httpx.Client`** — 连接池复用（`max_connections=32, max_keepalive=16`），消除重复 SSL 握手
- **全局 `RateLimiter`** — 线程安全令牌桶，默认 `10 rps`
- **`backoff` 指数退避** — 仅对 429 / 5xx / 网络错误重试，4xx 立即放弃
- **stockId 预取** — 批量并行解析 stockId，避免每个 worker 首次都打一次 `prefix.do`
- **默认参数**：`max_workers=20, rps=10`

**实测**（2389 只港股 × 30 天窗口）：
- `generate_html.py` ~3–4 分钟（约 4800 次请求）
- `generate_all_html.py` ~1 秒（单次请求）
- `generate_detail_html.py` 按窗口内公告数量 × PDF 大小决定，单只股票 10 个 PDF 通常 5 秒内完成

---

## 去重机制

仅 `run_latest.py` 使用。按 HKEX 的 `NEWS_ID`（fallback `FILE_ID` / `FILE_LINK`）去重，持久化到 `data/previous_data.json`：

```json
{
  "updated": "2026-04-11T14:33:35",
  "seen": ["12100490", "12102485", ...]
}
```

- 首次运行会 email 当前窗口内全部公告，之后只推送增量
- 重置：删除 `data/previous_data.json`

---

## PDF 解析字段详解

`parse_buyback_pdf.py` 从 FF305 「翌日披露報表」第二章节提取：

| 字段 | PDF 原文 | 说明 |
|---|---|---|
| `trade_date` | 交易日 | 如 `2026年4月9日` |
| `method` | 購回方式 | 如 `於本交易所進行` / `於其他證券交易所進行` |
| `high_price` | 每股最高購回價 | HKD |
| `low_price` | 每股最低購回價 | HKD |
| `shares` | 合共購回股份總數 | |
| `total_amount` | 合共付出的價格總額 | |
| `cancel_shares` | 購回股份（擬註銷）數目 | |
| `treasury_shares` | 購回股份（擬持作庫存股份）數目 | |
| `ytd_shares` | 根據購回授權在本交易所或其他證券交易所購回股份的數目 `(a)` | 自决议通过至今 |
| `ytd_pct` | 佔購回授權的決議獲通過當日已發行股份數目的百分比 | |
| `issued_shares_opening` | 第一章節 A「於下列日期開始時的結存」第 3 列 | 该公告期初**已發行股份總數**（含庫存） |

派生字段：
- `avg_price` = `total_amount / shares`（PDF 不直接给出）
- 窗口累计回购金额 = 窗口内按 `trade_date` 升序滚动求和 `total_amount`
- 窗口累计回购股数 = 窗口内按 `trade_date` 升序滚动求和 `shares`
- 年内回購比例 = 窗口累计回购股数 / 窗口起始公告的 `issued_shares_opening`
  - ⚠️ **不要用 PDF 的 `ytd_shares (a)` 作分子**：那是从决议日（可能几个月前）开始的累计，会让窗口内第一条就显示非零比例

**货币处理**：`於本交易所進行` + `HKD` → 数字 bare（不加货币后缀）；其他情形（如美股二重上市回购）会自动附加 `美元`/`人民幣`/`英鎊` 等中文货币标签。

**无法解析的情况**：
- 纯 A 部公告（仅报告已发行股份变动，无第二章节）→ 自动跳过
- 旧版 FF305 或定制格式 → 对应字段返回 `None`，单元格显示 `—`

---

## 样式约定

摘要表（`generate_html.py` / `generate_all_html.py`）使用 `digest-table` 类，严格对齐 `hkex-monitor-main` 的股权披露摘要样式：
- 字体：`"PingFang TC", "Microsoft JhengHei", ...` 13px
- 表头：灰底居中 `#e5e8ec`，600 字重
- idx 窄灰列 / code monospace / title 左对齐可换行 / serial 蓝色链接

详情表（`generate_detail_html.py`）使用 `detail-table` 类，14 列：
- 日期列等宽字体
- 均价 / 注销量 绿色（`#17a672`）
- 总金额 / YTD 金额 / YTD 股数 / YTD 百分比 / 年内累计股数 / 年内比例 红色（`#d0021b`）
- 数字列 tabular-nums 右对齐

---

## GitHub Pages 上线步骤

同一个仓库托管 Python 源码、工作流和网站。Pages 仅发布下列文件，发布时无需邮箱或自选股。

| 入口 | 内容 |
|---|---|
| [index.html](docs/index.html) | 报告首页 |
| [hkex_buyback_detail_20260301_20260331.html](docs/hkex_buyback_detail_20260301_20260331.html) | 腾讯控股回购明细，原报告含一条 4 月 1 日的记录 |
| [hkex_buyback_20260404_20260411.html](docs/hkex_buyback_20260404_20260411.html) | 腾讯控股和小米集团回购公告 |

1. 在 GitHub [新建空仓库](https://github.com/new)，无需预建 README。**公开仓库的源码也公开**。GitHub Free 的 Pages 需要公开仓库，私有仓库请先核对 [Pages 套餐支持](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages)。
2. 在本项目根目录执行以下命令。首次初始化使用 `main`，已初始化的仓库可跳过第一行。

   ```bash
   git init -b main
   git add .gitignore .github/workflows docs README.md requirements.txt all_tickers.txt *.py
   git diff --cached --name-only
   ```

   确认清单中没有 `tickers.txt`、`.email_sender.local`、`data/`、`output/`、`.claude/` 或其他个人文件。`all_tickers.txt` 是全市场名单。请使用 Git 推送，直接拖入整个目录上传会绕过本地忽略规则。

3. 将下方地址替换为新仓库的实际地址后推送。

   ```bash
   git commit -m "Add HKEX monitor and two public reports"
   git remote add origin https://github.com/OWNER/REPO.git
   git push -u origin main
   ```

4. 在仓库 **Settings → Pages → Build and deployment → Source** 选择 **GitHub Actions**，使用已有的 [pages.yml](.github/workflows/pages.yml)。首次推送若早于开启 Pages，进入 **Actions → Publish HKEX Pages → Run workflow**，选择 `main` 重新运行。
5. 部署成功后在 **Settings → Pages → Visit site** 打开首页。默认项目地址为 `https://OWNER.github.io/REPO/`。在此地址后加表中的 HTML 文件名即可直达报告，网址中无需加 `docs/`。

推送 `main` 上的 `docs/` 或 `pages.yml` 变更会自动部署。要更换报告日期，请同时更新 `docs/index.html` 的链接和说明、`.gitignore` 的文件清单及 `pages.yml` 的打包清单。只改 Python 代码或运行邮件任务不会更新页面。

## GitHub Actions 定时推送

在 **Settings → Secrets and variables → Actions → Secrets → New repository secret** 分别创建下列 [仓库 Secrets](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)。

| 名称 | 值 |
|---|---|
| `HKEX_TICKERS` | 粘贴本地 `tickers.txt` 内容，每行一只。macOS 下可在项目目录执行 `pbcopy < tickers.txt` 后粘贴 |
| `HKEX_EMAIL_SENDER` | 163 发件邮箱 |
| `HKEX_EMAIL_PASS` | 163 邮箱的 SMTP 授权码 |
| `HKEX_DEDUP_KEY` | 单独生成一次的随机字符串，用于掩盖缓存中的公告编号。macOS 可用 `openssl rand -hex 32 \| pbcopy` 生成并复制 |
| `HKEX_EMAIL_RECEIVERS` | 可选。多个收件地址用英文逗号分隔，留空会发给自己 |

1. 在 **Actions → HKEX Buyback Daily → Run workflow** 选择 `main` 手动运行。默认回看 1 天，发现新公告会实际发信。
2. 需要每日执行时，在 **Settings → Secrets and variables → Actions → Variables** 新建仓库变量 `ENABLE_DAILY_EMAIL`，值为 `true`。定时任务计划在香港时间每天 08:30 运行。删除该变量即可停用定时邮件。

每次运行时，[run_daily.yml](.github/workflows/run_daily.yml) 把 `HKEX_TICKERS` 写入运行器临时目录，通过 `TICKERS_FILE` 传给脚本。**本地修改名单后，请同步更新这个 Secret**。也可用已登录的 GitHub CLI 执行 `gh secret set HKEX_TICKERS < tickers.txt`。

本地继续使用原始公告编号去重。Actions 仅缓存公告编号的 HMAC 摘要和更新时间，不向仓库写入状态。缓存被清理或更换 `HKEX_DEDUP_KEY` 后，查询窗口内的旧公告可能再次发送。为避免日志泄露个股与邮箱，工作流只显示汇总和通用错误，排错时可在本地复现。

---

## Code Audit 修复记录

本项目最近做过完整 code review，以下是已发现并修复的 bug：

1. **`stockId` 模糊匹配 → 下载错 PDF**（`fetch_buyback.py :: get_stockid_and_name`）
   HKEX `prefix.do` 是前缀搜索，不存在的代码（如 `09899`）会返回候选列表，旧代码会 fallback 到 `stock_infos[0]` —— 例如查 `09899` 实际下载 `01810` 小米的 PDF。
   **修复**：要求 stockCode 严格等于查询码才算命中；找不到时抛 `ValueError`，上层 `fetch_buyback_for_tickers` 记录 WARN 并返回空列表。HKEX 不同时期字段名在 `stockCode` / `code` 之间摇摆，两者都检查。

2. **`DATE_TIME` 字符串字典序排序错位**（`send_email.py`、`send_buyback_mail.py`）
   HKEX 的 `DATE_TIME` 是 `"DD/MM/YYYY HH:MM"` 格式。字典序比较时 `"31/01/2026"` > `"01/02/2026"`，但前者更早。
   - `send_email.build_email_html` 每只股票内部按 `date_time` 倒序 — 跨月显示错乱
   - `send_buyback_mail._latest_per_ticker` 取"最新"公告 — 多天窗口可能挑到错误那条
   **修复**：新增 `_parse_hkex_dt()` 解析为 `datetime` 后再排序。

3. **全市场模式 `rowRange=2000` 静默截断**（`fetch_buyback.py :: fetch_buyback_all`）
   HKEX `titleSearchServlet` 不支持分页，超过 `rowRange` 直接截断。全市场 YTD 通常 3000–5000 条。
   **修复**：全市场模式 `rowRange` 提到 `10000`；若仍截断则 WARN 日志提示缩窗口。

4. **HKEX 多柜台证券代码含 HTML 标签**（`fetch_buyback.py :: normalize_stock_code`）
   如 `"00700<BR/>80700"`，旧逻辑会把整串 zfill 成 `00700<BR/>80700`。
   **修复**：`normalize_stock_code` 先用 `<` 分割取首段再 zfill。

---

## 已知限制

1. **HKEX 全市场查询 `rowRange` 截断**（重要） — HKEX 的 `titleSearchServlet` **不支持分页**（`pageNo` 参数无效），且默认 `rowRange=2000`，超出部分被**静默截断**，不报错、不提示。全市场 YTD 回购公告量通常在 3000–5000 条。当前代码已将全市场模式的 `rowRange` 提高到 `10000`，覆盖大多数场景。若日志中出现 `results truncated` 警告，说明窗口内公告量超过 10000（极端情况），解决方案是**缩小日期窗口**分段拉取
2. **成交量占比列未实现** — PDF 不含当日成交量数据，需要外接行情源（Wind / Yahoo Finance / 富途 API）才能补齐
3. **累计 YTD 金额/股数/比例只反映查询窗口** — HKEX PDF 只记录自决议日以来的 YTD 股数，不记录金额；且决议日可能在去年。详情表列 11/13/14 是窗口内滚动累加，列 10/12 是 PDF 原字段。若要真正的「从决议日以来金额」，需从决议日开始完整回溯整个窗口
4. **HKEX 多柜台证券字段含 HTML 标签** — 全市场模式返回的 `STOCK_CODE` / `STOCK_NAME` / `TITLE` 等字段可能包含 `<BR/>` 等 HTML 标签（如 `00700<BR/>80700`）。代码已在 `normalize_stock_code` 和 `_clean_html` 中统一处理，但若 HKEX 改变标记格式可能需要更新
5. **stockId 查询频率限制** — HKEX 对同 IP 有节流，默认 `rps=10` 安全，调到 `15` 以上容易 429
6. **批量下载 PDF 会消耗带宽** — 2000+ 家 × 多天窗口的详情模式可能产生数百个 PDF 下载，在弱网下慢
7. **部分公司回购报告使用非 FF305 版本** — 老版本或定制格式可能解析失败，会在日志中 WARN 后跳过

---

## 关联的参考参数

```python
# HKParams.BUYBACK_PARAMS 来自 annual_report/hkex/HKEXDownloader.py
BUYBACK_PARAMS = {
    "buyback": {"t1code": "50000", "t2code": "50100", "t2Gcode": "-2"},
}

PARAMS_TEMPLATE = {
    "sortDir": "0",
    "sortByOptions": "DateTime",
    "category": "0",
    "market": "SEHK",
    "stockId": "-1",          # -1 = 全市场；否则用具体 stockId
    "documentType": "-1",
    "title": "",
    "searchType": "1",
    "rowRange": "2000",
    "lang": "zh",
}
```

---

## License

个人项目，未声明 License。
