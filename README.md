# AI Note Study

将 PDF / PPTX 学习资料转化为**可搜索的结构化笔记 Web 应用**的本地优先（local-first）流水线。

上传讲义 → 解析 → 分块 → LLM 摘要 → 合并 → 本地搜索式笔记站点，全程数据留在本机。

## 架构

```
input/*.pdf|pptx
   │  parser.py      提取文本/图片/表格，去页眉页脚，双栏检测
   ▼
parsed_text.txt
   │  chunker.py     结构感知分块（12k–20k chars，含 overlap）
   ▼
chunks
   │  llm_engine.py  OpenAI / Anthropic / Gemini 统一接口
   │                 （retry + 指数退避 + 响应缓存 + JSON 降级）
   ▼
chunk summaries
   │  merger.py      无 LLM 的确定性合并 + 倒排搜索索引
   ▼
output/data.json + search_index.json
   │  server.py      Flask（127.0.0.1）
   ▼
React 前端 — 搜索、折叠笔记、代码高亮、KaTeX 公式
```

## 快速开始

```bash
cd study-notes-pipeline

# 1. 安装依赖
pip install -r requirements.txt

# 2. 配置 API key
cp .env.example .env     # 填入 LLM_PROVIDER 与对应 API key

# 3. 放入学习资料
#    input/your_file.pdf 或 .pptx

# 4. 运行流水线
python main.py

# 5. 启动笔记站点
python server.py          # http://127.0.0.1:5000
```

## 配置（.env）

| 变量 | 说明 |
| --- | --- |
| `LLM_PROVIDER` | `openai` / `anthropic` / `gemini`（必填，非法退出码 2） |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` | 对应 provider 的 key（缺失退出码 3） |
| `LLM_MODEL_NAME` | 可选，默认 `gpt-4o-mini` / `claude-3-5-haiku` / `gemini-1.5-flash` |
| `LLM_CONCURRENCY` | 可选，LLM 并发数（默认 3，非法自动回退） |

## 目录结构

```
study-notes-pipeline/
├── main.py              # 流水线入口（15 步，原子 checkpoint，断点续跑）
├── parser.py            # PDF/PPTX 解析（PyMuPDF 主 → pdfplumber 降级）
├── chunker.py           # 结构感知分块（纯函数，deterministic）
├── llm_engine.py        # 统一 LLM Provider 层（缓存 + retry + 降级）
├── merger.py            # 确定性合并 + 倒排搜索索引构建
├── schemas.py           # Pydantic v2 数据模型
├── server.py            # Flask 静态/数据服务（路径穿越防御、CORS）
├── index.html           # React 18 前端入口
├── static/              # app.js / styles.css
├── llm_instruction.md   # LLM prompt 模板
├── tests/               # pytest 测试套件（56 tests）
├── input/               # 学习资料（gitignore）
└── output/              # 生成产物（gitignore）
```

## 测试

```bash
cd study-notes-pipeline
python -m pytest tests/ -v
```

## 退出码

| 码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 输入文件问题 |
| 2 | LLM_PROVIDER 非法 |
| 3 | API key 缺失 |
| 4 | 解析失败 |
| 5 | 全部 chunk 失败 |
| 6 | 合并失败 |
| 7 | 模板渲染失败 |

## 特性

- **本地优先**：所有数据（缓存、checkpoint、笔记 JSON）留在本机，不上传
- **响应缓存**：SHA256 key，重复运行零 LLM 调用
- **断点续跑**：原子 checkpoint（`.tmp` + rename），中断后重跑跳过已完成步骤
- **文件变更检测**：输入文件 hash 变化自动清缓存/checkpoint 重跑
- **优雅降级**：OCR/视觉能力缺失只警告不崩溃；JSON 解析失败走 auto-repair → 重试 → partial parse → 零值兜底
- **确定性输出**：temperature=0，结构化切分，同一输入同一输出

## 前端

- 搜索（倒排索引，中英文分词一致）
- 笔记折叠/展开（懒渲染，长文档不卡）
- 代码高亮（Prism）、公式渲染（KaTeX）
- 深色/浅色主题
