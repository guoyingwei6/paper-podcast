# Paper Podcast - 科研播客

一个基于 AI 的科研论文播客生成工具，自动从 RSS 订阅源抓取最新论文，通过 AI 生成双人对话播客脚本，并合成为音频，最终发布为可订阅的播客。

在线收听: [网页播放器](https://podcast.guoyingwei.top/) | 订阅地址: [RSS](https://podcast.guoyingwei.top/feed.xml)

![paper-podcast](https://socialify.git.ci/guoyingwei6/paper-podcast/image?description=1&forks=1&name=1&owner=1&pattern=Circuit+Board&stargazers=1&theme=Auto)

---

## 上下游关系与配套项目

- **本仓库定位（下游播客生成与发布端）**：订阅上游科研论文 RSS 源，自动完成全周去重、Top 20 初筛、正文与真实发表日期补齐、AI 双人对话脚本生成、语音合成及静态播放器/RSS 发布。
- **上游依赖**：
  - **[ZotWatch2](https://github.com/guoyingwei6/ZotWatch2)**（私有仓库，仅授权账号可访问｜公开交付：[ZotWatch 阅读页](https://zotwatch.guoyingwei.top/) / [双语 RSS](https://zotwatch.guoyingwei.top/feed.xml)，基于开源项目 [Yorks0n/ZotWatch](https://github.com/Yorks0n/ZotWatch) 扩展）：
    - **数据依赖**：每日自动抓取、初筛并双语翻译生成的公开 `feed.xml`（通过 Secret `RSS_URL` 接入，提供 `英文 | 中文` 双语标题、`zw-journal` 期刊元信息、`zw-abs-en` 纯文本摘要及 DOI `guid`）。
    - **触发依赖**：每周一北京时间 `06:30` 运行完成后，通过 GitHub `workflow_dispatch` 跨仓自动触发本仓库 `daily.yml` 生成本周播客。
  - **独立部署兼容**：Fork 本仓库时并不强依赖私有 `ZotWatch2`，将 `RSS_URL` 指向任意标准论文 RSS（如自建 `Yorks0n/ZotWatch`、期刊 RSS 或 bioRxiv RSS）并按需启用定时或手动触发即可独立运行。
- **可供下游复用与消费**：
  - **播客客户端订阅**：标准 iTunes 兼容 RSS Feed（`https://podcast.guoyingwei.top/feed.xml`），可直接导入小宇宙、Apple Podcasts、Pocket Casts 等播客 App 自动收听。
  - **网页检索与播放**：GitHub Pages 静态播放器（`https://podcast.guoyingwei.top/`），基于 `feed.xml` 提供音频播放、双语文献目录、真实发表日期与 DOI 直链检索。
  - **多平台分发与二次加工**：每期同步归档至 GitHub Releases 的 `podcast-YYYY-MM-DD.mp3` 与完整双人文字稿 `script-YYYY-MM-DD.txt`（配合 `feed.xml` 单集亮点与篇目），可直接用于公众号音频/图文发布、笔记归档或通过 `resynthesize_date` 重制语音。

## 主要特性

- 自动从 RSS 源抓取科研论文，全面适配 ZotWatch2 双语 RSS（拆分 `英文 | 中文` 双语标题、提取 `zw-journal`/`Journal:` 期刊名与 `zw-abs-en` 纯文本摘要）
- **全周未播去重与 AI 初筛**：内置 `feed.xml` 历史已播 DOI/英文标题双去重与 7 天时间窗过滤，超过 `ARTICLE_COUNT`（工作流默认 `20`）时由大模型发 1 次请求精选全周 Top 20，再仅对入选论文抓正文并向 Crossref 回填真实发表日期；无新文章时跳过生成并正常退出（exit 0）
- **免费标题翻译**：优先直接复用 RSS 中的中文标题（0 大模型请求），缺失项使用 B 站 `Index-Translate-35B-A3B` 免 Key 接口并兜底 Google Translate `gtx` 接口
- **主备大模型分层**：支持通过 OpenAI 兼容或 Anthropic 原生接口配置主模型进行选篇、结构化分析、脚本编写与亮点生成；主模型额度耗尽或异常失败时自动切换备用模型（默认改用 3 篇合批 + `13s` 间隔，适配低日限额免费层）
- **抓取兜底**：针对出版商反爬页（如 `JavaScript is disabled`）提供 Europe PMC、bioRxiv API 与 Crossref 摘要三级兜底
- 生成双人主持对话脚本（小薇 & 老张），并归档 `script-YYYY-MM-DD.txt` 至 GitHub Release 与 Actions Artifact
- **双引擎语音合成（Azure DragonHD 主力 + Edge TTS 免费备份）**：配置 Azure Speech Secrets 时主力调用 DragonHD（`zh-CN-Xiaochen:DragonHDLatestNeural` / `zh-CN-Yunfan:DragonHDLatestNeural`，`audio-24khz-96kbitrate-mono-mp3`，SSML `+10%` 语速），单句失败（含 `429/5xx`/网络异常/空响应 3 次重试后）自动回退单句免费 `edge-tts`（含原有 3 次重试），遇到 `401/402/403` 自动整期熔断回退 `edge-tts`；未配置 Azure Secrets 时直接使用免费 `edge-tts`
- **每周一联动触发与幂等保护**：移除易延迟的 GitHub Actions 原生 `schedule`，由上游 `ZotWatch2` 每周一北京时间 `06:30` 运行完成后经 `workflow_dispatch` 自动跨仓触发（每周 1 期）；默认同日 `<guid>` 已存在时跳过重复生成，亦支持 `overwrite_today` 覆盖重建与 `resynthesize_date` 仅基于已有脚本重跑语音
- 自动生成 iTunes 兼容 RSS Feed（`https://podcast.guoyingwei.top/feed.xml`），支持小宇宙等播客 App 订阅与网页检索播放

## 技术栈

- **Python** - 核心语言
- **OpenAI Chat Completions / Anthropic Messages API** - 主备双端点，负责初筛 Top 20、论文总结、对话脚本与亮点简介
- **B 站 `Index-Translate-35B-A3B` + Google Translate `gtx`** - 免费免 Key 标题翻译兜底
- **Azure AI Speech DragonHD（主力）+ Edge TTS（免费备份）** - 双人对话语音合成与自动熔断回退
- **FFmpeg** - 音频拼接与静音间隔处理
- **feedparser + httpx + BeautifulSoup** - RSS 解析、正文抓取与 Europe PMC / bioRxiv / Crossref 兜底
- **GitHub Releases / GitHub Pages** - MP3 与文字稿归档、RSS Feed 与网页播放器托管

## 工作流程

```
上游 ZotWatch2 每周一联动 → 拉取近 7 天未播候选 → AI 初筛 Top 20 → 抓取正文 + Crossref 真实日期 → AI 总结与双人脚本 → Azure DragonHD / Edge TTS 合成 → FFmpeg 拼接 → Release + RSS 发布
```

1. 从上游 RSS 拉取过去 7 天内未在 `feed.xml` 播过的全部候选文章（按 DOI 与归一化英文标题双去重）
2. 候选超过 `ARTICLE_COUNT`（工作流默认 `20`）时，调用 `select_top_articles`（传入日期、期刊、双语标题与前 280 字摘要）按动物/畜禽基因组学、数量遗传、泛基因组与结构变异、群遗/古 DNA、多组学及通用生信工具优先、剔除勘误、非通用方法类纯植物/作物及偏题论文、兼顾全周日期均衡的原则精选 Top 20
3. 仅对入选的 20 篇抓取全文/摘要（含 Europe PMC、bioRxiv API、Crossref 兜底）并向 Crossref 查询回填真实发表日期
4. AI 逐篇/分批输出结构化 JSON 解读（含数字、方法、局限与边界提示），再分批（每批 3 篇）生成双人对话脚本（小薇 & 老张）与本期亮点简介
5. 优先通过 Azure AI Speech DragonHD 合成语音（未配置或异常时自动回退免费 `edge-tts`，女声小晓 + 男声云扬），每句均保留重试逻辑
6. FFmpeg 拼接所有语音片段（句间插入 300ms 静音）
7. （可选）上传 MP3 与 `script-YYYY-MM-DD.txt` 至 GitHub Releases，更新 `feed.xml` 并推送触发 Pages 部署

## 快速开始

### 第一步：Fork 仓库

点击右上角 Fork，将本仓库复制到自己的 GitHub 账号下。

### 第二步：配置 Secrets

进入你 Fork 后的仓库 → **Settings → Secrets and variables → Actions → New repository secret**，添加以下必填 Secret（以及可选的备用模型与 Azure 语音 Secret）：

| Secret 名称 | 必填 | 说明 | 示例 |
|-------------|------|------|------|
| `ANTHROPIC_API_KEY` | 是 | 主大模型服务的 API 密钥 | `sk-...` |
| `ANTHROPIC_BASE_URL` | 是 | 主模型接口地址（支持 OpenAI 兼容或 Anthropic 原生） | `https://api.siliconflow.cn/v1` |
| `ANTHROPIC_MODEL` | 是 | 主模型名称 | `deepseek-ai/DeepSeek-R1` |
| `RSS_URL` | 是 | 你的论文 RSS 订阅地址 | `https://example.com/feed.xml` |
| `FALLBACK_API_KEY` | 否 | 备用大模型 API 密钥（主模型不可用或额度耗尽时自动切换） | `...` |
| `FALLBACK_BASE_URL` | 否 | 备用大模型接口地址 | `https://generativelanguage.googleapis.com/v1beta/openai` |
| `FALLBACK_MODEL` | 否 | 备用大模型名称 | `gemini-4-hydrogen` |
| `AZURE_SPEECH_KEY` | 否 | Azure AI Speech 密钥（按量付费，未配置则直接用免费 `edge-tts`） | `...` |
| `AZURE_SPEECH_REGION` | 否 | Azure AI Speech 区域（如 `eastus`） | `eastus` |

> 大模型服务支持 OpenAI Chat Completions API（`/chat/completions` 端点）或 Anthropic Messages API。未配置 `AZURE_SPEECH_KEY` / `AZURE_SPEECH_REGION` 时全程使用免费 `edge-tts`；配置后自动以 Azure DragonHD 为主力、保留 `edge-tts` 及 3 次重试作为兜底回退。
>
> RSS 订阅源默认配合上游 [ZotWatch 阅读页](https://zotwatch.guoyingwei.top/) / [ZotWatch2](https://github.com/guoyingwei6/ZotWatch2)（私有仓库）产出的双语 RSS 使用；自建用户也可替换为 [Yorks0n/ZotWatch](https://github.com/Yorks0n/ZotWatch) 或任意标准科研 RSS Feed。

#### 筛选、限流与批处理环境变量

工作流与本地运行支持通过以下环境变量控制时间窗、并发、主备模型节流与语音语速：

| 变量名 | 默认值（`config.py` / Workflow） | 说明 |
|--------|----------------------------------|------|
| `ARTICLE_COUNT` | `5` / `'20'` | 初筛后最多保留的文章数（`0` 表示不截断） |
| `RSS_MAX_AGE_DAYS` | `7` / `'7'` | 仅处理最近 N 天内进入 RSS 的未播文章（`<=0` 表示不限制） |
| `AI_CONCURRENCY` | `1` / `'1'` | 论文分析并发工作线程数 |
| `AI_REQUEST_INTERVAL` | `4.5` / `'8'` | 主模型每次 API 请求之间的最小间隔秒数（线程锁串行节流） |
| `ANALYSIS_BATCH_SIZE` | `3` / `'1'` | 主模型单次批量分析论文篇数（建议 1-3 篇，漏篇自动回退单篇补齐） |
| `AI_REASONING_EFFORT` | `''` / `'low'` | 传给 OpenAI 兼容接口的 `reasoning_effort` 参数 |
| `FALLBACK_REQUEST_INTERVAL` | `13` / `'13'` | 切换备用模型后的最小请求间隔秒数 |
| `FALLBACK_ANALYSIS_BATCH_SIZE` | `3` / `'3'` | 切换备用模型后的单次批量分析篇数 |
| `AUDIO_SPEED` | `'+10%'` / `'+10%'` | 语音合成语速（同时作用于 Azure SSML 与 `edge-tts`） |

### 第三步：启用 GitHub Actions 和 Pages

1. 进入仓库 → **Actions** → 启用 Workflows
2. 进入 **Settings → Pages**，Source 选择 `Deploy from a branch`，Branch 选 `main`，目录选 `/ (root)`

### 第四步：自动联动与手动触发

配置完成后，进入 **Actions → Daily Podcast → Run workflow** 可按需手动触发（支持 `overwrite_today` 覆盖重建当天期次，或填写 `resynthesize_date` 如 `2026-12-14` 仅基于既有 Release 脚本重跑 TTS 并原地替换音频）。

日常运行已移除 GitHub Actions 原生 `schedule`，改为由上游 `ZotWatch2` 每周一北京时间 `06:30` 运行完成后通过 `workflow_dispatch` 自动触发（每周更新 1 期）。

## 项目结构

```
paper-podcast/
├── main.py              # 主程序入口，串联完整流水线
├── config.py            # 配置管理（环境变量）
├── rss_parser.py        # RSS 解析与论文内容抓取
├── ai_generator.py      # AI 论文总结与对话脚本生成
├── prompts.py           # AI 提示词（总结 & 对话生成）
├── tts_engine.py        # Azure DragonHD 主力 + Edge TTS 兜底语音合成
├── audio_merger.py      # FFmpeg 音频拼接
├── feed_generator.py    # iTunes 兼容 RSS Feed 生成
├── feed.xml             # 生成的播客 RSS Feed
├── cover.jpg            # 播客封面
├── requirements.txt     # Python 依赖
└── .github/workflows/   # GitHub Actions 自动化流程
```

## 更新历史

### 2026-12

- **feat(tts):** 接入 Azure AI Speech DragonHD（`zh-CN-Xiaochen:DragonHDLatestNeural` / `zh-CN-Yunfan:DragonHDLatestNeural`）作为主力 TTS，保留免费 `edge-tts` 及 3 次重试作为自动回退（单句失败回退单句，`401/402/403` 整期熔断）
- **feat(pipeline):** 新增 `--resynthesize-date` 与工作流输入 `resynthesize_date`，支持直接复用既有 Release 脚本重跑语音并原地更新 `feed.xml` 的文件大小与时长
- **feat(schedule):** 移除原生 `schedule`，改为每周一由上游 `ZotWatch2` 运行完成后跨仓 `workflow_dispatch` 自动触发，并新增 `concurrency` 与同日 `<guid>` 幂等保护
- **feat(selection):** 拉取过去 7 天全部未播候选去重后，由大模型 1 次调用初筛全周 Top 20 再抓取正文；新增 Crossref 真实发表日期回填与网页播放器全面改版（`https://podcast.guoyingwei.top/`）
- **feat(ai):** 新增主备双大模型端点自动切换、免费免 Key 标题翻译（B 站 `Index-Translate-35B-A3B` + Google `gtx`）与 Europe PMC / bioRxiv API / Crossref 摘要三级抓取兜底

### 2026-08-03

- **fix(ai):** 将播客脚本批次从 5 篇调整为 3 篇，并在批次级别检测漏文后自动重试，降低模型输出截断或遗漏文章导致整期构建失败的概率
- **fix(ai):** 对单篇结构化分析的非 JSON 响应自动重试一次；保留最终完整性校验，避免发布不完整节目
- **test:** 增加脚本漏文重试与单篇分析重试测试

### 2026-03-20

- **fix(tts):** 为 Edge TTS 添加指数退避重试机制，解决 GitHub Actions 中 503 限流问题
- **deps:** 升级 edge-tts 最低版本至 6.1.19

### 2026-03-04

- **docs:** 更新 README，完善 GitHub Actions Secrets 配置说明

### 2026-02-23

- **feat:** 新增播客单集亮点摘要，自动生成并写入 Feed 描述
- **fix(pipeline):** 分批生成脚本，确保所有文章都被覆盖，修复文章-脚本错位和开场白截断问题
- **fix(translate):** 防止 AI 翻译标题时产生幻觉覆盖原文
- **fix(highlights):** 清理 AI 输出中的 `<think>` 标签，优化提示词风格
- **fix:** 去除非最后一批脚本中的告别语，转义高亮提示词中的双引号
- **优化:** 播客详情格式改为只保留期刊和日期，更简洁
- **restore:** 恢复历史剧集，取消 Feed 条目数限制

### 2026-02-15

- **feat:** 添加中英双语文章标题到单集描述
- **feat:** 添加网站 Favicon
- **fix:** 修复剧集排序（最新在前），使用真实音频时长
- **改进:** 切换为每周一北京时间 7:00 自动运行
- **改进:** 添加自定义域名支持
- **改进:** 网页播放器添加 GitHub 仓库链接

### 2026-02-14

- **初始发布:** Paper Podcast 科研播客生成工具
- **feat:** 支持 OpenAI 兼容 API，可使用 DeepSeek、Qwen、GPT 等模型
- **feat:** RSS Feed 生成器，支持 `--publish` 发布到 GitHub Releases
- **feat:** 网页播放器，部署在 GitHub Pages
- **feat:** GitHub Actions 自动化工作流
- **fix:** 修复 MP3 时长计算、Actions 退出码等问题

## 致谢

本项目受 [Hacker Podcast](https://github.com/miantiao-me/hacker-podcast) 启发，感谢以下开源项目和服务：

- **[Edge TTS](https://github.com/rany2/edge-tts)** - 免费高质量的微软语音合成
- **[feedparser](https://github.com/kurtmckee/feedparser)** - RSS 解析库
- **[SiliconFlow](https://siliconflow.cn)** - 开源大模型 API 服务

## 贡献

欢迎提交 Issue 和 Pull Request!

## 免责声明

本项目生成的播客内容由 AI 自动生成，可能存在理解偏差，不代表原论文作者观点。请以原始论文为准。
