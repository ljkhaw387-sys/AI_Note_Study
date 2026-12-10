# 交接文档（HANDOVER）— 2026-12-11

> **接手前必读**：本文档列出当前项目状态、已完成工作、未完成工作。
> 所有命令在项目根目录 `D:\ILMUCode-Hackathon\study-notes-pipeline` 执行。
> Python 一律用 `python -X utf8`（Windows 编码问题）。

---

## 一、项目是什么

Flask backend + React 18 CDN 前端（**无 build tooling**，无 npm/webpack，
浏览器内 Babel 编译 JSX）。从 PDF/PPTX 生成 AI 学习笔记。

- **启动**：`python -X utf8 server.py` → http://127.0.0.1:8080
- **测试**：`python -X utf8 -m pytest tests/ -q` → **当前 56/56 全过**
- **结构**：`library/<subject>/input/`（放 PDF/PPTX）+ `library/<subject>/output/`
  （data.json / search_index.json / files_state.json / images/ / cache/）
- **环境**：Windows 11，Python 3.13，装了 node v24 / java 26；
  **没装** PHP、R。.env 里配 ILMU API（ANTHROPIC_BASE_URL=https://api.ilmu.ai/anthropic，
  model=ilmu-glm-5.3）

## 二、⚠ 关键的坑（上一个 session 踩过，别再踩）

1. **Bash heredoc 吃双反斜杠**：`python -X utf8 - <<'PYEOF'` 里的 `\\n` 会被
   转成真换行，导致 replace() 变 no-op。**任何含 `\\` 的脚本必须用 Write
   工具写文件再执行**，不要用 heredoc。
2. **Port 8080 会积累多个 python 进程**：接手先 `netstat -ano | grep :8080`，
   有残留就 `taskkill //F //PID <pid>`（注意 Git Bash 里 `//F` 双斜杠）。
   PowerShell 的 `$_` 变量在 Bash tool 里会被 mangling，用 netstat+tasklist 替代。
3. **JSON 写盘**用 `os.replace` 原子替换（Windows 上 `Path.rename` 会
   WinError 183）。
4. **app.js 是 type="text/babel" 浏览器现场编译**——语法错误 = 白屏。
   粗验结构可 `node _check.jsx`（项目根目录有这个工具），但那只是括号计数，
   最终验证要开浏览器看。**Brace delta 报 -2 是已知的假警报**（i18n 字典里
   字符串内的 `{n}` 占位符干扰计数），以浏览器实际渲染为准。
5. 修改 `llm_instruction.md`（LLM 提示词）后，必须手动删
   `library/<subject>/output/cache/` 才会重新生成。

## 三、已完成（可以信赖，测试全过）

### A. 多科目图书馆（用户要求 1：像图书馆一样多科目）
- 后端：所有读接口带 `?subject=`（默认 default）；`/api/library` 列出全部科目；
  `/api/upload` / `/api/generate` 接受 body 里的 subject
- 前端：`SubjectLibraryBar`（书架横条）、`switchSubject()`（整页跳转 ?subject=）、
  `getCurrentSubject()`（URL > localStorage > 'default'）
- 科目名校验（前后端一致）：`SUBJECT_NAME_RE = /^[A-Za-z0-9_-一-鿿]{1,64}$/`

### B. 多文件增量添加（用户要求：同一科目持续加文件）
- `main.py` 已改为 per-file 循环 + `files_state.json` 登记
  （`{"<file名>": {"hash", "chunk_count", "results"}}`，SHA256 判变更）
- **未变更文件零 LLM 调用**直接复用结果；新文件走完整 pipeline
- **章节合并语义**：merger.py 按归一化 heading 分组——同 heading 跨文件合并进
  同一 section（这就是"判断是 existing chapter"），新 heading = 新 section
- section 有 `source_file` 字段（schemas.py；空字符串 = 旧数据）
- 验证过：merge 集成测试证明跨文件章节合并正确

### C. 搜索修复（用户要求 2：搜到每个 subject/chapter 的字）
- **根因**：`merger.py build_search_index_from_data()` 原来只索引
  summary/bullets/examples，**不含 raw_heading**——搜"Introduction"/"Task 1"
  必然搜不到
- **已改**：`SEARCH_INDEXED_FIELDS = ("raw_heading", "summary", "bullets", "examples")`
- **已重建** default 科目的 search_index.json（480 tokens，验证
  "introduction"/"task"/"电池" 都能命中）
- 测试 `test_search_index_excludes_formulas_code_includes_headings` 已更新，56/56 过
- **注意**：其它科目如果之后生成会自动用新逻辑；已有旧科目需要手动重建
  （方法见下面"重建索引"）

