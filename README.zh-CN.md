[English](README.md) | 简体中文

# arxiv-paper-digest

一个轻量、零依赖的工具，将 arXiv 每日海量论文整理成一份按相关性排名的阅读清单，还可选择为重要论文构建支持全文检索的归档库。

每次运行时，它都会执行以下操作：

1. 通过 [arXiv API](https://info.arxiv.org/help/api/index.html) 获取你所选分类下的最新论文。
2. 根据 **TF-IDF 中心性**（即每篇论文的摘要与当天其余论文摘要之间的关联程度）对论文进行排名，提取关键词和相关论文，并生成一份 Markdown 论文速览（`YYYY-MM-DD.md`，默认列出前 40 篇）以及一份包含完整排名的 JSON 文件。
3. 可选择下载排名前 N 的论文 PDF，使用 `pdftotext` 提取全文，并构建**倒排索引**、**二元词组（bigram）统计**和**基于全文 TF-IDF 的相关论文链接**，随后将所有内容打包为经过 sha256 校验的 `.tar.xz` 归档文件，并自动轮换归档。

仅使用 Python 标准库，无需 API 密钥。专为在配置较低的机器上通过 cron 无人值守运行而设计。

## 安装

```bash
git clone https://github.com/ai4icer/arxiv-paper-digest.git
cd arxiv-paper-digest
python3 arxiv_digest.py --help
python3 -m unittest discover -s tests -v   # 离线测试，无需网络
```

环境要求为 Python 3.8+。如需使用可选的全文索引功能，请安装 poppler（`pdftotext`），在 Debian/Ubuntu 上执行 `sudo apt install poppler-utils`，在 macOS 上执行 `brew install poppler`。未安装时，PDF 归档功能仍可正常使用，仅跳过文本提取步骤。

## 使用方法

```bash
# 仅生成论文速览，使用默认分类（cs.AR, cs.AI, eess.SP）-> ./paper-digest/
python3 arxiv_digest.py

# 自定义分类，列出排名前 20 的论文
python3 arxiv_digest.py --categories cs.LG,cs.CL,stat.ML --top 20

# 同时归档排名前 30 的论文 PDF 并构建全文索引 -> ./paper-archive/
python3 arxiv_digest.py --categories cs.AR,cs.AI --download-pdfs 30

# 小规模测试运行
python3 arxiv_digest.py --categories cs.AR --max-results 5 --top 5 --delay 0
```

### 选项

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--categories` | `cs.AR,cs.AI,eess.SP` | 以逗号分隔的 arXiv 分类 |
| `--max-results` | `150` | 每个分类获取的论文数量 |
| `--top` | `40` | Markdown 论文速览中列出的论文数量 |
| `--output-dir` | `./paper-digest` | `YYYY-MM-DD.md/.json` 的输出目录 |
| `--archive-dir` | `./paper-archive` | `papers-YYYY-MM-DD.tar.xz` 的输出目录 |
| `--download-pdfs N` | `0` | 归档排名前 N 的论文 PDF 并构建全文索引（`0` = 仅生成论文速览） |
| `--max-pdf-mb` | `20` | 跳过大小超过此值（MB）的 PDF |
| `--delay` | `10` | 各分类 API 查询之间的间隔秒数 |
| `--pdf-delay` | `2` | 各 PDF 下载之间的间隔秒数 |
| `--keep-days` | `7` | 删除超过 N 天的论文归档（`0` = 全部保留） |
| `--date` | 当天（UTC） | 输出文件的日期标记 |
| `--user-agent` | `arxiv-paper-digest/1.0 (personal research)` | 发送给 arXiv 的 User-Agent |

主要设置也可通过对应的环境变量进行配置：
`ARXIV_DIGEST_CATEGORIES`、`ARXIV_DIGEST_OUTPUT_DIR`、
`ARXIV_DIGEST_ARCHIVE_DIR`、`ARXIV_DIGEST_USER_AGENT`。

## 输出

```
paper-digest/
  2026-12-14.md      # 按排名排列的论文速览：标题、分类、关键词、
                     # 作者、摘要节选、相关论文
  2026-12-14.json    # 完整排名，包含得分、关键词、相关论文 ID
paper-archive/
  papers-2026-12-14.tar.xz          # PDF + 提取的文本 + 索引
  papers-2026-12-14.tar.xz.sha256   # 校验和
```

归档文件包含所有 PDF、每篇论文对应的一个 `.txt` 文件、`index.json`（ID、标题、文件大小、sha256、单词数、高频二元词组）、`inverted-index.json`（词项 → 论文）、`bigram-index.json` 和 `fulltext-related.json`（论文 → 全文最相似的论文）。

## 排名原理

首先对摘要进行分词，去除停用词，然后将其转换为经过 L2 归一化的 TF-IDF 向量。每篇论文的得分为它与同批次其他所有论文之间的余弦相似度之和（仅计入高于 0.25 的相似度）。与当天核心主题密切相关的论文排名靠前，主题孤立的论文则排名靠后。关键词取自每篇论文中 TF-IDF 权重最高的词项，“相关论文”链接则指向其最近邻论文。这套启发式算法刻意保持简单、透明，无需嵌入向量（embeddings），无需大语言模型（LLM），也无需任何配置。

## 使用 cron 每日运行

```cron
# 每天 03:00：生成论文速览并归档排名前 60 的论文 PDF，将日志写入文件
0 3 * * * cd /path/to/arxiv-paper-digest && /usr/bin/python3 arxiv_digest.py --categories cs.AR,cs.AI,cs.LG,eess.SP --download-pdfs 60 >> digest.log 2>&1
```

## 请合理使用 arXiv 服务

本工具会访问公开的 arXiv API 和 `arxiv.org/pdf`。请保留默认的请求间隔（arXiv 会对请求过于频繁的客户端进行限流），不要将 `--max-results`/`--download-pdfs` 调得过高以批量镜像整个论文库。如果定期运行本工具，请将 `--user-agent` 设置为能够标识你所用项目的值。详情请参阅 [arXiv API 使用条款](https://info.arxiv.org/help/api/tou.html)。

## 许可证

MIT — 详见 [LICENSE](LICENSE)。