### D. 章节导航（用户要求 3：右侧只显示当前 chapter + 前后按钮）
- `ContentArea` 已重写为 chapter-scoped：props 增加
  `chapters / activeChapter / onChapterChange`
- 顶部 + 底部各有 `‹ 上一章 | 章节名 (n/m) | 下一章 ›` 导航栏（CSS 已加）
- App 持有 `activeChapter` state；`handleNavigate`（侧栏点击）和
  `handleSearch`（搜索命中）都会自动切到目标 section 所在章节
  （`chapterOfSection()` 辅助函数）
- 复习总摘要卡只在第一章显示

### E. 多语言代码练习场（用户要求 4：IDE 彩色字体 + 多语言 + 按钮切换）
- **后端 `server.py`**：
  - `/api/run` 重写为 **`LANGUAGE_RUNNERS` 注册表**（去 hardcoding 的核心）：
    每语言一个条目 `{aliases, filename, build_cmd, detect, client_side}`。
    **新增语言 = 加一个条目，零其它改动**
  - 已注册：python（可用）、java（可用，`java Main.java` 单文件直跑）、
    javascript/html（`client_side: true` → 浏览器跑）、r/php（detect 返回
    None → 400 + `runtime_missing: true`）
  - **新端点 `/api/runtimes`**：返回各语言 `{name, aliases, mode, available}`
    （前端语言按钮状态用）。已实测：python/java available，r/php false
  - `runInBrowser()` 已实现（前端，console.log 重定向捕获输出）；
    HTML → iframe sandbox="allow-scripts" 预览
  - `/api/run` 已实测：python 42 ✓、java hello ✓、cobol 拒绝 ✓、
    js client_side ✓、r runtime_missing ✓
- **前端 `app.js`**：
  - **`CodePlayground` 组件**（App 顶栏「💻 练习场」按钮展开）：语言按钮
    （从 /api/runtimes 动态读，未安装的语言 disabled+提示）、**叠加式编辑器**
    （textarea 输入层文字透明 + Prism pre 视觉层 = IDE 彩色语法高亮）、
    Ctrl+Enter 快捷运行、Tab 插两空格、每语言独立草稿存 localStorage
    （key=`playgroundDrafts`）、HTML 输出渲染 iframe
  - `RUNTIME_INFO` 模块级状态（fetch /api/runtimes，fallback 假设常见语言可用）
  - `executeCode()` 统一执行入口（CodeBlock 和 Playground 共用）：
    browser 语言本地跑，server 语言 POST /api/run，400+client_side 时
    自动降级浏览器跑
  - `CodeBlock` 的 run 按钮现在对所有注册语言可用（不再 Python-only）；
    Prism 别名映射 `PRISM_LANG_ALIASES`（html→markup 等）
- **`index.html`**：已加 prism-markup / prism-r / prism-php 语言包；
  `SUPPORTED_PRISM_LANGS` 加了 r/php/markup
- **CSS**：playground（叠加编辑器两层字体/行高/padding 已严格一致）、
  章节导航栏、`.notes-run-preview` iframe、语言按钮全部已加

### F. i18n（用户要求：可切换语言，能扩展）
- `app.js` 顶部有完整 **`LANGUAGES` 字典**（zh/en 两个完整字典，~120 keys）
  + `t(key, params)` 取词（缺 key 回退英文，再缺返回 key 本身）+
  `detectUiLang()`（URL ?lang= > localStorage > navigator > zh）+
  `switchUiLang()`（写 localStorage + 整页刷新）
- **所有 UI 文案已换成 t() 调用**（block 标题、搜索栏、错误页、SetupPanel
  全部表单/消息、章节导航、playground 全部文案）
- **`LanguageToggle` 组件**（顶栏 🌐 按钮，下拉菜单，click-away 关闭）已加
- **加新语言 = 在 LANGUAGES 加一个字典条目**，组件零改动

## 四、❌ 未完成 / 已知问题（接手按优先级做）

### 1. 【最紧要】前端浏览器端验证没做完
Babel 浏览器编译**尚未最终确认无语法错误**。`node _check.jsx` 的
brace delta -2 很可能是假警报（i18n 字典字符串内 `{n}` 干扰），但没有
用浏览器实际打开页面确认。**接手第一件事**：
```
python -X utf8 server.py   # 后台跑
# 浏览器开 http://127.0.0.1:8080/?subject=default&lang=zh
# 1. 看页面是否渲染（白屏 = JSX 语法错误，看 console 报错行号）
# 2. 点「💻 练习场」→ 切语言按钮 → 运行 python/java/js/html
# 3. 点章节 ‹ › 按钮切章
# 4. 搜索栏搜 "task" / "电池" 看是否命中（index 已重建，应该能搜到）
```
如果白屏，报错会在浏览器 console；逐个修即可。改动都集中在
app.js 的 CodePlayground（~1475 行起）、ContentArea（~1819 行起）、
i18n 字典（~90-350 行）。

### 2. 搜索「沒有用」的用户侧根因未完全确认
heading 不入索引是明确的 bug 且已修。但用户说"沒有用"时到底搜了什么
词、当时页面什么状态，未确认（当时 server 可能还是旧 index）。
若浏览器验证后搜索仍失败，检查：
- `/api/search?subject=default` 是否 200 且 token 数 480
- 前端 `handleSearch`（~2704 行）的 tokenizeQuery 逻辑
- **多科目注意**：搜索是 per-subject 的（打开科目后才搜该科目，
  这正是用户要的行为——`fetchJson` GET 自动带 ?subject=）

### 3. server.py 顶部还有一处 f-string 语法曾修好（已 AST OK + 56/56 过）
`_run_process` 里 timeout 消息曾有 `RUN_CODE_TIMEOUT_SECONDS)` 漏 `{`，
**已修复**，AST parse 过。若 import server 报错请先跑
`python -X utf8 -c "import ast; ast.parse(open('server.py',encoding='utf-8').read())"`。

### 4. 【用户明确要求，未开始】代码注释/README 翻译成英文
用户原话："把code裏面和comment全部換成英文 readme.md那些也是"。
- **README.md 不存在**——需创建（英文，覆盖多科目图书馆、多文件增量、
  playground、i18n、setup、.env、运行方式）
- 需翻译注释的文件：`main.py`（~880 行）、`server.py`（~880 行）、
  `merger.py`、`schemas.py`、`parser.py`、`chunker.py`、`llm_engine.py`、
  `static/app.js`（中文注释 + 文档头）、`static/styles.css`、`index.html`
- **`llm_instruction.md` 特殊**：这是 LLM 提示词，其导师人设刻意用中文
  引导 + 保留英文关键句——这是用户要的"聪明的老师带一点点中文介绍"，
  **不要**把它翻译成纯英文；可考虑加英文对照说明但保持中文教学语气
- 注意：改 llm_instruction.md 后要删 `library/<subject>/output/cache/`
  才会重新生成笔记

### 5. 【未开始】source_file badge（SectionCard 显示来源文件）
schemas.py 已有 `source_file` 字段、merger 已写入，但
SectionCard **前端还没渲染**它（多文件科目时应显示"来自 b.pdf"徽章，
`source_file` 为空时隐藏）。

### 6. 【未验证】tutor 风格笔记重新生成
llm_instruction.md 已改过（tutor 人设：英文关键句保留 + 中文引导 +
纯 LaTeX 公式 + verbatim code），但 **default 科目的 data.json 还是旧
风格生成的**。想看到 tutor 风格需：
```
rm -rf library/default/output/cache/     # Git Bash
python -X utf8 main.py --subject default # 会花较长时间 + LLM 调用
```
（files_state.json 会跳过未变更文件的 LLM 调用——所以要先删 cache/
才强制重跑。注意：删 cache 后全部文件重新调用 LLM，确认用户想花这个成本）

### 7. Git 未提交
全部工作区改动**未 commit**（12 个文件 M + library/ untracked）。
用户之前说过"先commit"但按规矩 commit 前要再确认。commit 时按
Claude Code 规范加：
```
Co-Authored-By: Claude Code <noreply@anthropic.com>
```

### 8. 小清理
- 根目录 `_check.jsx`、`_verify_ui.py` 是排查工具，commit 前考虑删除或
  移到 tools/
- `tests/__pycache__/` 应加 .gitignore（若还没有）
- app.js CodePlayground 里有一个无用变量 `isActive`（写了没用，lint
  会报，不影响运行）

## 五、快速参考

### 重建某科目的搜索索引（不重跑 LLM）
```python
import json, sys, os
sys.path.insert(0, '.')
import merger
data = json.load(open('library/<subject>/output/data.json', encoding='utf-8'))
idx = merger.build_search_index_from_data(data)
with open('library/<subject>/output/search_index.json.tmp', 'w', encoding='utf-8') as f:
    json.dump(idx, f, ensure_ascii=False, indent=0)
os.replace('.tmp', 'library/<subject>/output/search_index.json')
```

### 新增一种 playground 语言（后端）
在 `server.py` 的 `LANGUAGE_RUNNERS` 加条目（python/java 是现成模板），
重跑 server 即可——前端按钮自动出现（读 /api/runtimes）。

### 新增 UI 语言
`app.js` 的 `LANGUAGES` 加一个字典（照抄 zh 结构全 key 翻译），
LanguageToggle 下拉自动出现。

### 当前数据
- library/default：2 个 PDF（Assignment_2_Report.pdf、source.pdf），
  19 sections，chapters [文档概览, Task 1, Task 2]，search index 480 tokens
