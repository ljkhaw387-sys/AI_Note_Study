/**
 * ============================================================
 * AI Study Notes Pipeline — frontend app (static/app.js)
 * ============================================================
 * Tech stack (CDN no-build architecture, no npm/webpack):
 *   - React 18.x (UMD globals: window.React / window.ReactDOM)
 *   - Babel standalone (compiles JSX in the browser)
 *   - KaTeX 0.16.x (formula rendering)
 *   - Prism.js 1.29.x (code highlighting)
 *   - Tailwind CDN (utility styles)
 *
 * Component tree (strictly mirrors spec §8):
 *   App                    root component, owns global state
 *   ├── StatusChecker       calls GET /api/status on mount (once only, polling forbidden)
 *   ├── ErrorBanner        fullscreen banner when /api/data fails
 *   ├── DarkModeToggle     toggles dark mode, persisted to localStorage
 *   ├── Sidebar            sticky, section navigation
 *   │   └── SectionNavItem
 *   ├── SearchBar          disabled when search is unavailable, shows "search unavailable"
 *   └── ContentArea
 *       └── SectionCard    expand/collapse card per section
 *           ├── SummaryBlock
 *           ├── BulletList
 *           ├── FormulaBlock   KaTeX rendering (pure LaTeX, frontend wraps $$)
 *           ├── CodeBlock      Prism.js highlighting
 *           ├── ImageBlock     hits the /api/images/ route
 *           └── ExampleBlock
 *
 * Constraints:
 *   - functional components + useState/useEffect/useRef only
 *   - class components, Redux/Zustand, DOM-traversal search, scanning
 *     data.json for search, and automatic polling are all forbidden
 *   - every fetch has error handling; unhandled rejections /
 *     blank-page crashes are forbidden
 */

/* ============================================================
 * 0. Destructure React from the UMD global (no import statements in a CDN setup)
 * ============================================================ */
const { useState, useEffect, useLayoutEffect, useRef, useMemo, useCallback, memo } = window.React;
const { createRoot } = window.ReactDOM;

/* ============================================================
 * 1. Global constants
 * ============================================================ */

/** Set of languages Prism supports (one-to-one with the language packs loaded in index.html).
 *  Languages outside the set fall back to plaintext display.
 *  To add a language: add the language-pack script in index.html + add the name here (the
 *  Prism pack name is an alias, e.g. html maps to markup). */
const SUPPORTED_PRISM_LANGS = new Set([
  'python',
  'javascript',
  'java',
  'c',
  'cpp',
  'bash',
  'json',
  'yaml',
  'sql',
  'r',
  'php',
  'markup', // Prism's pack name for html
]);

/** Prism language alias map: raw language name → Prism pack name (for highlight lookup).
 *  html → markup is the only common alias difference; other language names = pack names. */
const PRISM_LANG_ALIASES = {
  html: 'markup',
  htm: 'markup',
  js: 'javascript',
  py: 'python',
  python3: 'python',
  rscript: 'r',
};

/** localStorage key for dark mode */
const DARK_MODE_STORAGE_KEY = 'darkMode';

/** localStorage key for the UI language */
const LANG_STORAGE_KEY = 'notesLang';

/* ============================================================
 * 1a. i18n — UI language switching (extensible to more languages)
 * ============================================================ */

/**
 * Language resource table. Adding a language = adding one entry (a 2-3 letter code key + a
 * full dictionary); no component code changes needed — all UI copy is fetched via t(key).
 * A missing key falls back to English; if English lacks it too → return the key itself
 * (a readable hard failure).
 */
const LANGUAGES = {
  zh: {
    label: '中文',
    // General
    'app.title': '学习笔记',
    'nav.subjects': '科目选择',
    'nav.library': '📚 书架',
    'nav.pending': '待生成',
    'nav.sections': '个小节',
    // Top bar
    'topbar.upload': '＋ 上传新文件',
    'topbar.export': '⬇ 导出 Markdown',
    'topbar.export.hint': '把整份笔记下载为 Markdown 文件（含公式和代码）',
    'topbar.flashcards': '🃏 记忆卡片',
    'topbar.flashcards.hint': '用每节的要点做自测卡片：点击翻面，← → 切换',
    'topbar.dark.on': '☀️ 亮色',
    'topbar.dark.off': '🌙 暗色',
    'topbar.dark.title.on': '切换到亮色模式',
    'topbar.dark.title.off': '切换到暗色模式',
    'topbar.lang.label': '语言',
    'docmeta.total': '共 {n} 个小节',
    'modal.close': '关闭',
    // Search
    'search.label': '搜索笔记',
    'search.button': '搜索',
    'search.placeholder.ready': '搜索笔记内容…',
    'search.placeholder.loading': '正在加载搜索索引…',
    'search.placeholder.disabled': '搜索不可用',
    'search.message.unavailable': '搜索不可用',
    'search.message.noHits': '未找到相关内容',
    'search.results.title': '搜索结果',
    'search.results.query': '关键词：{query}',
    'search.results.count': '{n} 个小节包含该内容',
    'search.results.hits': '命中 {n} 个关键词',
    'search.results.back': '← 返回笔记',
    'search.results.empty': '没有找到包含该关键词的小节',
    // Content
    'section.unnamed': '未命名小节',
    'section.toc': '目录',
    'block.summary': '摘要',
    'block.bullets': '要点',
    'block.formulas': '公式',
    'block.code': '代码',
    'block.images': '插图',
    'block.examples': '示例',
    'review.title': '📋 全文复习摘要（{n} 个小节）',
    'review.expand': '展开全文摘要 ▾',
    'review.collapse': '收起全文摘要 ▴',
    'image.alt': '文档插图',
    'image.error': '图片加载失败（{path}）',
    'image.zoomHint': '点击放大查看',
    'run.button': '▶ 运行',
    'run.running': '运行中…',
    'run.noOutput': '（无输出）',
    'run.plotAlt': '运行输出图 {n}',
    'run.preview': 'HTML 预览',
    'run.clearOutput': '清空输出',
    'run.restart': '重置代码会话',
    'run.restartHint': '清空运行数据（变量/控制台），代码保留',
    // Code playground
    'playground.title': '代码练习场',
    'playground.mode.server': '本机沙盒运行',
    'playground.mode.browser': '浏览器内运行',
    'playground.runtimeMissing': '本机未安装该语言运行时',
    'playground.editorPlaceholder': '在这里写代码…（Ctrl+Enter 运行）',
    'playground.clear': '清空',
    'playground.clearConsole': '清空控制台',
    'playground.hidePreview': '隐藏预览',
    'topbar.playground': '💻 练习场',
    'topbar.backToNotes': '← 返回笔记',
    'topbar.delete': '🗑 删除笔记',
    'topbar.delete.deleting': '删除中…',
    'topbar.delete.hint': '删除本科目的已生成笔记（保留上传的源文件）',
    'topbar.delete.confirm': '确定删除科目「{subject}」的已生成笔记？\n（上传的源文件会保留，可随时重新生成）',
    'topbar.delete.fail': '删除失败：{msg}',
    'topbar.delete.confirmTitle': '删除笔记',
    'topbar.delete.confirmYes': '删除',
    'topbar.delete.confirmNo': '取消',
    // Section editing
    'edit.button': '✏️ 编辑',
    'edit.save': '💾 保存',
    'edit.saving': '保存中…',
    'edit.cancel': '取消',
    'edit.fail': '保存失败：{msg}',
    'edit.heading': '标题',
    'edit.placeholder.list': '每行一条…',
    'edit.placeholder.code': '代码内容…',
    'edit.addCode': '＋ 添加代码块',
    'edit.remove': '✕ 删除',
    'edit.imageDescPlaceholder': '图片说明…',
    'edit.emptyNotAllowed': '标题不能为空',
    // Page (section) navigation within a chapter
    'page.prev': '上一页',
    'page.next': '下一页',
    'page.position': '第 {n} / {m} 页',
    'page.positionGlobal': '{chapter} · 第 {n} / {m} 页',
    'run.exitCode': 'exit code: {n}',
    'empty.sections': '笔记内容为空（sections 数量为 0）',
    // Flashcards
    'flashcards.empty': '没有可用的记忆卡片（笔记里没有要点）',
    'flashcards.position': '{n} / {m} · 已记住 {k}/{t}',
    'flashcards.shuffle': '🔀 随机',
    'flashcards.unshuffle': '↩ 按顺序',
    'flashcards.flipHint': '点击或按空格键翻面',
    'flashcards.answerLabel': '出自：',
    'flashcards.prev': '上一张',
    'flashcards.next': '下一张',
    'flashcards.markKnown': '✓ 记住了',
    'flashcards.markUnknown': '✗ 没记住',
    'flashcards.unknownOnly': '只复习没记住',
    'flashcards.showAll': '显示全部',
    'flashcards.progress': '（已记住 {n}/{m}）',
    // Code fidelity flag (merger marks blocks not found verbatim in the source)
    'code.unverified': '⚠ 未核对',
    'code.unverified.hint': '此代码块与原文不完全一致（可能是 AI 转写偏差），请对照原始文档',
    // Errors / status
    'error.title': '无法加载笔记数据，请确认 server.py 正在运行',
    'error.hint.prefix': '启动命令：',
    'error.hint.mid': '，然后访问 ',
    'error.detail.expand': '展开错误详情 ▾',
    'error.detail.collapse': '收起错误详情 ▾',
    'error.unknown': '未知错误',
    'error.retry': '重试',
    'error.internal': '内部错误：data 状态异常（sections 缺失）',
    'error.invalidStatusResponse': '[GET /api/status] 响应格式非法（非 JSON 对象）',
    'error.invalidData': 'data.json 结构校验失败（缺少 sections 数组或字段形状非法）',
    'status.loading.status': '正在检查笔记数据状态…',
    'status.loading.data': '正在加载笔记数据…',
    'mount.noRoot': '应用挂载失败：找不到 #root 元素',
    'mount.renderFail': '应用渲染失败：',
    // Network errors
    'net.fail': '网络请求失败: {msg}',
    'net.json': 'JSON 解析失败（响应可能不是合法 JSON）',
    // Setup form
    'setup.title.embedded': '上传新学习资料',
    'setup.title.full': '数据尚未生成，请先运行 python main.py',
    'setup.hint.embedded': '选择新的 .pdf / .pptx 文件并生成，将追加到当前科目。',
    'setup.hint.full.1': '在下方表单直接上传文件、选择 LLM 并生成（等价于运行 ',
    'setup.hint.full.2': '）。命令行方式：上传 PDF/PPTX 到 ',
    'setup.hint.full.3': ' → 配置 ',
    'setup.hint.full.4': ' → ',
    'setup.hint.full.5': ' → ',
    'setup.hint.full.6': '。',
    'setup.subject.label': '科目名（新名字 = 新建科目，如 physics / cs101）',
    'setup.subject.placeholder': '如：physics、cs101、數學',
    'setup.file.label': '选择文件（.pdf / .pptx）',
    'setup.provider.label': '选择 LLM 服务商',
    'setup.provider.placeholder': '— 请选择 —',
    'setup.model.label': '模型（可选）与 API key',
    'setup.model.placeholder': '先选择 provider',
    'setup.model.default': '默认 {model}',
    'setup.apikey.placeholder': 'API key（仅保存在本机内存）',
    'setup.apikey.saved': '已保存（留空沿用）',
    'setup.generate': '生成笔记',
    'setup.generating': '生成中…',
    'setup.progress': '查看进度',
    'setup.refresh': '刷新',
    'setup.privacy': '🔒 API key 仅保存在本机 server 进程内存，不会写盘、不会回传浏览器。',
    'setup.configured': '✅ 当前配置：{provider} · {model}（来自 .env / 上次保存）',
    'setup.msg.noFile': '请先选择 .pdf 或 .pptx 文件',
    'setup.msg.noProvider': '请选择 LLM provider',
    'setup.msg.noKey': '请填写 API key',
    'setup.msg.badSubject': '科目名仅限字母/数字/下划线/连字符/中文（≤64 字），如 physics、cs101',
    'setup.msg.uploading': '正在上传 {file} 到「{subject}」…',
    'setup.msg.starting': '正在启动流水线（科目：{subject}）…',
    'setup.msg.started': '流水线已启动。点击"查看进度"按钮检查状态，完成后用"刷新"查看笔记。',
    'setup.msg.running': '生成仍在进行中… 可再次点击"查看进度"或稍后刷新页面。',
    'setup.msg.done': '生成完成，点击下方"刷新"查看笔记。',
    'setup.msg.failed': '生成失败（exit_code={code}）。请检查 API key / 文件后重试。 2=provider 非法 / 3=API key 缺失 / 5=全部 chunk 失败。',
    'setup.msg.progressFail': '[进度查询失败] {msg}',
    'setup.msg.uploadFail': '[上传失败] {msg}',
    'setup.msg.generateFail': '[启动失败] {msg}',
    'setup.msg.internal': '[内部错误] {msg}',
    'setup.msg.uploadHttp': '上传失败 HTTP {status}',
    'setup.msg.generateHttp': '启动失败 HTTP {status}',

    // UI-layer translation table for chapter names the MERGER coins itself
    // (document-derived names like "Task 1" are data and never translated).
    // Consumed by localizeChapterName.
    chapterNames: {
      'Document Overview': '文档概览',
    },
  },
  en: {
    label: 'English',
    'app.title': 'Study Notes',
    'nav.subjects': 'Subjects',
    'nav.library': '📚 Library',
    'nav.pending': 'pending',
    'nav.sections': ' sections',
    'topbar.upload': '＋ Upload new file',
    'topbar.export': '⬇ Export Markdown',
    'topbar.export.hint': 'Download the full notes as a Markdown file (formulas and code included)',
    'topbar.flashcards': '🃏 Flashcards',
    'topbar.flashcards.hint': 'Self-test cards from each section’s bullets: click to flip, ← → to navigate',
    'topbar.dark.on': '☀️ Light',
    'topbar.dark.off': '🌙 Dark',
    'topbar.dark.title.on': 'Switch to light mode',
    'topbar.dark.title.off': 'Switch to dark mode',
    'topbar.lang.label': 'Language',
    'docmeta.total': '{n} sections total',
    'modal.close': 'Close',
    'search.label': 'Search notes',
    'search.button': 'Search',
    'search.placeholder.ready': 'Search notes…',
    'search.placeholder.loading': 'Loading search index…',
    'search.placeholder.disabled': 'Search unavailable',
    'search.message.unavailable': 'Search unavailable',
    'search.message.noHits': 'No matching sections',
    'search.results.title': 'Search results',
    'search.results.query': 'Query: {query}',
    'search.results.count': '{n} sections contain this content',
    'search.results.hits': '{n} keyword hits',
    'search.results.back': '← Back to notes',
    'search.results.empty': 'No sections found containing this query',
    'section.unnamed': 'Unnamed section',
    'section.toc': 'Contents',
    'block.summary': 'Summary',
    'block.bullets': 'Key points',
    'block.formulas': 'Formulas',
    'block.code': 'Code',
    'block.images': 'Figures',
    'block.examples': 'Examples',
    'review.title': '📋 Full-document review ({n} sections)',
    'review.expand': 'Expand full summary ▾',
    'review.collapse': 'Collapse full summary ▴',
    'image.alt': 'Document figure',
    'image.error': 'Image failed to load ({path})',
    'image.zoomHint': 'Click to zoom in',
    'run.button': '▶ Run',
    'run.running': 'Running…',
    'run.noOutput': '(no output)',
    'run.plotAlt': 'Run output plot {n}',
    'run.preview': 'HTML preview',
    'run.clearOutput': 'Clear output',
    'run.restart': 'Restart code session',
    'run.restartHint': 'Clears run data (variables/console); the code itself stays',
    // Code playground
    'playground.title': 'Code Playground',
    'playground.mode.server': 'runs in local sandbox',
    'playground.mode.browser': 'runs in your browser',
    'playground.runtimeMissing': 'language runtime not installed on this machine',
    'playground.editorPlaceholder': 'Write code here… (Ctrl+Enter to run)',
    'playground.clear': 'Clear',
    'playground.clearConsole': 'Clear console',
    'playground.hidePreview': 'Hide preview',
    'topbar.playground': '💻 Playground',
    'topbar.backToNotes': '← Back to notes',
    'topbar.delete': '🗑 Delete notes',
    'topbar.delete.deleting': 'Deleting…',
    'topbar.delete.hint': "Delete this subject's generated notes (uploaded source files are kept)",
    'topbar.delete.confirm': "Delete the generated notes of subject \"{subject}\"?\n(uploaded source files are kept; you can regenerate anytime)",
    'topbar.delete.fail': 'Delete failed: {msg}',
    'topbar.delete.confirmTitle': 'Delete notes',
    'topbar.delete.confirmYes': 'Delete',
    'topbar.delete.confirmNo': 'Cancel',
    // Section editing
    'edit.button': '✏️ Edit',
    'edit.save': '💾 Save',
    'edit.saving': 'Saving…',
    'edit.cancel': 'Cancel',
    'edit.fail': 'Save failed: {msg}',
    'edit.heading': 'Heading',
    'edit.placeholder.list': 'One item per line…',
    'edit.placeholder.code': 'Code content…',
    'edit.addCode': '＋ Add code block',
    'edit.remove': '✕ Remove',
    'edit.imageDescPlaceholder': 'Image description…',
    'edit.emptyNotAllowed': 'Heading cannot be empty',
    // Page (section) navigation within a chapter
    'page.prev': 'Previous page',
    'page.next': 'Next page',
    'page.position': 'Page {n} / {m}',
    'page.positionGlobal': '{chapter} · Page {n} / {m}',
    'run.exitCode': 'exit code: {n}',
    'empty.sections': 'Notes are empty (0 sections)',
    // Flashcards
    'flashcards.empty': 'No flashcards available (no bullets in the notes)',
    'flashcards.position': '{n} / {m} · {k}/{t} known',
    'flashcards.shuffle': '🔀 Shuffle',
    'flashcards.unshuffle': '↩ In order',
    'flashcards.flipHint': 'Click or press space to flip',
    'flashcards.answerLabel': 'From:',
    'flashcards.prev': 'Previous',
    'flashcards.next': 'Next',
    'flashcards.markKnown': '✓ Got it',
    'flashcards.markUnknown': '✗ Missed it',
    'flashcards.unknownOnly': 'Review missed only',
    'flashcards.showAll': 'Show all',
    'flashcards.progress': '({n}/{m} known)',
    'code.unverified': '⚠ Unverified',
    'code.unverified.hint': 'This code block does not match the source document verbatim (possible AI transcription drift) — cross-check the original',
    'error.title': 'Cannot load notes — is server.py running?',
    'error.hint.prefix': 'Start with: ',
    'error.hint.mid': ', then open ',
    'error.detail.expand': 'Expand error details ▾',
    'error.detail.collapse': 'Collapse error details ▴',
    'error.unknown': 'Unknown error',
    'error.retry': 'Retry',
    'error.internal': 'Internal error: data state invalid (sections missing)',
    'error.invalidStatusResponse': '[GET /api/status] invalid response shape (not a JSON object)',
    'error.invalidData': 'data.json structure check failed (sections array missing or invalid field shape)',
    'status.loading.status': 'Checking notes status…',
    'status.loading.data': 'Loading notes data…',
    'mount.noRoot': 'App failed to mount: #root element not found',
    'mount.renderFail': 'App failed to render:',
    'net.fail': 'Network request failed: {msg}',
    'net.json': 'JSON parse failed (response is not valid JSON)',
    'setup.title.embedded': 'Upload new study material',
    'setup.title.full': 'Notes not generated yet — run python main.py first',
    'setup.hint.embedded': 'Pick a new .pdf / .pptx file and generate; it is appended to this subject.',
    'setup.hint.full.1': 'Upload a file, choose an LLM and generate below (equivalent to running ',
    'setup.hint.full.2': '). CLI route: copy PDF/PPTX into ',
    'setup.hint.full.3': ' → set up ',
    'setup.hint.full.4': ' → ',
    'setup.hint.full.5': ' → ',
    'setup.hint.full.6': '.',
    'setup.subject.label': 'Subject (new name = new subject, e.g. physics / cs101)',
    'setup.subject.placeholder': 'e.g. physics, cs101',
    'setup.file.label': 'Choose file (.pdf / .pptx)',
    'setup.provider.label': 'Choose LLM provider',
    'setup.provider.placeholder': '— choose —',
    'setup.model.label': 'Model (optional) and API key',
    'setup.model.placeholder': 'choose a provider first',
    'setup.model.default': 'default {model}',
    'setup.apikey.placeholder': 'API key (stored in local memory only)',
    'setup.apikey.saved': 'saved (leave blank to reuse)',
    'setup.generate': 'Generate notes',
    'setup.generating': 'Generating…',
    'setup.progress': 'Check progress',
    'setup.refresh': 'Refresh',
    'setup.privacy': '🔒 The API key stays in the local server process memory only — never written to disk or sent back to the browser.',
    'setup.configured': '✅ Current config: {provider} · {model} (from .env / last saved)',
    'setup.msg.noFile': 'Please choose a .pdf or .pptx file first',
    'setup.msg.noProvider': 'Please choose an LLM provider',
    'setup.msg.noKey': 'Please enter the API key',
    'setup.msg.badSubject': 'Subject names: letters/digits/underscore/hyphen/Chinese only (≤64 chars), e.g. physics, cs101',
    'setup.msg.uploading': 'Uploading {file} to "{subject}"…',
    'setup.msg.starting': 'Starting pipeline (subject: {subject})…',
    'setup.msg.started': 'Pipeline started. Click "Check progress" to see status, then "Refresh" to view notes.',
    'setup.msg.running': 'Still generating… click "Check progress" again or refresh later.',
    'setup.msg.done': 'Generation done — click "Refresh" below to view the notes.',
    'setup.msg.failed': 'Generation failed (exit_code={code}). Check the API key / file and retry. 2=invalid provider / 3=missing key / 5=all chunks failed.',
    'setup.msg.progressFail': '[Progress check failed] {msg}',
    'setup.msg.uploadFail': '[Upload failed] {msg}',
    'setup.msg.generateFail': '[Start failed] {msg}',
    'setup.msg.internal': '[Internal error] {msg}',
    'setup.msg.uploadHttp': 'Upload failed HTTP {status}',
    'setup.msg.generateHttp': 'Start failed HTTP {status}',

    // UI-layer translation table for chapter names the MERGER coins itself
    // (document-derived names like "Task 1" are data and never translated).
    // Consumed by localizeChapterName.
    chapterNames: {
      '文档概览': 'Document Overview',
    },
  },
};

/**
 * Resolve the current UI language: URL ?lang= > localStorage > browser language > 'zh'.
 * Only accepts language codes defined in LANGUAGES (unknown values fall back to zh).
 */
function detectUiLang() {
  try {
    const params = new URLSearchParams(window.location.search);
    const fromUrl = params.get('lang');
    if (fromUrl && LANGUAGES[fromUrl]) return fromUrl;
  } catch (e) {
    /* URLSearchParams unavailable → next level */
  }
  const stored = safeGetLocalStorage(LANG_STORAGE_KEY);
  if (stored && LANGUAGES[stored]) return stored;
  // Browser-language heuristic (zh* → zh, otherwise → en)
  try {
    const nav = (navigator.language || '').toLowerCase();
    if (nav.indexOf('zh') === 0) return 'zh';
  } catch (e) {
    /* navigator unavailable → default */
  }
  return 'zh';
}

/** Current UI language code ('zh' / 'en' / …). Mutable: the language toggle
 * updates it and bumps a React state so the whole tree re-renders in place —
 * no page reload, no lost reading position (reload-free switching). */
let UI_LANG = detectUiLang();
/** Language epoch: bumped on every switch; App renders it into a key so all
 * components re-render with the fresh UI_LANG without remounting state. */
let UI_LANG_EPOCH = 0;

/**
 * Lookup function: t('key', {n: 3}) → copy in the current language; missing key falls back
 * to English, then to the key itself. Template placeholders {xxx} are replaced from params.
 * @param {string} key copy key in LANGUAGES
 * @param {object} [params] placeholder params (e.g. {n: 3} → "{n}" replaced with "3")
 * @returns {string} the translated copy
 */
function t(key, params) {
  let text = (LANGUAGES[UI_LANG] && LANGUAGES[UI_LANG][key]);
  if (text === undefined) text = LANGUAGES.en[key];
  if (text === undefined) return key;
  if (params) {
    for (const k in params) {
      text = text.split('{' + k + '}').join(String(params[k]));
    }
  }
  return text;
}

/**
 * Switch the UI language: update the module-level UI_LANG and bump the epoch.
 * The App subscribes to the epoch (useState + effect below) and re-renders the
 * whole tree in place — instant, no navigation, reading position preserved.
 * localStorage + URL are still updated so links stay shareable and reloads
 * keep the chosen language.
 * @param {string} lang target language code (must be defined in LANGUAGES)
 */
function switchUiLang(lang) {
  if (!LANGUAGES[lang] || lang === UI_LANG) return;
  UI_LANG = lang;
  UI_LANG_EPOCH += 1;
  safeSetLocalStorage(LANG_STORAGE_KEY, lang);
  try {
    const params = new URLSearchParams(window.location.search);
    params.set('lang', lang);
    window.history.replaceState(null, '', '?' + params.toString() + window.location.hash);
  } catch (e) {
    /* history unavailable → localStorage alone is fine */
  }
  window.dispatchEvent(new CustomEvent('notes-lang-change'));
}

/* ============================================================
 * 2. Utility functions
 * ============================================================ */

/**
 * Query tokenizer, exactly matching the backend (merger.py tokenize_text).
 * Rules (see spec §5.10):
 *   - regex \w+ extracts English words and digits (Python \w includes Unicode letters)
 *   - Chinese is split per single Han character
 * The implementation aligns with the backend statement by statement: lower() first, then
 * split contiguous segments with the \w+-equivalent regex ([\p{L}\p{N}_]+, u flag enables
 * Unicode properties); within a segment, Chinese characters are emitted as single-character
 * tokens while non-Chinese parts are kept as whole segments.
 * The Chinese range matches the backend _CJK_RE: the base block 一-鿿 + Extension A 㐀-䶿.
 * @param {string} query the raw query string entered by the user
 * @returns {string[]} token list (in order of appearance, not deduplicated)
 */
function tokenizeQuery(query) {
  // Defensive handling: non-string or empty values return an empty array
  if (typeof query !== 'string') return [];
  const tokens = [];
  const lower = query.toLowerCase();
  // \w+-equivalent segments (Unicode letters / digits / underscore), aligned with Python re \w
  const segments = lower.match(/[\p{L}\p{N}_]+/gu) || [];
  // Single-CJK-character test (matches backend _CJK_RE = [一-鿿㐀-䶿])
  const isCjk = /[一-鿿㐀-䶿]/;
  for (const segment of segments) {
    // Within a segment: Chinese characters are emitted singly, the rest (letters/digits) accumulate into whole words
    let buffer = '';
    for (const ch of segment) {
      if (isCjk.test(ch)) {
        if (buffer) {
          tokens.push(buffer);
          buffer = '';
        }
        tokens.push(ch);
      } else {
        buffer += ch;
      }
    }
    if (buffer) tokens.push(buffer);
  }
  return tokens;
}

/* ============================================================
 * 1b. Subject context (multi-subject library mode)
 * ============================================================ */

/** localStorage key for the current subject */
const SUBJECT_STORAGE_KEY = 'notesSubject';

/** Subject name validity (exactly matching server.py / main.py _valid_subject:
 *  letters/digits/underscore/hyphen/Chinese only, 1-64 chars, path separators and dots forbidden) */
const SUBJECT_NAME_RE = /^[A-Za-z0-9_-一-鿿]{1,64}$/;

/**
 * Read the current subject: URL ?subject= takes priority (shareable/bookmarkable links),
 * then localStorage (remembers the last browsed subject across sessions), fallback 'default'.
 * @returns {string} a valid subject name (invalid input always falls back to default)
 */
function getCurrentSubject() {
  try {
    const params = new URLSearchParams(window.location.search);
    const fromUrl = params.get('subject');
    if (fromUrl && SUBJECT_NAME_RE.test(fromUrl)) return fromUrl;
  } catch (e) {
    /* URLSearchParams unavailable (extreme environment) → fall through to the localStorage branch */
  }
  const stored = safeGetLocalStorage(SUBJECT_STORAGE_KEY);
  if (stored && SUBJECT_NAME_RE.test(stored)) return stored;
  return 'default';
}

/** Current subject (module-level constant: fixed for the page lifetime; switching subjects = a full page navigation) */
const CURRENT_SUBJECT = getCurrentSubject();

/**
 * Switch subject: write localStorage to remember + full-page navigate to ?subject=<name>.
 * A full navigation keeps each subject's expanded/search/lazy-render state fully isolated,
 * consistent with the existing "refresh button = window.location.reload()" pattern.
 * @param {string} subject target subject name (must pass SUBJECT_NAME_RE validation before calling)
 */
function switchSubject(subject) {
  safeSetLocalStorage(SUBJECT_STORAGE_KEY, subject);
  window.location.href = '?subject=' + encodeURIComponent(subject);
}

/**
 * Convert an image path to a /api/images/<filename>?subject= request URL.
 * The path in the data looks like "output/images/page_003_img_01.png";
 * the "output/images/" prefix must be stripped (tolerating forward/back
 * slashes and bare filenames without the prefix). The subject comes from
 * the module-level CURRENT_SUBJECT (images render only with their own
 * subject's data.json, so the ordering is safe).
 * @param {string} imagePath the images[].path field from data.json
 * @returns {string} request URL, e.g. "/api/images/page_003_img_01.png?subject=default"
 */
function toImageUrl(imagePath) {
  // Defensive: empty values return an empty string; the caller skips rendering
  if (typeof imagePath !== 'string' || imagePath.trim() === '') return '';
  // Normalize forward and back slashes, then strip the known prefix
  const normalized = imagePath.replace(/\\/g, '/');
  const stripped = normalized.replace(/^\/?(?:output\/)?images\//i, '');
  // encodeURIComponent guards against special characters in paths and subject names
  return (
    '/api/images/' +
    encodeURIComponent(stripped) +
    '?subject=' +
    encodeURIComponent(CURRENT_SUBJECT)
  );
}

/**
 * Safely read localStorage (defends against private mode / storage-disabled environments).
 * @param {string} key
 * @returns {string | null}
 */
function safeGetLocalStorage(key) {
  try {
    return window.localStorage.getItem(key);
  } catch (e) {
    // localStorage unavailable → silently return null (dark mode falls back to system preference)
    return null;
  }
}

/**
 * Safely write localStorage (defends against storage being disabled / quota overflow).
 * @param {string} key
 * @param {string} value
 */
function safeSetLocalStorage(key, value) {
  try {
    window.localStorage.setItem(key, value);
  } catch (e) {
    // Write failure does not affect functionality (only effective for this session)
  }
}

/**
 * Safe JSON fetch wrapper: all network requests go through here, guaranteeing
 * - non-2xx status codes throw an Error carrying the status
 * - JSON parse failures throw an explicit Error
 * - network/unreachable-server failures throw the original exception
 * GET requests automatically append the current subject (?subject=); for POST
 * the caller includes the subject field in the body.
 * @param {string} url request URL (GET appends the subject parameter automatically)
 * @param {object} [options] fetch options (for POST the caller passes method/body)
 * @returns {Promise<any>} the parsed JSON data
 */
async function fetchJson(url, options) {
  let requestUrl = url;
  // GET request (no options or method GET) → automatically append ?subject=
  if (!options || (options.method || 'GET').toUpperCase() === 'GET') {
    requestUrl =
      url + (url.indexOf('?') === -1 ? '?' : '&') + 'subject=' + encodeURIComponent(CURRENT_SUBJECT);
  }
  let response;
  try {
    response = await fetch(requestUrl, options || {
      method: 'GET',
      headers: { Accept: 'application/json' },
    });
  } catch (networkError) {
    // Network-layer failure (server not started / DNS failure / offline)
    const msg = networkError && networkError.message ? networkError.message : String(networkError);
    throw new Error(t('net.fail').replace('{msg}', msg));
  }
  if (!response.ok) {
    throw new Error('HTTP ' + response.status + ' ' + response.statusText);
  }
  try {
    return await response.json();
  } catch (parseError) {
    throw new Error(t('net.json'));
  }
}

/**
 * Runtime info (GET /api/runtimes): per-language server/browser execution mode
 * and availability. Module-level singleton + async load:
 * - initial fallback (before fetch completes): python/java/js common languages all runnable
 * - on fetch completion, written into RUNTIME_INFO (components read the new value on re-render)
 * - fetch failure (server not started etc.) → silently keep the fallback
 * Components do not subscribe to changes (avoiding a state layer just for this): the playground
 * re-reads it when opened, and CodeBlock's runnable check uses the conservative fallback.
 */
const RUNTIME_INFO = {
  loaded: false,
  languages: [],        // [{name, aliases, mode, available}]
  availableByAlias: {   // alias → available (fast lookup, includes all aliases)
    python: true,
    python3: true,
    py: true,
    java: true,
    javascript: true,
    js: true,
    html: true,
  },
};

fetchJson('/api/runtimes')
  .then(function (info) {
    if (info && typeof info === 'object' && Array.isArray(info.languages)) {
      RUNTIME_INFO.languages = info.languages;
      const byAlias = {};
      info.languages.forEach(function (l) {
        if (l && Array.isArray(l.aliases)) {
          l.aliases.forEach(function (a) {
            byAlias[a] = l.available === true;
          });
        }
      });
      RUNTIME_INFO.availableByAlias = byAlias;
      RUNTIME_INFO.loaded = true;
    }
  })
  .catch(function () {
    /* Silent: /api/runtimes failure → keep the fallback values (all common languages runnable) */
  });

/**
 * Defensive data validation: data.json must contain a sections array and every
 * section's key fields must have the right shape. Corrupt data returns null and the
 * caller shows the fullscreen ErrorBanner (blank-page crashes are forbidden).
 * @param {any} data
 * @returns {boolean}
 */
function isValidData(data) {
  if (!data || typeof data !== 'object') return false;
  if (!Array.isArray(data.sections)) return false;
  return data.sections.every(function (s) {
    return (
      s &&
      typeof s === 'object' &&
      typeof s.section_index === 'number' &&
      typeof s.raw_heading === 'string'
    );
  });
}

/* ============================================================
 * 3. Basic display components
 * ============================================================ */

/**
 * SummaryBlock —— the section summary block.
 * Not rendered when summary is empty (the spec allows empty-string fields).
 */
function SummaryBlock({ summary }) {
  if (!summary || typeof summary !== 'string' || summary.trim() === '') {
    return null;
  }
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">{t('block.summary')}</h4>
      <p className="text-sm leading-relaxed" style={{ color: 'var(--notes-text)' }}>
        {summary}
      </p>
    </div>
  );
}

/**
 * BulletList —— the key-points list.
 * Not rendered when bullets is an empty array.
 */
function BulletList({ bullets }) {
  if (!Array.isArray(bullets) || bullets.length === 0) return null;
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">{t('block.bullets')}</h4>
      <ul className="notes-bullet-list">
        {bullets.map(function (b, i) {
          return <li key={i}>{typeof b === 'string' ? b : String(b)}</li>;
        })}
      </ul>
    </div>
  );
}

/**
 * FormulaBlock —— the formula block (KaTeX rendering).
 * Spec requirements:
 *   - the formulas field stores pure LaTeX (no $$, \[, \])
 *   - block-formula semantics ($$...$$) are achieved equivalently with
 *     KaTeX displayMode: true (the KaTeX API does not accept literal $$
 *     delimiters; passing "$$x$$" always throws a ParseError)
 *   - KaTeX rendering exceptions (try/catch) → fallback showing the raw LaTeX
 *   - crashing is forbidden
 * useMemo caches the rendered result (the same formula is not rendered twice).
 */
function FormulaBlock({ formula }) {
  const latex = typeof formula === 'string' ? formula : String(formula);

  // useMemo cache: don't call katex.renderToString again while the input LaTeX is unchanged
  const rendered = useMemo(
    function () {
      // KaTeX not loaded (CDN failure) → go straight to fallback
      if (typeof window.katex === 'undefined' || !window.katex) {
        return { ok: false, html: null, latex: latex };
      }
      try {
        // displayMode: true carries the block-formula semantics of $$...$$.
        // Note: the KaTeX API does not accept literal $$ delimiters — passing
        // "$$...$$" reliably throws a ParseError ("Can't use function '$' in
        // math mode", see KaTeX issues #665/#2805), which would degrade every
        // formula to raw text. So pure LaTeX is passed here directly (the spec
        // §8 "wrap in $$" block semantics are equivalently achieved via
        // displayMode: true)
        const html = window.katex.renderToString(latex, {
          displayMode: true,
          throwOnError: true, // throw; the catch downgrades to fallback
          strict: 'ignore',
        });
        return { ok: true, html: html, latex: latex };
      } catch (e) {
        // Render failure → fallback: show the raw LaTeX text; never crash
        return { ok: false, html: null, latex: latex };
      }
    },
    [latex]
  );

  if (rendered.ok) {
    // The dangerouslySetInnerHTML content comes from katex.renderToString;
    // KaTeX HTML-escapes the LaTeX source text, so it is safe and controlled
    return (
      <div
        className="notes-formula katex-display"
        dangerouslySetInnerHTML={{ __html: rendered.html }}
      />
    );
  }
  // Fallback: show the raw LaTeX as plain text (monospace font, easy to eyeball)
  return <pre className="notes-formula-fallback">{rendered.latex}</pre>;
}

/** Formula container: title + multiple FormulaBlocks; not rendered for an empty array */
function FormulaList({ formulas }) {
  if (!Array.isArray(formulas) || formulas.length === 0) return null;
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">{t('block.formulas')}</h4>
      {formulas.map(function (f, i) {
        return <FormulaBlock key={i} formula={f} />;
      })}
    </div>
  );
}

/**
 * CodeBlock —— the code block (Prism.js highlighting + one-click run).
 * Spec requirement: language not in the supported list → fallback plaintext.
 * Runnable languages (server-side sandbox / browser-side execution) get a
 * "▶ Run" button: POST /api/run sandbox execution or local browser execution,
 * with output shown below the code block — matching the "coding subjects need
 * a small place to run code" requirement.
 * useEffect calls Prism.highlight after the DOM mounts (Prism.util.encode
 * HTML-entity-escapes the output first, so it is safe).
 */

/**
 * Browser-side code execution (js / html languages):
 * - js: new Function wrapped in try/catch, console.log redirected to the output buffer
 * - html: directly returns a preview marker (rendered by the playground's iframe)
 * Returns {ok, stdout, stderr, exit_code, timed_out, preview_html?}
 */
/* ============================================================
 * 3b. JS REPL session (persistent state across code blocks / sections)
 * ============================================================
 * A hidden sandboxed iframe keeps one long-lived JavaScript session:
 * code run in section 1 (const/let/var, functions) stays alive for
 * section 2, 3, … — the "chapter workbook" behavior. Leaving the
 * chapter (App-level unmount) tears the session down; restart() clears
 * the session state but keeps the source code.
 *
 * Protocol (postMessage, both directions JSON):
 *   parent → iframe : {id, code}                       run request
 *   iframe → parent : {id, ok, stdout, stderr, error}  result
 * The console inside the iframe is proxied back line by line.
 */
const JS_REPL = {
  _iframe: null,        // the hidden iframe (lazy-created)
  _seq: 0,              // request id counter
  _pending: new Map(),  // id → {resolve, reject}
  _listener: null,      // the mounted message listener (added once)
  _ready: false,        // the iframe's boot handshake was received
  _bootWaiters: [],     // callbacks waiting for the iframe to finish booting

  /** The iframe bootstrap document: a postMessage REPL inside a sandbox.
   * On boot it posts {replReady: true} so the parent knows the message
   * listener is live — a fixed-delay post raced srcdoc boot and lost the
   * first run of every fresh session (the message arrived before the
   * listener existed and was dropped → 5s timeout). */
  _doc:
    '<!DOCTYPE html><html><head><meta charset="utf-8"></head><body>' +
    '<script>' +
    'var logs = [];' +
    'function fmt(a){ if (a === null) return "null"; if (Array.isArray(a)) return JSON.stringify(a);' +
    ' if (typeof a === "object") { try { return JSON.stringify(a); } catch (e) { return String(a); } }' +
    ' if (typeof a === "string") return a; return String(a); }' +
    'function emit(level, args){ var line = Array.prototype.map.call(args, fmt).join(" ");' +
    ' logs.push({level: level, text: line}); }' +
    'var consoleProxy = { log: function(){ emit("log", arguments); }, info: function(){ emit("log", arguments); },' +
    ' warn: function(){ emit("warn", arguments); }, error: function(){ emit("error", arguments); } };' +
    'window.console = consoleProxy;' +
    'window.addEventListener("message", function(ev){' +
    ' var msg = ev.data; if (!msg || typeof msg !== "object" || typeof msg.code !== "string") return;' +
    ' var response = { id: msg.id, ok: true, stdout: "", stderr: "", error: null };' +
    ' try { var fn = new Function("console", msg.code); var result = fn(consoleProxy);' +
    '  if (result !== undefined) consoleProxy.log(result); }' +
    ' catch (e) { response.ok = false; response.error = String(e && e.message ? e.message : e); }' +
    ' response.stdout = logs.filter(function(l){ return l.level !== "error"; })' +
    '  .map(function(l){ return l.text; }).join("\\n");' +
    ' response.stderr = logs.filter(function(l){ return l.level === "error"; })' +
    '  .map(function(l){ return l.text; }).join("\\n");' +
    ' logs = [];' +
    ' ev.source.postMessage(response, "*");' +
    '});' +
    'try { parent.postMessage({ replReady: true }, "*"); } catch (e) {}' +
    '</scr' + 'ipt></body></html>',

  /** Get (or lazily create) the session iframe. */
  _frame() {
    if (this._iframe) return this._iframe;
    const el = document.createElement('iframe');
    el.setAttribute('sandbox', 'allow-scripts');
    el.setAttribute('aria-hidden', 'true');
    el.style.display = 'none';
    el.srcdoc = this._doc;
    document.body.appendChild(el);
    this._iframe = el;
    this._ready = false;
    if (!this._listener) {
      this._listener = function (ev) {
        let msg;
        try {
          msg = ev.data;
        } catch (e) {
          return;
        }
        if (!msg || typeof msg !== 'object') return;
        // Boot handshake: the iframe's listener is live from this moment on
        if (msg.replReady === true) {
          JS_REPL._ready = true;
          const waiters = JS_REPL._bootWaiters;
          JS_REPL._bootWaiters = [];
          for (let i = 0; i < waiters.length; i++) waiters[i]();
          return;
        }
        if (typeof msg.id !== 'number') return;
        const waiter = JS_REPL._pending.get(msg.id);
        if (waiter) {
          JS_REPL._pending.delete(msg.id);
          waiter(msg);
        }
      };
      window.addEventListener('message', this._listener);
    }
    return this._iframe;
  },

  /** Whether the session is alive (an iframe exists). */
  get alive() {
    return this._iframe != null;
  },

  /** Tear the session down (leaving the chapter / restart). State is lost. */
  destroy() {
    if (this._iframe) {
      this._iframe.remove();
      this._iframe = null;
    }
    this._ready = false;
    this._bootWaiters = [];
    this._pending.clear();
  },

  /** Run code inside the persistent session. Returns the result object. */
  run(code) {
    return new Promise(
      function (resolve) {
        const frame = JS_REPL._frame();
        const id = ++JS_REPL._seq;
        // NEVER touch frame.contentWindow.document: a srcdoc iframe sandboxed
        // with only allow-scripts has an OPAQUE origin, so reading .document
        // (even .readyState) throws a cross-origin SecurityError. Instead the
        // iframe posts {replReady} on boot; run() waits for it (or proceeds
        // immediately when already booted) before posting the code.
        function post() {
          JS_REPL._pending.set(id, resolve);
          try {
            frame.contentWindow.postMessage({ id: id, code: code }, '*');
          } catch (e) {
            JS_REPL._pending.delete(id);
            resolve({ ok: false, stdout: '', stderr: String(e && e.message ? e.message : e), error: 'postMessage failed', exit_code: 1 });
          }
        }
        if (JS_REPL._ready) {
          post();
        } else {
          JS_REPL._bootWaiters.push(post);
        }
        // Timeout guard: a sandboxed iframe that never answers (extreme case)
        setTimeout(function () {
          if (JS_REPL._pending.has(id)) {
            JS_REPL._pending.delete(id);
            resolve({ ok: false, stdout: '', stderr: 'REPL session timeout', error: 'timeout', exit_code: 1 });
          } else if (JS_REPL._pending.size === 0) {
            // Still waiting for the boot handshake itself (iframe never came
            // up) → flush this run's queued post so it isn't lost silently
            const w = JS_REPL._bootWaiters;
            for (let i = 0; i < w.length; i++) {
              if (w[i] === post) {
                JS_REPL._bootWaiters = w.filter(function (f) { return f !== post; });
                resolve({ ok: false, stdout: '', stderr: 'REPL session failed to start', error: 'boot timeout', exit_code: 1 });
                return;
              }
            }
          }
        }, 5000);
      }
    );
  },
};

async function runInBrowser(code, lang) {
  if (lang === 'html' || lang === 'htm') {
    // HTML is rendered in an iframe (the sandbox attribute disables everything except scripts)
    return {
      ok: true,
      stdout: '',
      stderr: '',
      exit_code: 0,
      timed_out: false,
      preview_html: code,
    };
  }
  // JavaScript with a persistent REPL session: state survives across code
  // blocks and sections within the chapter (see JS_REPL above)
  if (lang === 'js' || lang === 'javascript') {
    const r = await JS_REPL.run(code);
    return {
      ok: r.ok !== false,
      stdout: r.stdout || '',
      stderr: r.stderr || (r.error ? String(r.error) : ''),
      exit_code: r.ok !== false ? 0 : 1,
      timed_out: false,
    };
  }
  // Other languages in the browser: not reachable (registry routes them); defensive no-op
  return {
    ok: false,
    stdout: '',
    stderr: 'language not runnable in the browser: ' + lang,
    exit_code: 1,
    timed_out: false,
  };
}

/**
 * Chapter code session for server-side languages (python / R / …).
 *
 * JS keeps a persistent REPL iframe, but server-side runs are fresh processes:
 * a variable defined on page 1 is gone by page 2. To give the same "chapter =
 * one workbook" feel, we replay: each successful run is appended to the
 * chapter's history; the next run in the same chapter concatenates the history
 * before the new snippet (state from earlier pages carries forward, exactly
 * like re-running a notebook top-to-bottom). Restart / chapter switch clears it.
 *
 * Keyed by subject + chapter index; the store is module-level (survives page
 * navigation, cleared on chapter change and restart).
 */
const CHAPTER_SESSION = {
  _store: new Map(),   // key → { runs: [{language, code}], }

  /** History entry list for a session key (creating on first access). */
  history(key) {
    if (!this._store.has(key)) {
      this._store.set(key, { runs: [] });
    }
    return this._store.get(key);
  },

  /** Clear one session (chapter switch / restart). Missing key = no-op. */
  clear(key) {
    this._store.delete(key);
  },

  /** Clear everything (defensive; data reload). */
  clearAll() {
    this._store.clear();
  },
};

/**
 * Unified code execution entry (shared by CodeBlock and CodePlayground):
 * - browser languages (js/html) → runInBrowser (js keeps its own REPL session)
 * - server-side languages → POST /api/run (the language registry lives server-side);
 *   with a sessionKey, previous successful runs in the same session are replayed
 *   first (chapter workbook semantics)
 * @param {string} code source code
 * @param {string} language language name (e.g. 'python' / 'java' / 'js')
 * @param {string} [sessionKey] chapter session key (server-side replay; omit = standalone)
 * @returns {Promise<{ok, stdout, stderr, exit_code, timed_out, preview_html?}>}
 */
async function executeCode(code, language, sessionKey) {
  const lang = (language || '').toLowerCase().trim();
  // Browser-side language: js (node could also go through the server, but the browser is faster)
  if (lang === 'javascript' || lang === 'js') {
    return runInBrowser(code, 'js');
  }
  if (lang === 'html' || lang === 'htm') {
    return runInBrowser(code, 'html');
  }
  // Server-side sandbox (python / java / r / php / …)
  // Replay: prepend earlier successful runs of the SAME language from the session
  let fullCode = code;
  if (sessionKey) {
    const prior = CHAPTER_SESSION.history(sessionKey).runs.filter(function (r) {
      return r.language === lang;
    });
    if (prior.length > 0) {
      fullCode =
        prior
          .map(function (r) { return r.code; })
          .join('\n') + '\n' + code;
    }
  }
  const resp = await fetch('/api/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code: fullCode, language: lang }),
  });
  const result = await resp.json().catch(function () {
    return {};
  });
  if (!resp.ok) {
    // 400 with client_side → run locally in the frontend; runtime_missing → user notice
    if (result && result.client_side) {
      return runInBrowser(code, lang);
    }
    throw new Error(result && result.error ? result.error : 'HTTP ' + resp.status);
  }
  // Success → record the snippet in the session history (failed runs leave no state)
  if (sessionKey && result && result.ok) {
    CHAPTER_SESSION.history(sessionKey).runs.push({ language: lang, code: code });
  }
  return result;
}

function CodeBlock({ language, code, sessionKey, unverified }) {
  const codeRef = useRef(null);
  const rawCode = typeof code === 'string' ? code : String(code == null ? '' : code);
  const rawLang = typeof language === 'string' ? language.toLowerCase().trim() : '';
  // After alias normalization (html → markup), if not in the supported list → plaintext
  const normalized = PRISM_LANG_ALIASES[rawLang] || rawLang;
  const lang = SUPPORTED_PRISM_LANGS.has(normalized) ? normalized : 'plaintext';
  // Runnable languages: any language registered in the runner registry gets a
  // run button. Known but not installed (e.g. r on this machine) → button stays
  // visible but disabled with a "runtime not installed" tooltip, so students
  // see the language is runnable in principle instead of the button silently
  // disappearing (which read as "run does not work").
  const registered =
    RUNTIME_INFO &&
    RUNTIME_INFO.availableByAlias &&
    Object.prototype.hasOwnProperty.call(RUNTIME_INFO.availableByAlias, rawLang);
  const runtimeMissing =
    registered && RUNTIME_INFO.availableByAlias[rawLang] !== true;

  // ── Run state machine: '' idle | 'running' | 'done' | 'error' ──
  const [runState, setRunState] = useState('');
  const [runOutput, setRunOutput] = useState(null); // {ok, exit_code, stdout, stderr, timed_out, preview_html, images}
  // Plot images from the run output (server-side base64 PNGs); defensive
  // filter keeps corrupt entries from breaking the map below
  const runImages = Array.isArray(runOutput && runOutput.images)
    ? runOutput.images.filter(function (img) { return img && typeof img.data === 'string'; })
    : [];
  // Zoomed plot: {src, caption} | null (shared ImageLightbox component)
  const [plotZoom, setPlotZoom] = useState(null);

  useEffect(
    function () {
      const el = codeRef.current;
      // Element not mounted → do nothing (crashing is forbidden)
      if (!el) return;
      // Prism not loaded (CDN failure) / language pack missing / plaintext → plain text
      // Note: the effect fully takes over the <code> content (textContent/innerHTML);
      // the children React renders are always empty, avoiding a conflict between Prism
      // rewriting innerHTML and React's DOM ownership (when rawCode changes, React's
      // update to the already-replaced text nodes would fail). Prism.highlight
      // HTML-entity-escapes the code before output (Prism.util.encode), so it is XSS-safe
      const prismReady =
        typeof window.Prism !== 'undefined' &&
        window.Prism &&
        lang !== 'plaintext' &&
        window.Prism.languages &&
        window.Prism.languages[lang];
      if (!prismReady) {
        el.textContent = rawCode;
        return;
      }
      try {
        el.innerHTML = window.Prism.highlight(rawCode, window.Prism.languages[lang], lang);
      } catch (e) {
        // Highlighting failure → keep plain-text display
        el.textContent = rawCode;
      }
    },
    [lang, rawCode]
  );

  /** Run the code: executeCode → show output (errors show a notice line; crashing is forbidden).
   * With sessionKey, earlier successful runs in the same chapter replay first
   * (server-side "chapter workbook" semantics). */
  async function handleRun() {
    setRunState('running');
    setRunOutput(null);
    try {
      const result = await executeCode(rawCode, rawLang, sessionKey);
      setRunOutput(result);
      setRunState('done');
    } catch (runError) {
      setRunOutput({
        ok: false,
        exit_code: null,
        stdout: '',
        stderr: String(runError && runError.message ? runError.message : runError),
        timed_out: false,
      });
      setRunState('error');
    }
  }

  return (
    <div className="mb-4">
      <div className="notes-code-header">
        <span className="notes-code-lang-tag">{lang}</span>
        {unverified ? (
          <span className="notes-code-unverified" title={t('code.unverified.hint')}>
            {t('code.unverified')}
          </span>
        ) : null}
        {registered ? (
          <button
            type="button"
            className={'notes-run-button' + (runtimeMissing ? ' notes-run-button-disabled' : '')}
            disabled={runState === 'running' || runtimeMissing}
            title={runtimeMissing ? t('playground.runtimeMissing') : ''}
            onClick={function () {
              handleRun().catch(function () {
                /* handleRun already catches internally; this is the last line of defense */
                setRunState('error');
              });
            }}
          >
            {runState === 'running' ? t('run.running') : t('run.button')}
          </button>
        ) : null}
        {runOutput ? (
          <button
            type="button"
            className="notes-run-clear"
            title={t('run.clearOutput')}
            onClick={function () {
              setRunOutput(null);
              setRunState('');
            }}
          >
            {t('run.clearOutput')}
          </button>
        ) : null}
      </div>
      <pre className="notes-code-pre">
        <code ref={codeRef} className={'language-' + lang} />
      </pre>
      {/* Run output (stdout / stderr shown in separate sections, like a local terminal) */}
      {runOutput ? (
        <div className={'notes-run-output' + (runOutput.ok ? '' : ' notes-run-output-error')}>
          {runOutput.timed_out ? (
            <div className="notes-run-stderr">{runOutput.stderr}</div>
          ) : (
            <div>
              {runOutput.stdout ? (
                <pre className="notes-run-stdout">{runOutput.stdout}</pre>
              ) : null}
              {runOutput.stderr ? (
                <pre className="notes-run-stderr">{runOutput.stderr}</pre>
              ) : null}
              {!runOutput.stdout && !runOutput.stderr && !runOutput.preview_html && !runImages.length ? (
                <div className="notes-run-stdout">{t('run.noOutput')}</div>
              ) : null}
              {runOutput.exit_code != null && runOutput.exit_code !== 0 ? (
                <div className="notes-run-exit">{t('run.exitCode', { n: runOutput.exit_code })}</div>
              ) : null}
              {runOutput.preview_html ? (
                <iframe
                  className="notes-run-preview"
                  sandbox="allow-scripts"
                  title={t('run.preview')}
                  srcDoc={runOutput.preview_html}
                />
              ) : null}
              {/* Inline plot images (python/R graphics captured server-side as
               * base64 PNGs; clickable → lightbox, same as note figures) */}
              {runImages.map(function (img, i) {
                const src = 'data:' + (img.mime || 'image/png') + ';base64,' + img.data;
                return (
                  <img
                    key={i}
                    src={src}
                    className="notes-run-image"
                    alt={t('run.plotAlt', { n: i + 1 })}
                    loading="lazy"
                    onClick={function () {
                      setPlotZoom({ src: src, caption: t('run.plotAlt', { n: i + 1 }) });
                    }}
                  />
                );
              })}
            </div>
          )}
        </div>
      ) : null}
      {/* Zoomed plot lightbox */}
      {plotZoom ? (
        <ImageLightbox
          url={plotZoom.src}
          description={plotZoom.caption}
          onClose={function () { setPlotZoom(null); }}
        />
      ) : null}
    </div>
  );
}

/** Code container: multiple CodeBlocks; not rendered for an empty array */
function CodeList({ codeBlocks, sessionKey }) {
  if (!Array.isArray(codeBlocks) || codeBlocks.length === 0) return null;
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">{t('block.code')}</h4>
      {codeBlocks.map(function (cb, i) {
        // Defensive: one corrupt entry does not take down the whole page
        if (!cb || typeof cb !== 'object') return null;
        return (
          <CodeBlock
            key={i}
            language={cb.language}
            code={cb.code}
            sessionKey={sessionKey}
            unverified={cb.unverified === true}
          />
        );
      })}
    </div>
  );
}

/**
 * ImageBlock —— the image block.
 * src is fetched via /api/images/<filename>: strip the "output/images/"
 * prefix from path. On image load failure (onError) show a placeholder
 * notice; a broken-image icon must never appear.
 */
function ImageBlock({ image }) {
  const [failed, setFailed] = useState(false);
  // Lightbox state: null = closed; when open, the image renders in a fullscreen
  // overlay (click / Esc / × to close) so students can actually read figures
  const [zoomed, setZoomed] = useState(false);
  // path empty / invalid → render the placeholder notice
  const url = image && typeof image.path === 'string' ? toImageUrl(image.path) : '';
  if (!url) return null;
  const description =
    image && typeof image.description === 'string' && image.description.trim() !== ''
      ? image.description
      : '';

  if (failed) {
    return (
      <figure className="notes-image-figure">
        <div className="notes-image-error">{t('image.error', { path: image.path })}</div>
        {description ? <figcaption>{description}</figcaption> : null}
      </figure>
    );
  }
  return (
    <figure className="notes-image-figure">
      <img
        src={url}
        alt={description || t('image.alt')}
        loading="lazy"
        className="notes-image"
        title={t('image.zoomHint')}
        onClick={function () {
          setZoomed(true);
        }}
        onError={function () {
          // 404 / 403 / network failure → placeholder notice; no broken image
          setFailed(true);
        }}
      />
      {description ? <figcaption>{description}</figcaption> : null}
      {/* Lightbox overlay: click outside the image / × button / Esc closes */}
      {zoomed ? (
        <ImageLightbox url={url} description={description} onClose={function () { setZoomed(false); }} />
      ) : null}
    </figure>
  );
}

/**
 * ImageLightbox —— the fullscreen zoomed-image overlay.
 * - click the dark backdrop (or the × button) closes
 * - Esc closes (keydown listener while mounted)
 * - the image is a plain <img> with max sizing; browsers let the user zoom
 *   further with Ctrl+wheel / pinch on mobile
 */
function ImageLightbox({ url, description, onClose }) {
  useEffect(
    function () {
      function onKey(e) {
        if (e.key === 'Escape') onClose();
      }
      window.addEventListener('keydown', onKey);
      return function () {
        window.removeEventListener('keydown', onKey);
      };
    },
    [onClose]
  );
  return (
    <div
      className="notes-lightbox-overlay"
      role="dialog"
      aria-modal="true"
      onClick={function (e) {
        // Close only on backdrop clicks; clicks on the image itself keep it open
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="notes-lightbox-body">
        <button
          type="button"
          className="notes-lightbox-close"
          aria-label={t('modal.close')}
          onClick={onClose}
        >
          ×
        </button>
        <img
          className="notes-lightbox-image"
          src={url}
          alt={description || t('image.alt')}
          onClick={function (e) {
            // Clicking the image does not bubble-close (lets users select/copy)
            e.stopPropagation();
          }}
        />
        {description ? <div className="notes-lightbox-caption">{description}</div> : null}
      </div>
    </div>
  );
}

/** Image container: multiple ImageBlocks; not rendered for an empty array */
function ImageList({ images }) {
  if (!Array.isArray(images) || images.length === 0) return null;
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">{t('block.images')}</h4>
      {images.map(function (img, i) {
        if (!img || typeof img !== 'object') return null;
        return <ImageBlock key={i} image={img} />;
      })}
    </div>
  );
}

/**
 * ConfirmDialog —— a themed in-app confirmation (replaces the native
 * window.confirm for destructive actions; round-4 audit: the native dialog
 * froze the page, ignored dark mode, and broke the app's visual language).
 * Same overlay conventions as ImageLightbox: Esc/backdrop/× cancel; the
 * destructive action is opt-in via the explicit button only.
 *
 * @param {string}   props.title     dialog heading
 * @param {string}   props.message   body text (plain text, \n → line breaks)
 * @param {string}   [props.yesLabel] confirm button label
 * @param {string}   [props.noLabel]  cancel button label
 * @param {boolean}  [props.danger]   red confirm button (destructive action)
 * @param {function} props.onConfirm proceed
 * @param {function} props.onCancel  dismiss without acting
 */
function ConfirmDialog({ title, message, yesLabel, noLabel, danger, onConfirm, onCancel }) {
  const onConfirmStable = useCallback(onConfirm, [onConfirm]);
  const onCancelStable = useCallback(onCancel, [onCancel]);
  useEffect(
    function () {
      function onKey(e) {
        if (e.key === 'Escape') onCancelStable();
      }
      window.addEventListener('keydown', onKey);
      return function () {
        window.removeEventListener('keydown', onKey);
      };
    },
    [onCancelStable]
  );
  const lines = String(message || '').split('\n');
  return (
    <div
      className="notes-lightbox-overlay"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={function (e) {
        if (e.target === e.currentTarget) onCancelStable();
      }}
    >
      <div className="notes-confirm-dialog">
        <button
          type="button"
          className="notes-lightbox-close"
          aria-label={t('modal.close')}
          onClick={onCancelStable}
        >
          ×
        </button>
        <h3 className="notes-confirm-title">{title}</h3>
        {lines.map(function (line, i) {
          return line ? <p key={i} className="notes-confirm-message">{line}</p> : null;
        })}
        <div className="notes-confirm-actions">
          <button type="button" className="notes-confirm-cancel" onClick={onCancelStable}>
            {noLabel || t('edit.cancel')}
          </button>
          <button
            type="button"
            className={'notes-confirm-yes' + (danger ? ' notes-confirm-danger' : '')}
            onClick={onConfirmStable}
          >
            {yesLabel || t('edit.save')}
          </button>
        </div>
      </div>
    </div>
  );
}

/**
 * ExampleBlock —— the examples block; not rendered for an empty array.
 */
function ExampleBlock({ examples }) {
  if (!Array.isArray(examples) || examples.length === 0) return null;
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">{t('block.examples')}</h4>
      {examples.map(function (ex, i) {
        return (
          <div key={i} className="notes-example-item">
            {typeof ex === 'string' ? ex : String(ex)}
          </div>
        );
      })}
    </div>
  );
}

/* ============================================================
 * 4a. SectionEditor —— in-place editing of one section (PATCH /api/notes)
 * ============================================================ */

/**
 * A minimal one-field row: label + textarea (or input).
 * Pure presentation; value changes flow up through onChange.
 */
function EditorField({ label, value, onChange, rows, placeholder, mono }) {
  return (
    <div className="notes-edit-field">
      <label className="notes-edit-label">{label}</label>
      {rows === 1 ? (
        <input
          type="text"
          className="notes-edit-input"
          value={value}
          placeholder={placeholder || ''}
          onChange={function (e) { onChange(e.target.value); }}
        />
      ) : (
        <textarea
          className={'notes-edit-textarea' + (mono ? ' notes-edit-mono' : '')}
          rows={rows || 3}
          value={value}
          placeholder={placeholder || ''}
          onChange={function (e) { onChange(e.target.value); }}
        />
      )}
    </div>
  );
}

/**
 * SectionEditor —— the edit form for one section's content fields.
 *
 * Editable (whitelisted server-side too):
 *   raw_heading / summary / bullets / examples / formulas (one per line)
 *   code_blocks (language + code, add/remove blocks)
 * Images are omitted entirely: only their description text is editable and
 * keeping the form minimal wins over a rarely-used field; structural fields
 * (section_index, page_range, source_chunks…) are server-owned and never sent.
 *
 * Saving: props.onSave(changes) → App sends PATCH /api/notes and merges the
 * saved section into its data state (no page reload needed).
 */
function SectionEditor({ section, onSave, onCancel, saving }) {
  // Working copy of the fields (strings for textareas; arrays kept as text
  // and split on save — simplest editing model for line-oriented lists)
  const [heading, setHeading] = useState(section.raw_heading || '');
  const [summary, setSummary] = useState(section.summary || '');
  const [bullets, setBullets] = useState((section.bullets || []).join('\n'));
  const [examples, setExamples] = useState((section.examples || []).join('\n'));
  const [formulas, setFormulas] = useState((section.formulas || []).join('\n'));
  const [codeBlocks, setCodeBlocks] = useState(function () {
    // Deep-copy the code blocks so canceling never mutates the section object
    return (Array.isArray(section.code_blocks) ? section.code_blocks : []).map(function (cb) {
      return {
        language: cb && typeof cb.language === 'string' ? cb.language : '',
        code: cb && typeof cb.code === 'string' ? cb.code : '',
      };
    });
  });
  // Image descriptions (path stays server-owned; only the text is editable)
  const [imageDescs, setImageDescs] = useState(function () {
    return (Array.isArray(section.images) ? section.images : []).map(function (img) {
      return img && typeof img.description === 'string' ? img.description : '';
    });
  });
  const [error, setError] = useState('');

  /** Split textarea text into a clean list (blank lines dropped, trimmed). */
  function splitLines(text) {
    return text
      .split('\n')
      .map(function (line) { return line.trim(); })
      .filter(function (line) { return line !== ''; });
  }

  /** Update one code block field (i = block index). */
  function updateCode(i, field, value) {
    setCodeBlocks(function (prev) {
      const next = prev.slice();
      next[i] = Object.assign({}, next[i]);
      next[i][field] = value;
      return next;
    });
  }

  function handleSave() {
    // ── Client-side validation (mirrors the server's SectionSchema rules) ──
    if (!heading.trim()) {
      setError(t('edit.emptyNotAllowed'));
      return;
    }
    const changes = {
      raw_heading: heading.trim(),
      summary: summary,
      bullets: splitLines(bullets),
      examples: splitLines(examples),
      formulas: splitLines(formulas),
      code_blocks: codeBlocks,
    };
    // Images: send the whole array (paths verbatim from the section, only the
    // descriptions updated) — the server whitelist allows description-only edits
    if (imageDescs.length > 0) {
      const originals = Array.isArray(section.images) ? section.images : [];
      changes.images = imageDescs.map(function (desc, i) {
        const src = originals[i] && typeof originals[i] === 'object' ? originals[i] : {};
        return { path: src.path || '', description: desc };
      });
    }
    if (changes.bullets.length > 8 || changes.examples.length > 3 || changes.formulas.length > 5) {
      // Same size limits as the schema (clear message beats a raw 400)
      setError(
        t('edit.fail', {
          msg: 'bullets ≤ 8, examples ≤ 3, formulas ≤ 5',
        })
      );
      return;
    }
    setError('');
    onSave(changes).catch(function (saveError) {
      setError(t('edit.fail', { msg: saveError.message || String(saveError) }));
    });
  }

  return (
    <div className="notes-edit-form">
      <EditorField
        label={t('edit.heading')}
        value={heading}
        onChange={setHeading}
        rows={1}
      />
      <EditorField label={t('block.summary')} value={summary} onChange={setSummary} rows={3} />
      <EditorField
        label={t('block.bullets')}
        value={bullets}
        onChange={setBullets}
        rows={3}
        placeholder={t('edit.placeholder.list')}
      />
      <EditorField
        label={t('block.examples')}
        value={examples}
        onChange={setExamples}
        rows={2}
        placeholder={t('edit.placeholder.list')}
      />
      <EditorField
        label={t('block.formulas')}
        value={formulas}
        onChange={setFormulas}
        rows={2}
        mono={true}
        placeholder={t('edit.placeholder.list')}
      />

      {/* Code blocks: language input + code textarea + remove button */}
      <div className="notes-edit-field">
        <label className="notes-edit-label">{t('block.code')}</label>
        {codeBlocks.map(function (cb, i) {
          return (
            <div key={i} className="notes-edit-code-entry">
              <div className="notes-edit-code-meta">
                <input
                  type="text"
                  className="notes-edit-input notes-edit-code-lang"
                  value={cb.language}
                  placeholder="language"
                  onChange={function (e) { updateCode(i, 'language', e.target.value); }}
                />
                <button
                  type="button"
                  className="notes-edit-remove"
                  title={t('edit.remove')}
                  onClick={function () {
                    setCodeBlocks(function (prev) {
                      return prev.filter(function (_, j) { return j !== i; });
                    });
                  }}
                >
                  ✕
                </button>
              </div>
              <textarea
                className="notes-edit-textarea notes-edit-mono"
                rows={4}
                value={cb.code}
                placeholder={t('edit.placeholder.code')}
                onChange={function (e) { updateCode(i, 'code', e.target.value); }}
              />
            </div>
          );
        })}
        <button
          type="button"
          className="notes-edit-add"
          onClick={function () {
            setCodeBlocks(function (prev) {
              return prev.concat([{ language: '', code: '' }]);
            });
          }}
        >
          {t('edit.addCode')}
        </button>
      </div>

      {/* Image descriptions: one input per image, the path shown read-only */}
      {imageDescs.length > 0 ? (
        <div className="notes-edit-field">
          <label className="notes-edit-label">{t('block.images')}</label>
          {imageDescs.map(function (desc, i) {
            const imgPath =
              section.images && section.images[i] && typeof section.images[i].path === 'string'
                ? section.images[i].path
                : '';
            return (
              <div key={i} className="notes-edit-image-entry">
                <span className="notes-edit-image-path" title={imgPath}>
                  {imgPath}
                </span>
                <input
                  type="text"
                  className="notes-edit-input"
                  value={desc}
                  placeholder={t('edit.imageDescPlaceholder')}
                  onChange={function (e) {
                    setImageDescs(function (prev) {
                      const next = prev.slice();
                      next[i] = e.target.value;
                      return next;
                    });
                  }}
                />
              </div>
            );
          })}
        </div>
      ) : null}

      {error ? <div className="notes-edit-error">{error}</div> : null}

      <div className="notes-edit-actions">
        <button type="button" className="notes-edit-save" disabled={saving} onClick={handleSave}>
          {saving ? t('edit.saving') : t('edit.save')}
        </button>
        <button type="button" className="notes-edit-cancel" disabled={saving} onClick={onCancel}>
          {t('edit.cancel')}
        </button>
      </div>
    </div>
  );
}

/* ============================================================
 * 4. SectionCard —— the expand/collapse (accordion) card
 * ============================================================ */

/**
 * A single section card.
 * @param {object}   props.section     section data (a data.json sections[] element)
 * @param {boolean}  props.expanded    whether expanded (controlled: owned by App, supports search-driven batch expansion)
 * @param {function} props.onToggle    toggle expand/collapse callback
 * @param {function} props.onEditSave  save-edits callback (idx, changes) → Promise; SectionEditor
 *                                     renders instead of the content while editing
 * @param {string}   props.sessionKey  chapter code-session key (server-side replay; see CHAPTER_SESSION)
 */
function SectionCard({ section, expanded, onToggle, onEditSave, sessionKey }) {
  const idx = section.section_index;
  const heading =
    typeof section.raw_heading === 'string' && section.raw_heading.trim() !== ''
      ? section.raw_heading
      : t('section.unnamed');
  const pageRange =
    Array.isArray(section.page_range) && section.page_range.length === 2
      ? section.page_range
      : null;
  // Multi-file subject: show a source-file badge (old data with empty source_file → hidden)
  const sourceFile =
    typeof section.source_file === 'string' && section.source_file.trim() !== ''
      ? section.source_file
      : null;

  // ── Edit mode state: '' viewing | 'editing' | 'saving' ──
  const [editState, setEditState] = useState('');

  // When collapsed, the card body is not rendered at all (with a display +
  // max-height animation approach, 19 cards × all their content (KaTeX +
  // Prism highlighting) would still participate in React rendering and
  // layout even when hidden — the main cause of toggle jank).
  // The expand animation is still handled by the CSS max-height transition;
  // content mounts only when expanded.
  return (
    <section
      id={'section-' + idx}
      className={'notes-card' + (expanded ? ' notes-card-expanded' : '')}
    >
      {/* Card header: click to toggle expand/collapse (a large tap area, mobile friendly).
       * Trimmed (user request): #index and the p.x–y page range were redundant —
       * headings carry their own numbering (1.0, 1.1…) and the page nav bar
       * already shows the page position. The source badge shows the file NAME
       * only (the full path stays in the title tooltip). */}
      <button
        type="button"
        className="notes-card-header"
        onClick={onToggle}
        aria-expanded={expanded}
        aria-controls={'section-body-' + idx}
      >
        <span className="notes-card-heading">{heading}</span>
        {sourceFile ? (
          <span className="notes-card-source" title={sourceFile}>
            {sourceFile.split('/').pop()}
          </span>
        ) : null}
        <span className={'notes-chevron' + (expanded ? ' notes-chevron-open' : '')}>▾</span>
      </button>

      {/* Card body: content mounts only when expanded (the collapse → expand transition is carried by the CSS animation) */}
      {expanded ? (
        editState !== '' ? (
          <div id={'section-body-' + idx} className="notes-card-body notes-card-body-open">
            <SectionEditor
              section={section}
              saving={editState === 'saving'}
              onCancel={function () {
                if (editState !== 'saving') setEditState('');
              }}
              onSave={function (changes) {
                setEditState('saving');
                return onEditSave(idx, changes).then(
                  function () { setEditState(''); },
                  function (saveError) {
                    setEditState('editing');
                    throw saveError;
                  }
                );
              }}
            />
          </div>
        ) : (
          <div id={'section-body-' + idx} className="notes-card-body notes-card-body-open">
            {/* Edit entry: a small pencil button on the card's first row */}
            <div className="notes-edit-entry-row">
              <button
                type="button"
                className="notes-edit-toggle"
                onClick={function () {
                  setEditState('editing');
                }}
              >
                {t('edit.button')}
              </button>
            </div>
            <SummaryBlock summary={section.summary} />
            <BulletList bullets={section.bullets} />
            <FormulaList formulas={section.formulas} />
            <CodeList codeBlocks={section.code_blocks} sessionKey={sessionKey} />
            <ImageList images={section.images} />
            <ExampleBlock examples={section.examples} />
          </div>
        )
      ) : null}
    </section>
  );
}

/* memo: every toggle creates a new expandedSet, so on an App re-render all 19 cards
 * re-execute; cards whose props are unchanged (stable section references, expanded
 * boolean, onToggle being an inline function passed by ContentArea) skip re-rendering
 * via memo, cutting the per-toggle render workload from "all cards" to "the one toggled". */
SectionCard = memo(SectionCard);

/* ============================================================
 * 5. Sidebar + SectionNavItem —— sticky navigation
 * ============================================================ */

/**
 * A single sidebar nav item.
 * Clicking smooth-scrolls to the corresponding section (id=section-{section_index}).
 * @param {object}   props.section  section data
 * @param {function} props.onNavigate navigate callback (scroll + expand)
 */
function SectionNavItem({ section, onNavigate }) {
  const idx = section.section_index;
  const heading =
    typeof section.raw_heading === 'string' && section.raw_heading.trim() !== ''
      ? section.raw_heading
      : t('section.unnamed');
  return (
    <a
      href={'#section-' + idx}
      className="notes-nav-item"
      onClick={function (e) {
        // Prevent the default anchor jump; use a controlled smooth scroll instead
        e.preventDefault();
        onNavigate(idx);
      }}
    >
      {/* Index span removed (user request): headings already carry their own
       * numbering (1.0, 1.1…); a second number column was visual noise. */}
      <span className="notes-nav-label">{heading}</span>
    </a>
  );
}

/**
 * Sidebar: the sticky-positioned section nav list.
 * Grouped by chapter (top-level chapters, derived deterministically from
 * data.json by merger.py); sections of the same Task sit under the same
 * group, so the TOC structure = the document's real structure.
 * Shows the raw_heading of every section (nav items are lightweight anchor
 * links, excluded from lazy-render trimming).
 * @param {Array}    props.sections   full sections data
 * @param {Array}    props.chapters   top-level chapters [{name, section_indices}] (optional)
 * @param {function} props.onNavigate navigate callback (App handles scroll + expand + lazy-render fallback)
 */
function Sidebar({ sections, onNavigate, chapters }) {
  // chapters missing (old data.json) → single flat group, same behavior as the old version
  const groups =
    Array.isArray(chapters) && chapters.length > 0
      ? chapters
      : [{ name: t('section.toc'), section_indices: sections.map(function (s) { return s.section_index; }) }];
  return (
    <aside className="notes-sidebar">
      <nav className="notes-sidebar-nav">
        <div className="notes-sidebar-title">{t('section.toc')}</div>
        {groups.map(function (g) {
          return (
            <div key={g.name} className="notes-sidebar-group">
              <div className="notes-sidebar-group-title">{localizeChapterName(g.name)}</div>
              {g.section_indices.map(function (si) {
                const s = sections[si];
                if (!s) return null;
                return <SectionNavItem key={s.section_index} section={s} onNavigate={onNavigate} />;
              })}
            </div>
          );
        })}
      </nav>
    </aside>
  );
}

/** UI-layer localization of merger-generated chapter names. The chapter names
 * come from data.json (derived from the source document's numbering, e.g.
 * "Task 1"), which is data — but labels merger.py coins itself (currently
 * "文档概览" / "Document Overview") follow the UI language. Others pass
 * through unchanged (translating content would misrepresent the source
 * document). The mapping table lives in the i18n dictionaries under
 * chapterNames (one entry per coined label), not hardcoded branches, so a
 * new coined label in merger.py only needs a dictionary row here. */
function localizeChapterName(name) {
  if (typeof name !== 'string') return '';
  const table = LANGUAGES[UI_LANG] && LANGUAGES[UI_LANG].chapterNames;
  if (table && Object.prototype.hasOwnProperty.call(table, name)) {
    return table[name];
  }
  return name;
}

/* ============================================================
 * 6. SearchBar —— inverted-index search
 * ============================================================ */

/**
 * The search bar.
 * - searchReady=false (/api/search failed or status.search_ready=false)
 *   → disabled + placeholder "search unavailable"
 * - Search logic: tokenizeQuery tokenization (matching the backend) → inverted-index
 *   lookup → multiple hits: expand all + scroll to the first; single hit: expand +
 *   scroll; no hits: show "no matching content"
 * - DOM traversal / scanning data.json is forbidden
 *
 * @param {boolean|null} searchReady   search availability: null=probing,
 *   false=unavailable (disabled + "search unavailable"), true=available
 * @param {object}   searchIndex      inverted index {"token": [section_index, ...]}
 * @param {function} props.onSearch   search result callback (App handles expand + scroll)
 * @param {string}   props.searchMessage search result notice text
 * @param {function} props.onQueryChange input change callback (App clears stale notices)
 */
function SearchBar({ searchReady, searchIndex, onSearch, searchMessage, onQueryChange, resultsOpen }) {
  const [query, setQuery] = useState('');
  // Live search: typing triggers the search after a 250ms debounce (Enter or
  // the button still search immediately). Typing "batt" shows battery hits
  // without a click — the affordance the input implies.
  const debounceRef = useRef(null);
  useEffect(function () {
    return function () {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, []);

  // searchReady=null (index loading) → show "Loading search index…" rather than
  // the misleading "search unavailable"; false → truly unavailable, disabled
  const checking = searchReady === null;
  const disabled = !searchReady;
  const placeholder = checking
    ? t('search.placeholder.loading')
    : searchReady
      ? t('search.placeholder.ready')
      : t('search.placeholder.disabled');

  function runSearch() {
    if (!searchReady || typeof onSearch !== 'function') return;
    // Tokenization matches the backend (shared tokenizeQuery function)
    onSearch(query, searchIndex);
  }

  function handleSubmit(e) {
    e.preventDefault();
    if (debounceRef.current) clearTimeout(debounceRef.current);
    runSearch();
  }

  return (
    <div className="notes-searchbar">
      <form onSubmit={handleSubmit} className="notes-search-form">
        <input
          type="search"
          className="notes-search-input"
          value={query}
          disabled={disabled}
          placeholder={placeholder}
          onChange={function (e) {
            setQuery(e.target.value);
            // Input changed → clear the stale notice from the previous search
            if (typeof onQueryChange === 'function') onQueryChange();
            // Live search: debounce 250ms so fast typing doesn't spam the index.
            // Clearing the box counts too: an empty query reaches onSearch,
            // whose empty-token branch closes the results view and returns to
            // the notes (otherwise the UI would stay stuck on stale results
            // with an empty input).
            if (debounceRef.current) clearTimeout(debounceRef.current);
            const q = e.target.value;
            if (q.trim() || resultsOpen) {
              debounceRef.current = setTimeout(function () {
                debounceRef.current = null;
                if (typeof onSearch === 'function') onSearch(q, searchIndex);
              }, 250);
            }
          }}
          aria-label={t('search.label')}
        />
        <button
          type="submit"
          className="notes-search-button"
          disabled={disabled}
        >
          {t('search.button')}
        </button>
      </form>
      {/* Search result notice (no hits / unavailable, etc.) */}
      {searchMessage ? (
        <div className="notes-search-message" role="status">
          {searchMessage}
        </div>
      ) : null}
    </div>
  );
}

/**
 * SearchResultsView —— the full-page search results list (replaces the notes
 * layout while a search's hits are shown).
 *
 * Each hit renders as a clickable card: heading + chapter badge + summary
 * preview + the keyword-hit count (the ranking weight). Clicking a card
 * navigates to that section's page (chapter + page) and closes the view.
 *
 * @param {Array}    props.results   [{section, chapter, hits, query}] sorted by hits desc
 * @param {string}   props.query     the raw query text (shown in the header)
 * @param {function} props.onOpen    open one hit (section_index)
 * @param {function} props.onBack    back to the notes view (no navigation)
 */
/**
 * Highlight the query tokens inside a text string → array of React nodes
 * (plain text and <mark> segments). Tokens come from the same shared
 * tokenizeQuery the backend uses, so highlighting matches what actually hit.
 * Text is React-escaped by construction (string children, no innerHTML).
 * @param {string} text  the text to highlight in
 * @param {string} query the raw query string
 * @returns {Array} array of React children (strings / <mark> elements)
 */
function highlightQueryTokens(text, query) {
  const tokens = tokenizeQuery(query || '');
  if (typeof text !== 'string' || text === '' || tokens.length === 0) {
    return [typeof text === 'string' ? text : ''];
  }
  // Longest tokens first so overlapping matches prefer the long word
  const sorted = tokens.slice().sort(function (a, b) { return b.length - a.length; });
  // Build one combined pattern of escaped tokens (case-insensitive global)
  let pattern = '';
  for (const tok of sorted) {
    if (pattern) pattern += '|';
    pattern += tok.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }
  let re;
  try {
    re = new RegExp('(' + pattern + ')', 'gi');
  } catch (e) {
    return [text];
  }
  const parts = text.split(re);
  const out = [];
  for (let i = 0; i < parts.length; i++) {
    if (parts[i] === '') continue;
    if (i % 2 === 1) {
      out.push(<mark key={'h' + i}>{parts[i]}</mark>);
    } else {
      out.push(parts[i]);
    }
  }
  return out.length > 0 ? out : [text];
}

function SearchResultsView({ results, query, onOpen, onBack }) {
  // Display-only truncation of the echoed query (a 10k-char paste used to
  // flood the header and the whole results view; the tokens/highlights are
  // unaffected — this is purely what the header renders)
  const displayQuery =
    typeof query === 'string' && query.length > 80 ? query.slice(0, 80) + '…' : query;
  return (
    <main className="notes-content notes-search-results">
      <div className="notes-search-results-header">
        <h2 className="notes-search-results-title">{t('search.results.title')}</h2>
        <span className="notes-search-results-query">
          {t('search.results.query', { query: displayQuery })}
        </span>
        <span className="notes-search-results-count">
          {t('search.results.count', { n: results.length })}
        </span>
        <button type="button" className="notes-search-results-back" onClick={onBack}>
          {t('search.results.back')}
        </button>
      </div>
      {results.length === 0 ? (
        <div className="notes-empty-state">{t('search.results.empty')}</div>
      ) : (
        results.map(function (r) {
          const s = r.section;
          const heading =
            s && typeof s.raw_heading === 'string' && s.raw_heading.trim() !== ''
              ? s.raw_heading
              : t('section.unnamed');
          const summary = s && typeof s.summary === 'string' ? s.summary : '';
          return (
            <button
              key={r.section_index}
              type="button"
              className="notes-search-hit-card"
              onClick={function () {
                onOpen(r.section_index);
              }}
            >
              <div className="notes-search-hit-meta">
                <span className="notes-search-hit-chapter">{r.chapter}</span>
                <span className="notes-search-hit-hits">
                  {t('search.results.hits', { n: r.hits })}
                </span>
              </div>
              <div className="notes-search-hit-heading">
                {highlightQueryTokens(heading, query)}
              </div>
              {summary ? (
                <div className="notes-search-hit-summary">
                  {highlightQueryTokens(summary.slice(0, 140), query)}
                </div>
              ) : null}
            </button>
          );
        })
      )}
    </main>
  );
}

/* ============================================================
 * 6c. FlashcardsView —— flashcard drill mode built from section bullets
 * ============================================================ */
/**
 * A lightweight self-test mode: every section bullet becomes a flashcard
 * (front = the bullet text, back = the section heading it belongs to, i.e.
 * "which section does this point come from?"). Click/space flips the card,
 * ‹ › or arrow keys move between cards, "shuffle" randomizes the order.
 * No server round-trips — the cards are derived from the already-loaded
 * data.json in memory.
 *
 * @param {object}   props.sections  data.sections (the same array the notes view uses)
 * @param {Array}    props.chapters  data.chapters (for the chapter badge)
 * @param {function} props.onBack    return to the notes view
 */
function FlashcardsView({ sections, chapters, onBack }) {
  // Card derivation: one entry per bullet (stable order — section_index then
  // bullet position — so shuffle has a well-defined baseline)
  const cards = useMemo(
    function () {
      const out = [];
      for (let i = 0; i < (sections || []).length; i++) {
        const s = sections[i];
        const bullets = Array.isArray(s && s.bullets) ? s.bullets : [];
        const chapter = chapterOfSectionStatic(sections, chapters, i);
        for (let b = 0; b < bullets.length; b++) {
          const text = typeof bullets[b] === 'string' ? bullets[b].trim() : '';
          if (!text) continue;
          out.push({
            sectionIndex: i,
            heading: (s && s.raw_heading) || t('section.unnamed'),
            chapter: localizeChapterName(chapter),
            front: text,
          });
        }
      }
      return out;
    },
    [sections, chapters]
  );

  const [order, setOrder] = useState(null); // null → natural order; array → shuffled indices
  const [pos, setPos] = useState(0); // cursor into the effective sequence
  const [flipped, setFlipped] = useState(false);
  // Self-assessment state: marks[cardIndex] = 'known' | 'unknown' (undefined → unseen).
  // Drives the progress counter and the "只复习没记住" filter (simple spaced-
  // repetition flavor: unknown cards keep coming back until marked known).
  // Persisted per subject in localStorage so progress survives leaving and
  // re-entering the flashcards view (and page reloads); keyed by card text
  // (not index) so it stays correct when sections/bullets shift.
  const [marks, setMarks] = useState(function () {
    try {
      const raw = safeGetLocalStorage('notes.flashmarks.' + CURRENT_SUBJECT);
      const saved = raw ? JSON.parse(raw) : null;
      return saved && typeof saved === 'object' ? saved : {};
    } catch (e) {
      return {};
    }
  });
  const [unknownOnly, setUnknownOnly] = useState(false);

  // Persist marks whenever they change (writes are cheap and debounced by React
  // batching). Keys are card text, and cards can disappear when the notes are
  // regenerated or deleted — write back ONLY the marks of cards that still
  // exist so the store cannot grow without bound across regenerations
  // (round-4 audit finding; deleting the notes also stops re-feeding stale keys).
  useEffect(
    function () {
      const live = {};
      for (let i = 0; i < cards.length; i++) {
        const k = cards[i].front;
        if (marks[k] !== undefined) live[k] = marks[k];
      }
      safeSetLocalStorage('notes.flashmarks.' + CURRENT_SUBJECT, JSON.stringify(live));
    },
    [marks, cards]
  );

  // Effective card sequence: natural order or the shuffled permutation
  const sequence = useMemo(
    function () {
      if (!order) return cards.map(function (_, i) { return i; });
      return order;
    },
    [order, cards]
  );
  const total = sequence.length;
  const safePos = total === 0 ? 0 : Math.min(pos, total - 1);
  const card = total > 0 ? cards[sequence[safePos]] : null;

  const knownCount = useMemo(
    function () {
      let n = 0;
      for (let i = 0; i < cards.length; i++) {
        if (marks[cards[i].front] === 'known') n++;
      }
      return n;
    },
    [marks, cards]
  );

  /** Move to an adjacent card, resetting the flip state. Clamped, not
   * wrapped: going "previous" from the first card (a mid-review mis-click)
   * staying put beats being teleported to the end of the deck — the wrap
   * destroyed the sense of position (round-4 audit finding). */
  function go(delta) {
    if (total === 0) return;
    setPos(function (p) {
      const next = p + delta;
      if (next < 0) return 0;
      if (next > total - 1) return total - 1;
      return next;
    });
    setFlipped(false);
  }

  /** Mark the current card then advance. 'unknown' cards stay in the unknown
   * set; 'known' cards drop out of the "只复习没记住" filter once active. */
  function markAndGo(mark) {
    if (!card) return;
    setMarks(function (m) {
      const next = Object.assign({}, m);
      next[card.front] = mark;
      return next;
    });
    go(1);
  }

  /** Shuffle the card order (Fisher–Yates). A second press restores the natural order. */
  function toggleShuffle() {
    if (order) {
      setOrder(null);
    } else {
      const idx = cards.map(function (_, i) { return i; });
      for (let i = idx.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        const tmp = idx[i]; idx[i] = idx[j]; idx[j] = tmp;
      }
      setOrder(idx);
    }
    setPos(0);
    setFlipped(false);
  }

  /** Filter to cards not yet marked known (and back). Position resets to 0. */
  function toggleUnknownOnly() {
    const next = !unknownOnly;
    setUnknownOnly(next);
    if (next) {
      const filtered = sequence.filter(function (ci) { return marks[cards[ci].front] !== 'known'; });
      setOrder(filtered.length > 0 ? filtered : sequence);
    } else {
      setOrder(null);
    }
    setPos(0);
    setFlipped(false);
  }

  // Keyboard navigation: ← → move, space/enter flips, Esc exits (matches the lightbox keys).
  // Guard: when focus is on an interactive control (the search input, or the
  // nav/shuffle buttons) the browser's native behavior wins — Enter must
  // activate a focused button, and space/arrows must type/move the caret in
  // the search box. Only free-floating keys (no focused control) drive the cards.
  useEffect(
    function () {
      function onKey(e) {
        const tgt = e.target;
        if (tgt && tgt !== window && tgt !== document.body) {
          const tag = (tgt.tagName || '').toLowerCase();
          if (tag === 'input' || tag === 'textarea' || tag === 'select' || tag === 'button' || tgt.isContentEditable) {
            return; // let the focused control handle its own keys
          }
        }
        if (e.key === 'ArrowLeft') { e.preventDefault(); go(-1); }
        else if (e.key === 'ArrowRight') { e.preventDefault(); go(1); }
        else if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); setFlipped(function (f) { return !f; }); }
        else if (e.key === 'Escape') { onBack(); }
      }
      window.addEventListener('keydown', onKey);
      return function () { window.removeEventListener('keydown', onKey); };
    },
    [total, onBack]
  );

  if (total === 0) {
    return (
      <main className="notes-content notes-flashcards">
        <div className="notes-flashcards-header">
          <button type="button" className="notes-flashcards-back" onClick={onBack}>
            ← {t('topbar.backToNotes')}
          </button>
        </div>
        <div className="notes-empty-state">{t('flashcards.empty')}</div>
      </main>
    );
  }

  return (
    <main className="notes-content notes-flashcards">
      <div className="notes-flashcards-header">
        <button type="button" className="notes-flashcards-back" onClick={onBack}>
          ← {t('topbar.backToNotes')}
        </button>
        <span className="notes-flashcards-count">
          {t('flashcards.position', { n: safePos + 1, m: total, k: knownCount, t: cards.length })}
        </span>
        {/* Real progress bar (round-4 audit: a parenthesized number is not a
            bar). role=progressbar + aria-valuenow keep it accessible; width
            is a percentage of the full deck (cards.length, not the filtered
            total, so the bar doesn't jump when entering review-missed mode). */}
        <div
          className="notes-flashcards-progressbar"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={cards.length}
          aria-valuenow={knownCount}
          aria-label={t('flashcards.progress', { n: knownCount, m: cards.length })}
        >
          <div
            className="notes-flashcards-progressbar-fill"
            style={{ width: (cards.length ? (knownCount / cards.length) * 100 : 0) + '%' }}
          />
        </div>
        <button type="button" className="notes-flashcards-shuffle" onClick={toggleShuffle}>
          {order ? t('flashcards.unshuffle') : t('flashcards.shuffle')}
        </button>
        <button type="button" className="notes-flashcards-shuffle" onClick={toggleUnknownOnly}>
          {unknownOnly ? t('flashcards.showAll') : t('flashcards.unknownOnly')}
        </button>
      </div>

      {card ? (
        <button
          type="button"
          className={'notes-flashcard' + (flipped ? ' notes-flashcard-flipped' : '')}
          onClick={function () { setFlipped(function (f) { return !f; }); }}
          aria-label={t('flashcards.flipHint')}
        >
          <div className="notes-flashcard-chapter">{card.chapter}</div>
          <div className="notes-flashcard-text">{card.front}</div>
          {flipped ? (
            <div className="notes-flashcard-answer">
              <div className="notes-flashcard-label">{t('flashcards.answerLabel')}</div>
              {card.heading}
            </div>
          ) : (
            <div className="notes-flashcard-hint">{t('flashcards.flipHint')}</div>
          )}
        </button>
      ) : null}

      <div className="notes-flashcards-nav">
        <button
          type="button"
          className="notes-chapter-button"
          disabled={safePos === 0}
          onClick={function () { go(-1); }}
        >
          ‹ {t('flashcards.prev')}
        </button>
        <button
          type="button"
          className="notes-flashcard-mark notes-flashcard-mark-unknown"
          onClick={function () { markAndGo('unknown'); }}
        >
          {t('flashcards.markUnknown')}
        </button>
        <button
          type="button"
          className="notes-flashcard-mark notes-flashcard-mark-known"
          onClick={function () { markAndGo('known'); }}
        >
          {t('flashcards.markKnown')}
        </button>
        <button
          type="button"
          className="notes-chapter-button"
          disabled={safePos >= total - 1}
          onClick={function () { go(1); }}
        >
          {t('flashcards.next')} ›
        </button>
      </div>
    </main>
  );
}

/** Static helper: chapter name of section i (same logic as the App-level
 * chapterOfSection but usable inside FlashcardsView without prop drilling). */
function chapterOfSectionStatic(sections, chapters, sectionIndex) {
  const chs = Array.isArray(chapters) ? chapters : [];
  for (let ci = 0; ci < chs.length; ci++) {
    const g = chs[ci];
    if (g && Array.isArray(g.section_indices) && g.section_indices.indexOf(sectionIndex) !== -1) {
      return g.name || '';
    }
  }
  return '';
}

/* ============================================================
 * 6b. SubjectLibraryBar —— the subject bookshelf (multi-subject library)
 * ============================================================ */

/**
 * Subject selection bar: a horizontal bookshelf (GET /api/library returns all subjects).
 * - Clicking a subject → switchSubject (write localStorage + full-page navigate ?subject=)
 * - The current subject is highlighted (notes-subject-active)
 * - Load failure degrades silently: show only the current subject (browsing notes is unaffected)
 * - A subject with no data (directory created but not generated yet) → gray "pending" text after the name
 * @param {string} currentSubject the current subject name (the CURRENT_SUBJECT constant)
 */
function SubjectLibraryBar({ currentSubject }) {
  // null = loading; [] = no subjects; non-empty = the subject list
  const [subjects, setSubjects] = useState(null);

  useEffect(function () {
    fetchJson('/api/library')
      .then(function (lib) {
        if (lib && typeof lib === 'object' && Array.isArray(lib.subjects)) {
          setSubjects(lib.subjects);
        } else {
          setSubjects([]);
        }
      })
      .catch(function () {
        // /api/library failure → silent degradation (bookshelf shows only the current subject)
        setSubjects([]);
      });
  }, []);

  // Loading / failed with no data → show only the current-subject placeholder (keeps the UI stable, no flicker)
  const list =
    subjects && subjects.length > 0
      ? subjects
      : [{ name: currentSubject, title: '', data_ready: false, total_sections: 0 }];

  return (
    <div className="notes-subject-bar" role="navigation" aria-label={t('nav.subjects')}>
      <span className="notes-subject-bar-label">{t('nav.library')}</span>
      {list.map(function (s) {
        const active = s.name === currentSubject;
        const label =
          s.title && s.title.trim() !== '' ? s.title : s.name;
        return (
          <button
            key={s.name}
            type="button"
            className={'notes-subject-chip' + (active ? ' notes-subject-active' : '')}
            title={
              s.data_ready
                ? s.name + ' · ' + s.total_sections + t('nav.sections')
                : s.name + ' · ' + t('nav.pending')
            }
            onClick={function () {
              if (!active) switchSubject(s.name);
            }}
          >
            {label}
            {!s.data_ready ? <span className="notes-subject-pending">{t('nav.pending')}</span> : null}
          </button>
        );
      })}
    </div>
  );
}

/* ============================================================
 * 7. DarkModeToggle —— dark mode toggle
 * ============================================================ */

/**
 * The dark mode toggle button.
 * Initialization: localStorage.getItem('darkMode'); if null →
 * matchMedia('(prefers-color-scheme: dark)').
 * Toggle: write localStorage + flip the 'dark' class on the root div.
 * @param {boolean}  darkMode    current dark mode state
 * @param {function} onToggle    toggle callback
 */
function DarkModeToggle({ darkMode, onToggle }) {
  return (
    <button
      type="button"
      className="notes-dark-toggle"
      onClick={onToggle}
      aria-label={darkMode ? t('topbar.dark.title.on') : t('topbar.dark.title.off')}
      title={darkMode ? t('topbar.dark.title.on') : t('topbar.dark.title.off')}
    >
      {darkMode ? t('topbar.dark.on') : t('topbar.dark.off')}
    </button>
  );
}

/**
 * Language toggle button: a dropdown to pick the current language (all languages defined in LANGUAGES).
 * Switching → switchUiLang (updates the module-level UI_LANG + localStorage + URL,
 * then fires the 'notes-lang-change' event that the App subscribes to for an
 * in-place re-render — no page reload, reading position preserved). The language
 * list is read dynamically from LANGUAGES: newly added languages appear in the
 * dropdown automatically.
 */
function LanguageToggle() {
  const [open, setOpen] = useState(false);
  const langCodes = Object.keys(LANGUAGES);
  const wrapRef = useRef(null);
  // Re-render when the language changes (the button label follows UI_LANG)
  const [, setLangTick] = useState(0);
  useEffect(function () {
    function onLangChange() {
      setLangTick(function (p) { return p + 1; });
    }
    window.addEventListener('notes-lang-change', onLangChange);
    return function () {
      window.removeEventListener('notes-lang-change', onLangChange);
    };
  }, []);

  // Click outside the menu → collapse the dropdown (standard click-away pattern)
  useEffect(function () {
    if (!open) return undefined;
    function onDocClick(e) {
      if (wrapRef.current && !wrapRef.current.contains(e.target)) {
        setOpen(false);
      }
    }
    document.addEventListener('click', onDocClick);
    return function () {
      document.removeEventListener('click', onDocClick);
    };
  }, [open]);
  return (
    <div className="notes-lang-toggle" ref={wrapRef}>
      <button
        type="button"
        className="notes-lang-button"
        aria-label={t('topbar.lang.label')}
        title={t('topbar.lang.label')}
        aria-expanded={open}
        onClick={function () {
          setOpen(function (p) { return !p; });
        }}
      >
        🌐 {LANGUAGES[UI_LANG].label}
      </button>
      {open ? (
        <div className="notes-lang-menu">
          {langCodes.map(function (code) {
            return (
              <button
                key={code}
                type="button"
                className={
                  'notes-lang-option' + (code === UI_LANG ? ' notes-lang-option-active' : '')
                }
                onClick={function () {
                  setOpen(false);
                  if (code !== UI_LANG) switchUiLang(code);
                }}
              >
                {LANGUAGES[code].label}
              </button>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

/* ============================================================
 * 7b. CodePlayground —— multi-language code playground
 * ============================================================ */

/**
 * Multi-language code playground (students write free-form code + one-click run).
 *
 * - Language buttons switch languages (the button list is read dynamically from
 *   RUNTIME_INFO.languages; a new server-side language → the button appears
 *   automatically, zero frontend changes)
 * - Languages without an installed runtime: button disabled + title hint
 * - Editor: a textarea (input layer, transparent text) + a Prism-highlighted
 *   pre (visual layer) stacked together = IDE-style colored text (the classic
 *   overlay editor technique)
 * - Run: executeCode (server sandbox / browser-local, unified entry)
 * - Independent code state per language (switching languages keeps written code)
 * - HTML language: the output area renders a sandboxed iframe preview
 *
 * Where it opens: a full-page view — the App top bar's "💻 Playground" button
 * swaps the entire notes view for this component ("← back to notes" returns).
 */
function CodePlayground() {
  // Per-language code drafts (persisted to localStorage: page switches don't lose them)
  const [drafts, setDrafts] = useState(function () {
    try {
      const saved = safeGetLocalStorage('playgroundDrafts');
      if (saved) {
        const parsed = JSON.parse(saved);
        if (parsed && typeof parsed === 'object') return parsed;
      }
    } catch (e) {
      /* Corrupt localStorage → empty drafts */
    }
    return {
      python: 'name = input("your name: ") if False else "World"\nprint(f"Hello, {name}!")\n\nfor i in range(1, 6):\n    print(i, "squared =", i * i)',
      java: 'public class Main {\n    public static void main(String[] args) {\n        System.out.println("Hello from Java!");\n        for (int i = 1; i <= 5; i++) {\n            System.out.println(i + " squared = " + i * i);\n        }\n    }\n}',
      javascript: '// JavaScript runs in your browser\nconst nums = [1, 2, 3, 4, 5];\nconst squares = nums.map(n => n * n);\nconsole.log("squares:", squares);\n\n// 常用库（浏览器内置）\nconst now = new Date();\nconsole.log("today is", now.toDateString());',
      html: '<!DOCTYPE html>\n<html>\n<body style="font-family: sans-serif">\n  <h2>Hello HTML</h2>\n  <button onclick="document.getElementById(\'out\').textContent = \'clicked!\'">Click me</button>\n  <p id="out"></p>\n</body>\n</html>',
      r: '# R: run locally if Rscript installed\nx <- c(1, 2, 3, 4, 5)\nprint(x^2)\ncat("mean =", mean(x), "\\n")',
      php: '<?php\n// PHP: run locally if php installed\necho "Hello from PHP!\\n";\nfor ($i = 1; $i <= 5; $i++) {\n    echo $i, " squared = ", $i * $i, "\\n";\n}\n',
    };
  });
  const [activeLang, setActiveLang] = useState('python');
  const [runState, setRunState] = useState(''); // '' | 'running' | 'done' | 'error'
  const [runOutput, setRunOutput] = useState(null);
  // Plot images from the run output (server-side base64 PNGs)
  const runImages = Array.isArray(runOutput && runOutput.images)
    ? runOutput.images.filter(function (img) { return img && typeof img.data === 'string'; })
    : [];
  // Zoomed plot: {src, caption} | null
  const [plotZoom, setPlotZoom] = useState(null);
  const editorPreRef = useRef(null);
  const textareaRef = useRef(null);

  // Prism highlighting language name for the active language (alias normalization like html → markup)
  const prismLang =
    PRISM_LANG_ALIASES[activeLang] ||
    (SUPPORTED_PRISM_LANGS.has(activeLang) ? activeLang : 'plaintext');

  // Editor highlighting: code changes (including language switches) → re-render the Prism highlight layer
  const code = typeof drafts[activeLang] === 'string' ? drafts[activeLang] : '';

  useEffect(
    function () {
      const el = editorPreRef.current;
      if (!el) return;
      const prismReady =
        typeof window.Prism !== 'undefined' &&
        window.Prism &&
        prismLang !== 'plaintext' &&
        window.Prism.languages &&
        window.Prism.languages[prismLang];
      if (!prismReady) {
        el.textContent = code;
        return;
      }
      try {
        el.innerHTML = window.Prism.highlight(code, window.Prism.languages[prismLang], prismLang);
      } catch (e) {
        el.textContent = code;
      }
      // Keep the highlight layer scrolled in sync with the textarea (visual consistency of the overlay)
      if (textareaRef.current) {
        el.scrollTop = textareaRef.current.scrollTop;
        el.scrollLeft = textareaRef.current.scrollLeft;
      }
    },
    [code, prismLang]
  );

  // drafts → localStorage (switching languages / leaving the page keeps the code)
  useEffect(
    function () {
      safeSetLocalStorage('playgroundDrafts', JSON.stringify(drafts));
    },
    [drafts]
  );

  /** Update the current language's draft */
  function updateCode(value) {
    setDrafts(function (prev) {
      const next = Object.assign({}, prev);
      next[activeLang] = value;
      return next;
    });
  }

  /** Run the current code (unified executeCode entry) */
  async function handleRun() {
    setRunState('running');
    setRunOutput(null);
    try {
      const result = await executeCode(code, activeLang);
      setRunOutput(result);
      setRunState('done');
    } catch (runError) {
      setRunOutput({
        ok: false,
        exit_code: null,
        stdout: '',
        stderr: String(runError && runError.message ? runError.message : runError),
        timed_out: false,
      });
      setRunState('error');
    }
  }

  /** Ctrl/Cmd+Enter keyboard shortcut to run */
  function handleKeyDown(e) {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      handleRun().catch(function () {
        setRunState('error');
      });
    }
    // The Tab key inserts two spaces (instead of leaving the editor, the IDE convention)
    if (e.key === 'Tab') {
      e.preventDefault();
      const ta = e.target;
      const start = ta.selectionStart;
      const end = ta.selectionEnd;
      const newValue = code.slice(0, start) + '  ' + code.slice(end);
      updateCode(newValue);
      // Set the cursor asynchronously (after React renders the controlled component)
      setTimeout(function () {
        ta.selectionStart = ta.selectionEnd = start + 2;
      }, 0);
    }
  }

  // Language buttons: read from the server list once RUNTIME_INFO loads; fallback before that
  const langButtons =
    RUNTIME_INFO.languages.length > 0
      ? RUNTIME_INFO.languages.map(function (l) {
          return { key: l.name, available: l.available, mode: l.mode };
        })
      : [
          { key: 'python', available: true, mode: 'server' },
          { key: 'java', available: true, mode: 'server' },
          { key: 'javascript', available: true, mode: 'browser' },
          { key: 'html', available: true, mode: 'browser' },
        ];

  return (
    <div className="notes-playground" role="region" aria-label={t('playground.title')}>
      <div className="notes-playground-header">
        <h3 className="notes-playground-title">💻 {t('playground.title')}</h3>
        {/* Language switch buttons (dynamic: RUNTIME_INFO.languages) */}
        <div className="notes-playground-langs" role="tablist">
          {langButtons.map(function (l) {
            return (
              <button
                key={l.key}
                type="button"
                role="tab"
                aria-selected={l.key === activeLang}
                className={
                  'notes-playground-lang' +
                  (l.key === activeLang ? ' notes-playground-lang-active' : '') +
                  (l.available ? '' : ' notes-playground-lang-disabled')
                }
                disabled={!l.available}
                title={
                  l.available
                    ? l.mode === 'browser'
                      ? t('playground.mode.browser')
                      : t('playground.mode.server')
                    : t('playground.runtimeMissing')
                }
                onClick={function () {
                  setActiveLang(l.key);
                  setRunOutput(null);
                  setRunState('');
                }}
              >
                {l.key}
                {l.mode === 'browser' ? ' 🌐' : ''}
              </button>
            );
          })}
        </div>
      </div>

      {/* Overlay editor: Prism-highlighted pre (visual layer) + textarea (input layer, transparent text) */}
      <div className="notes-playground-editor">
        <pre className="notes-playground-highlight" aria-hidden="true" ref={editorPreRef}>
          <code />
        </pre>
        <textarea
          ref={textareaRef}
          className="notes-playground-input"
          value={code}
          spellCheck={false}
          autoComplete="off"
          autoCapitalize="off"
          wrap="off"
          onChange={function (e) {
            updateCode(e.target.value);
          }}
          onKeyDown={handleKeyDown}
          onScroll={function (e) {
            // Sync the visual layer's scroll
            if (editorPreRef.current) {
              editorPreRef.current.scrollTop = e.target.scrollTop;
              editorPreRef.current.scrollLeft = e.target.scrollLeft;
            }
          }}
          placeholder={t('playground.editorPlaceholder')}
        />
      </div>

      <div className="notes-playground-actions">
        <button
          type="button"
          className="notes-run-button notes-playground-run"
          disabled={runState === 'running' || !code.trim()}
          onClick={function () {
            handleRun().catch(function () {
              setRunState('error');
            });
          }}
        >
          {runState === 'running' ? t('run.running') : t('run.button')}
        </button>
        <span className="notes-playground-hint">Ctrl+Enter</span>
        {/* Clear the console output only (the code and the JS session state stay) */}
        <button
          type="button"
          className="notes-playground-secondary"
          onClick={function () {
            setRunOutput(null);
            setRunState('');
          }}
        >
          {t('playground.clearConsole')}
        </button>
        {/* JS session restart: variables/console cleared, code kept (chapter-workbook semantics) */}
        {activeLang === 'javascript' || activeLang === 'js' ? (
          <button
            type="button"
            className="notes-playground-secondary"
            title={t('run.restartHint')}
            onClick={function () {
              JS_REPL.destroy();
              setRunOutput(null);
              setRunState('');
            }}
          >
            ↻ {t('run.restart')}
          </button>
        ) : null}
        <button
          type="button"
          className="notes-playground-secondary"
          onClick={function () {
            updateCode('');
          }}
        >
          {t('playground.clear')}
        </button>
        {runOutput && runOutput.preview_html ? (
          <button
            type="button"
            className="notes-playground-secondary"
            onClick={function () {
              setRunOutput(null);
            }}
          >
            {t('playground.hidePreview')}
          </button>
        ) : null}
      </div>

      {/* Run output */}
      {runOutput ? (
        <div className={'notes-run-output' + (runOutput.ok ? '' : ' notes-run-output-error')}>
          {runOutput.timed_out ? (
            <div className="notes-run-stderr">{runOutput.stderr}</div>
          ) : (
            <div>
              {runOutput.stdout ? (
                <pre className="notes-run-stdout">{runOutput.stdout}</pre>
              ) : null}
              {runOutput.stderr ? (
                <pre className="notes-run-stderr">{runOutput.stderr}</pre>
              ) : null}
              {!runOutput.stdout && !runOutput.stderr && !runOutput.preview_html && !runImages.length ? (
                <div className="notes-run-stdout">{t('run.noOutput')}</div>
              ) : null}
              {runOutput.exit_code != null && runOutput.exit_code !== 0 ? (
                <div className="notes-run-exit">{t('run.exitCode', { n: runOutput.exit_code })}</div>
              ) : null}
              {runOutput.preview_html ? (
                <iframe
                  className="notes-run-preview"
                  sandbox="allow-scripts"
                  title={t('run.preview')}
                  srcDoc={runOutput.preview_html}
                />
              ) : null}
              {/* Inline plot images (python/R graphics captured server-side) */}
              {runImages.map(function (img, i) {
                const src = 'data:' + (img.mime || 'image/png') + ';base64,' + img.data;
                return (
                  <img
                    key={i}
                    src={src}
                    className="notes-run-image"
                    alt={t('run.plotAlt', { n: i + 1 })}
                    loading="lazy"
                    onClick={function () {
                      setPlotZoom({ src: src, caption: t('run.plotAlt', { n: i + 1 }) });
                    }}
                  />
                );
              })}
            </div>
          )}
        </div>
      ) : null}
      {/* Zoomed plot lightbox (shared ImageLightbox with the note figures) */}
      {plotZoom ? (
        <ImageLightbox
          url={plotZoom.src}
          description={plotZoom.caption}
          onClose={function () { setPlotZoom(null); }}
        />
      ) : null}
    </div>
  );
}

/* ============================================================
 * 8. DocumentReviewCard —— the document-level review summary card
 * ============================================================ */

/**
 * The whole-document review summary (generated by merger.py deterministically
 * concatenating each section's summary — not an extra LLM call). Placed at the
 * top of the content area so readers see the big picture before reviewing
 * section by section. Not rendered when document_summary is empty (old data.json).
 * @param {string} props.documentSummary the document-level review summary
 * @param {number} props.totalSections  total number of sections
 */
function DocumentReviewCard({ documentSummary, totalSections }) {
  const [expanded, setExpanded] = useState(false);
  if (!documentSummary || !documentSummary.trim()) return null;

  const preview = documentSummary.split('\n').slice(0, 3).join('\n');
  const isLong = documentSummary.length > preview.length;

  return (
    <section className="notes-review-card">
      <h3 className="notes-review-title">{t('review.title', { n: totalSections })}</h3>
      <pre className="notes-review-text">{expanded ? documentSummary : preview}</pre>
      {isLong ? (
        <button
          type="button"
          className="notes-review-toggle"
          onClick={function () {
            setExpanded(function (p) { return !p; });
          }}
        >
          {expanded ? t('review.collapse') : t('review.expand')}
        </button>
      ) : null}
    </section>
  );
}

/* ============================================================
 * 8b. ContentArea —— the content area (with lazy rendering)
 * ============================================================ */

/**
 * The content area (chapter + page scoped mode).
 * The left TOC is grouped by chapter → the right side shows ONE page (one
 * section) of the current chapter at a time; "‹ prev page / next page ›"
 * buttons paginate just like chapter switching (crossing the chapter boundary
 * hops to the adjacent chapter). Sidebar clicks and search hits target a page
 * directly (App computes chapter+page and passes them as props).
 *
 * @param {Array}    props.sections      all sections
 * @param {Array}    props.chapters      [{name, section_indices}] (optional → single-chapter mode)
 * @param {number}   props.activeChapter current chapter index (index into the chapters array)
 * @param {function} props.onChapterChange chapter change callback (new index)
 * @param {number}   props.activePage    current page index (index into the chapter's sections)
 * @param {function} props.onPageChange  page change callback (new index)
 * @param {Set}      props.expandedSet   set of expanded section_index values
 * @param {function} props.onToggleSection expand/collapse callback
 * @param {function} props.onEditSave   section edit save callback (idx, changes) → Promise
 */
function ContentArea({
  sections,
  chapters,
  activeChapter,
  onChapterChange,
  activePage,
  onPageChange,
  expandedSet,
  onToggleSection,
  onEditSave,
  documentSummary,
}) {
  // Restart signal: incremented by the "↻ restart" button; children (SectionCard
  // bodies) remount via key change → all run outputs clear, code text stays
  const [restartTick, setRestartTick] = useState(0);
  // chapters missing (old data.json) → a single flat "chapter" (equivalent to the old behavior)
  const groups =
    Array.isArray(chapters) && chapters.length > 0
      ? chapters
      : [
          {
            name: t('section.toc'),
            section_indices: sections.map(function (s) { return s.section_index; }),
          },
        ];
  // Defensive: activeChapter out of range (after data changes) → clamp to the valid range
  const safeChapter = Math.max(0, Math.min(activeChapter, groups.length - 1));
  const currentGroup = groups[safeChapter] || groups[0];
  // The current chapter's sections (ascending by section_index within the chapter, guaranteed by merger)
  const chapterSections = (currentGroup.section_indices || [])
    .map(function (si) { return sections[si]; })
    .filter(function (s) { return s && typeof s === 'object'; });

  const total = chapterSections.length;
  const contentTopRef = useRef(null);

  // Chapter switch → scroll back to the top of the content area. Page reset
  // is handled by App's handleChapterChange (page 0 when a new chapter is
  // entered through the nav buttons; a specific page via sidebar navigation).
  useEffect(
    function () {
      if (contentTopRef.current) {
        contentTopRef.current.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
      // Leaving a chapter tears down BOTH persistent code sessions: each
      // chapter is an independent workbook (state must NOT leak across chapters)
      JS_REPL.destroy();          // browser JS REPL
      CHAPTER_SESSION.clearAll(); // server-side replay history
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [safeChapter]  // triggered only by chapter switches
  );

  // Stable toggle callback: each card holds the same (idx-parameterized) function
  // reference, which together with SectionCard's memo keeps all cards from
  // being invalidated when App re-renders
  const makeToggle = useCallback(
    function (idx) {
      return function () {
        onToggleSection(idx);
      };
    },
    [onToggleSection]
  );

  // The document-level review summary is shown only on the first chapter (the big-picture entry)
  const showReviewCard = safeChapter === 0;

  // Chapter code-session key: subject + chapter + restart generation. The
  // restart tick in the key means a restart creates a FRESH session (history
  // cleared) without remount tricks; CHAPTER_SESSION.clearAll above handles
  // the chapter-switch case.
  const sessionKey = CURRENT_SUBJECT + ':ch' + safeChapter + ':r' + restartTick;

  // Page-scoped rendering: the current page's section (expanded by default).
  // Guarded clamping: data changes (chapters/pages deleted) must never crash.
  const safePage = Math.max(0, Math.min(activePage, Math.max(0, total - 1)));
  const currentSection = chapterSections[safePage];
  // Prev/next page cross the chapter boundary: page 0's ‹ goes to the previous
  // chapter's last page; the last page's › goes to the next chapter's page 0.
  const prevPageInChapter = safePage > 0;
  const nextPageInChapter = safePage < total - 1;

  /** Switch within the chapter, or hop to the previous chapter's last page. */
  function goToPrevPage() {
    if (prevPageInChapter) {
      onPageChange(safePage - 1);
    } else if (safeChapter > 0) {
      onPageChange(9999); // clamped down to the last page of the new chapter
      onChapterChange(safeChapter - 1);
    }
  }

  /** Switch within the chapter, or hop to the next chapter's first page. */
  function goToNextPage() {
    if (nextPageInChapter) {
      onPageChange(safePage + 1);
    } else if (safeChapter < groups.length - 1) {
      onPageChange(0);
      onChapterChange(safeChapter + 1);
    }
  }

  // Page switch → scroll back to the content top
  useEffect(
    function () {
      if (contentTopRef.current) {
        contentTopRef.current.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [safePage, safeChapter]
  );

  return (
    <main className="notes-content">
      {/* The chapter header bar was removed entirely (user request): the
       * chapter name + position were redundant with the sidebar TOC, and the
       * code-session restart button moved into the bottom page-nav bar.
       * Scroll anchor kept for the page-switch scroll-to-top behavior. */}
      <div ref={contentTopRef} aria-hidden="true" />

      {/* Document-level review summary card (first chapter only; generated by merger.py, not an LLM call) */}
      {showReviewCard && safePage === 0 ? (
        <DocumentReviewCard documentSummary={documentSummary} totalSections={sections.length} />
      ) : null}
      {/* Empty-data defense: an explicit placeholder when the current chapter has no sections */}
      {total === 0 ? (
        <div className="notes-empty-state">{t('empty.sections')}</div>
      ) : null}
      {currentSection ? (
        <SectionCard
          key={'r' + restartTick + '-p' + safePage + '-' + currentSection.section_index}
          section={currentSection}
          expanded={true}
          onToggle={makeToggle(currentSection.section_index)}
          onEditSave={onEditSave}
          sessionKey={sessionKey}
        />
      ) : null}

      {/* Bottom page navigation. Hidden when the current chapter has a single
       * section AND it is the only chapter (nothing to switch — no pages, no
       * adjacent chapter to hop to; a lone bar with two disabled buttons is
       * noise). Multi-section chapters keep it; at chapter edges the ‹ › hop
       * to the adjacent chapter. */}
      {total > 1 || groups.length > 1 ? (
        <div className="notes-page-nav notes-page-nav-bottom">
          <button
            type="button"
            className="notes-chapter-button"
            disabled={safeChapter === 0 && safePage === 0}
            onClick={goToPrevPage}
          >
            ‹ {t('page.prev')}
          </button>
          <span className="notes-page-title">
            {groups.length > 1
              ? t('page.positionGlobal', {
                  chapter: localizeChapterName(currentGroup.name),
                  n: safePage + 1,
                  m: total,
                })
              : t('page.position', { n: safePage + 1, m: total })}
          </span>
          <button
            type="button"
            className="notes-chapter-button"
            disabled={safeChapter >= groups.length - 1 && safePage >= total - 1}
            onClick={goToNextPage}
          >
            {t('page.next')} ›
          </button>
          {/* Session restart lives here now (the old chapter header bar was
           * removed): resets BOTH persistent code sessions, code text stays */}
          <button
            type="button"
            className="notes-chapter-button notes-chapter-restart"
            title={t('run.restartHint')}
            onClick={function () {
              JS_REPL.destroy();
              CHAPTER_SESSION.clearAll();
              setRestartTick(function (prev) { return prev + 1; });
            }}
          >
            ↻ {t('run.restart')}
          </button>
        </div>
      ) : null}
    </main>
  );
}

/* ============================================================
 * 9. ErrorBanner —— fullscreen banner when /api/data fails
 * ============================================================ */

/**
 * Fullscreen error banner: notes data failed to load + collapsible error details + retry button.
 * Retry = re-run the bootstrap flow (status → data), not a full page reload.
 * @param {string}   props.errorMessage error detail text
 * @param {function} props.onRetry      retry callback
 */
function ErrorBanner({ errorMessage, onRetry }) {
  const [showDetail, setShowDetail] = useState(false);
  return (
    <div className="notes-fullscreen-error" role="alert">
      <div className="notes-error-icon">⚠</div>
      <h2 className="notes-error-title">{t('error.title')}</h2>
      <p className="notes-error-hint">
        {t('error.hint.prefix')}<code>python server.py</code>
        {t('error.hint.mid')}<code>http://localhost:8080</code>
      </p>
      {/* Collapsible error details: collapsed by default, click to expand */}
      <button
        type="button"
        className="notes-error-detail-toggle"
        onClick={function () {
          setShowDetail(function (prev) {
            return !prev;
          });
        }}
      >
        {showDetail ? t('error.detail.collapse') : t('error.detail.expand')}
      </button>
      {showDetail ? (
        <pre className="notes-error-detail">{errorMessage || t('error.unknown')}</pre>
      ) : null}
      <button type="button" className="notes-retry-button" onClick={onRetry}>
        {t('error.retry')}
      </button>
    </div>
  );
}

/* ============================================================
 * 10. StatusChecker —— startup status check
 * ============================================================ */

/**
 * SetupPanel —— the onboarding form shown when data is not generated (the data-not-ready branch).
 *
 * Features (matching server.py's /api/upload / /api/config / /api/generate):
 *   1. File selection (.pdf/.pptx) → POST /api/upload
 *   2. Provider dropdown (openai/anthropic/gemini) + Model input (optional) +
 *      an API key password field → submitted together with the generate request
 *   3. Click "Generate notes" → POST /api/generate → poll /api/generate/status
 *      (while the pipeline runs, show the log tail + spinner)
 *   4. Success (exit_code=0 and data_ready) → window.location.reload();
 *      after the reload the normal READY rendering branch takes over
 *
 * State: SetupPanel owns its state (upload status / form / generation progress)
 * and does not lift it to App — this component is rendered only in the
 * data-not-ready branch.
 */
const SETUP_PROVIDERS = [
  { value: 'openai', label: 'OpenAI', defaultModel: 'gpt-4o-mini' },
  { value: 'anthropic', label: 'Anthropic', defaultModel: 'claude-3-5-haiku-20241022' },
  { value: 'gemini', label: 'Gemini', defaultModel: 'gemini-1.5-flash' },
];

function StatusChecker({ phase }) {
  if (phase === 'loading-status') {
    return (
      <div className="notes-fullscreen-status">
        <div className="notes-spinner" aria-hidden="true" />
        <p>{t('status.loading.status')}</p>
      </div>
    );
  }
  // data_ready=false → render SetupPanel (upload + config + generate)
  return <SetupPanel />;
}

/**
 * SetupPanel —— upload + LLM config + one-click generate (the data-not-ready view).
 *
 * Three sub-steps in a single form:
 *   1. Pick a .pdf/.pptx file → upload into input/ (POST /api/upload)
 *   2. Pick a provider / fill in a model (optional) / fill in the API key
 *   3. "Generate notes" → POST /api/generate (carrying the form config) → poll
 *      /api/generate/status (1.5s interval) → exit_code=0 and data_ready=true
 *      → window.location.reload() into the notes view
 *
 * Error handling: upload/generate request failures show an error line; pipeline
 * failure (non-zero exit_code) shows a failure notice + the log tail so the user
 * can fix things and retry. On mount, GET /api/config echoes the saved config
 * (when has_key is set, the key need not be re-entered).
 */
function SetupPanel({ embedded }) {
  // ── Form state ──
  const [fileName, setFileName] = useState('');
  // Subject name (multi-subject library): initial = the subject from the current
  // URL/localStorage; the user may enter a new name (creating a subject) or keep
  // it (replacing that subject's content)
  const [subject, setSubject] = useState(CURRENT_SUBJECT);
  const [provider, setProvider] = useState('');
  const [model, setModel] = useState('');
  const [apiKey, setApiKey] = useState('');
  // Echo of the saved config (server-side /api/config)
  const [savedHasKey, setSavedHasKey] = useState(false);
  const [savedProvider, setSavedProvider] = useState('');
  // Upload/generate state machine: '' idle | 'uploading' | 'generating' | 'success' | 'failed'
  const [action, setAction] = useState('');
  const [message, setMessage] = useState('');
  const [logTail, setLogTail] = useState([]);

  // On mount: GET /api/config to echo the saved config (silent on failure — having no
  // saved config on first use is normal)
  useEffect(function () {
    fetchJson('/api/config')
      .then(function (cfg) {
        if (cfg && typeof cfg === 'object') {
          if (cfg.provider) {
            setProvider(cfg.provider);
            setSavedProvider(cfg.provider);
          }
          if (typeof cfg.model === 'string') setModel(cfg.model);
          setSavedHasKey(cfg.has_key === true);
        }
      })
      .catch(function () {
        /* Silent: /api/config failure does not block using the form */
      });
  }, []);

  /** Manually check generation progress (triggered by the "Check progress" button, not automatic polling) */
  function checkProgress() {
    fetchJson('/api/generate/status')
      .then(function (status) {
        if (!status || typeof status !== 'object') return;
        if (Array.isArray(status.log_tail)) setLogTail(status.log_tail);
        if (status.running === true) {
          setMessage(t('setup.msg.running'));
          return;
        }
        if (status.exit_code === 0 && status.data_ready === true) {
          setAction('success');
          setMessage(t('setup.msg.done'));
        } else if (status.exit_code != null) {
          setAction('failed');
          setMessage(t('setup.msg.failed', { code: status.exit_code }));
        }
      })
      .catch(function (progressError) {
        setMessage(t('setup.msg.progressFail', { msg: progressError.message || String(progressError) }));
      });
  }

  /** Form validation + upload the file + start generation */
  async function handleGenerate() {
    setMessage('');
    setLogTail([]);
    if (!fileName) {
      setMessage(t('setup.msg.noFile'));
      setAction('failed');
      return;
    }
    // Already configured (both provider + key present) → no re-entry needed, generate
    // directly; not configured → provider + key are required (model is optional)
    const alreadyConfigured = provider !== '' && (savedHasKey || apiKey !== '');
    if (!alreadyConfigured) {
      if (!provider) {
        setMessage(t('setup.msg.noProvider'));
        setAction('failed');
        return;
      }
      // Leaving it empty is allowed when the key is already saved server-side (savedHasKey)
      if (!apiKey && !savedHasKey) {
        setMessage(t('setup.msg.noKey'));
        setAction('failed');
        return;
      }
    }

    // ── Subject name validation (multi-subject library: upload/generate both go into the current subject) ──
    if (!SUBJECT_NAME_RE.test(subject)) {
      setMessage(t('setup.msg.badSubject'));
      setAction('failed');
      return;
    }

    // ── Step 1: upload the file (written to library/<subject>/input/) ──
    setAction('uploading');
    setMessage(t('setup.msg.uploading', { file: fileName, subject: subject }));
    try {
      const fileInput = document.getElementById('setup-file-input');
      const file = fileInput && fileInput.files ? fileInput.files[0] : null;
      if (file) {
        const form = new FormData();
        form.append('file', file);
        form.append('subject', subject);
        const resp = await fetch('/api/upload', { method: 'POST', body: form });
        const result = await resp.json().catch(function () {
          return {};
        });
        if (!resp.ok) {
          throw new Error(result && result.error ? result.error : t('setup.msg.uploadHttp', { status: resp.status }));
        }
      }
    } catch (uploadError) {
      setAction('failed');
      setMessage(t('setup.msg.uploadFail', { msg: uploadError.message || String(uploadError) }));
      return;
    }

    // ── Step 2: start generation (python main.py --subject <subject>) ──
    setAction('generating');
    setMessage(t('setup.msg.starting', { subject: subject }));
    try {
      // When already configured, include fields only if newly entered (provider/model
      // left blank → the server uses the saved/.env values; when not configured, the
      // required fields are guaranteed by the validation above)
      const body = { subject: subject };
      if (!alreadyConfigured || provider !== '') body.provider = provider;
      if (!alreadyConfigured && model) body.model = model;
      if (apiKey) body.api_key = apiKey;
      const resp = await fetch('/api/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const result = await resp.json().catch(function () {
        return {};
      });
      if (!resp.ok) {
        throw new Error(result && result.error ? result.error : t('setup.msg.generateHttp', { status: resp.status }));
      }
      // Started successfully → prompt the user to check progress manually (automatic frontend polling is forbidden)
      setMessage(t('setup.msg.started'));
    } catch (generateError) {
      setAction('failed');
      setMessage(t('setup.msg.generateFail', { msg: generateError.message || String(generateError) }));
    }
  }

  const busy = action === 'uploading' || action === 'generating';
  // Provider placeholder hint (when nothing is selected)
  const defaultModelHint = SETUP_PROVIDERS.find(function (p) {
    return p.value === provider;
  });
  // When the user filled in a model, show it; otherwise the placeholder shows the default model
  const modelPlaceholder = defaultModelHint
    ? t('setup.model.default', { model: defaultModelHint.defaultModel })
    : t('setup.model.placeholder');
  // Complete config already present (provider + key) → one-step upload: picking a
  // file is enough to generate; picking a provider / entering a key every time is
  // no longer required (the config is in .env or already saved)
  const configured = provider !== '' && (savedHasKey || apiKey !== '');
  // Config summary for display (provider label + model)
  const providerLabel = defaultModelHint ? defaultModelHint.label : provider;
  const modelLabel = model || (defaultModelHint ? defaultModelHint.defaultModel : '');

  return (
    <div className="notes-setup-wrap">
      <div className="notes-setup-card">
        <div className="notes-setup-icon">📚</div>
        {/* Spec §8 copy: when data_ready=false, prompt to run python main.py first */}
        <h2 className="notes-setup-title">
          {embedded ? t('setup.title.embedded') : t('setup.title.full')}
        </h2>
        <p className="notes-setup-hint">
          {embedded ? (
            t('setup.hint.embedded')
          ) : (
            <span>
              {t('setup.hint.full.1')}<code>python main.py</code>
              {t('setup.hint.full.2')}<code>input/</code>
              {t('setup.hint.full.3')}<code>.env</code>
              {t('setup.hint.full.4')}<code>python main.py</code>
              {t('setup.hint.full.5')}<code>python server.py</code>
              {t('setup.hint.full.6')}
            </span>
          )}
        </p>

        {/* Summary line when configured: provider/model at a glance, no re-entry needed */}
        {configured ? (
          <p className="notes-setup-configured">
            {t('setup.configured', { provider: providerLabel, model: modelLabel })}
          </p>
        ) : null}

        {/* ── 1. Subject name (multi-subject library: decides which shelf the file goes on) ── */}
        <label className="notes-setup-file-label" htmlFor="setup-subject-input">
          <span className="notes-setup-step">1</span>
          {t('setup.subject.label')}
        </label>
        <input
          id="setup-subject-input"
          type="text"
          className="notes-setup-input"
          placeholder={t('setup.subject.placeholder')}
          value={subject}
          disabled={busy}
          autoComplete="off"
          onChange={function (e) {
            setSubject(e.target.value.trim());
            setMessage('');
          }}
        />

        {/* ── 2. File selection ── */}
        <label className="notes-setup-file-label" htmlFor="setup-file-input">
          <span className="notes-setup-step">2</span>
          {t('setup.file.label')}
        </label>
        <div className="notes-setup-file-row">
          <input
            id="setup-file-input"
            type="file"
            accept=".pdf,.pptx"
            disabled={busy}
            onChange={function (e) {
              const f = e.target.files && e.target.files[0];
              setFileName(f ? f.name : '');
              setMessage('');
            }}
          />
          {fileName ? (
            <span className="notes-setup-file-ok">{fileName}</span>
          ) : null}
        </div>

        {/* ── 3/4. Provider + Model + API key (hidden when configured; one-step upload) ── */}
        {configured ? null : (
        <div className="notes-setup-fields">
        <label className="notes-setup-file-label" htmlFor="setup-provider-select">
          <span className="notes-setup-step">3</span>
          {t('setup.provider.label')}
        </label>
        <select
          id="setup-provider-select"
          className="notes-setup-select"
          value={provider}
          disabled={busy}
          onChange={function (e) {
            setProvider(e.target.value);
            if (savedHasKey && e.target.value === savedProvider) {
              // Switching back to the provider with a saved key → no re-entry required
            } else {
              setSavedHasKey(false);
            }
            setMessage('');
          }}
        >
          <option value="">{t('setup.provider.placeholder')}</option>
          {SETUP_PROVIDERS.map(function (p) {
            return (
              <option key={p.value} value={p.value}>
                {p.label}
              </option>
            );
          })}
        </select>

        {/* ── 4. Model (optional) + API key ── */}
        <label className="notes-setup-file-label" htmlFor="setup-model-input">
          <span className="notes-setup-step">4</span>
          {t('setup.model.label')}
        </label>
        <input
          id="setup-model-input"
          type="text"
          className="notes-setup-input"
          placeholder={modelPlaceholder}
          value={model}
          disabled={busy}
          autoComplete="off"
          onChange={function (e) {
            setModel(e.target.value);
          }}
        />
        <input
          id="setup-apikey-input"
          type="password"
          className="notes-setup-input"
          placeholder={savedHasKey ? t('setup.apikey.saved') : t('setup.apikey.placeholder')}
          value={apiKey}
          disabled={busy}
          autoComplete="new-password"
          onChange={function (e) {
            setApiKey(e.target.value);
          }}
        />
        </div>
        )}

        {/* ── Generate / progress / refresh buttons (§8: refresh = window.location.reload full page reload) ── */}
        <button
          type="button"
          className="notes-setup-generate-button"
          disabled={busy}
          onClick={function () {
            handleGenerate().catch(function (uncaught) {
              setAction('failed');
              setMessage(t('setup.msg.internal', { msg: uncaught && uncaught.message ? uncaught.message : String(uncaught) }));
            });
          }}
        >
          {busy ? t('setup.generating') : t('setup.generate')}
        </button>
        {action === 'generating' || action === 'success' || logTail.length > 0 ? (
          <button
            type="button"
            className="notes-setup-secondary-button"
            disabled={busy}
            onClick={function () {
              checkProgress();
            }}
          >
            {t('setup.progress')}
          </button>
        ) : null}
        <button
          type="button"
          className="notes-setup-secondary-button"
          onClick={function () {
            // Spec §8: the refresh button calls window.location.reload() directly;
            // no refresh logic in React state, just a full page reload
            window.location.reload();
          }}
        >
          {t('setup.refresh')}
        </button>

        {/* ── Status notice / log ── */}
        {message ? (
          <p className={'notes-setup-message' + (action === 'failed' ? ' is-error' : '')}>
            {message}
          </p>
        ) : null}
        {busy ? <div className="notes-spinner" aria-hidden="true" /> : null}
        {logTail.length > 0 ? (
          <pre className="notes-setup-log">{logTail.slice(-15).join('\n')}</pre>
        ) : null}

        <p className="notes-setup-privacy">{t('setup.privacy')}</p>
      </div>
    </div>
  );
}

/* ============================================================
 * 11. App —— root component (global state management)
 * ============================================================ */

/** Startup phase state machine */
const PHASE = {
  LOADING_STATUS: 'loading-status', // requesting /api/status
  DATA_NOT_READY: 'data-not-ready', // data_ready=false
  LOADING_DATA: 'loading-data', // requesting /api/data
  ERROR: 'error', // /api/data failed (fullscreen ErrorBanner)
  READY: 'ready', // data loaded successfully, normal rendering
};

/**
 * App root component.
 * Global state:
 *   - phase            startup phase state machine
 *   - data             data.json data
 *   - searchIndex      inverted index (search_index.json)
 *   - searchAvailable  search availability (status.search_ready && /api/search succeeded)
 *   - darkMode         dark mode boolean
 *   - expandedSet      set of expanded section_index values (Set)
 *   - dataError        /api/data error details
 *   - searchMessage    search result notice
 *
 * Bootstrap flow (spec §8):
 *   App mount → GET /api/status (once only, no polling)
 *     data_ready=false → "data not generated yet, run python main.py first" + refresh button
 *     data_ready=true  → GET /api/data → render content
 *   /api/data failure  → fullscreen "cannot load notes data…" + error details + retry
 *   /api/search failure → search silently disabled, browsing works normally
 */
function App() {
  // ── Global state ────────────────────────────────────────────
  const [phase, setPhase] = useState(PHASE.LOADING_STATUS);
  const [data, setData] = useState(null);
  const [searchIndex, setSearchIndex] = useState(null);
  // null = index probing ("Loading search index…"), false = confirmed unavailable
  const [searchAvailable, setSearchAvailable] = useState(null);
  const [darkMode, setDarkMode] = useState(function () {
    // Initialization: localStorage first; null → system preference prefers-color-scheme
    const stored = safeGetLocalStorage(DARK_MODE_STORAGE_KEY);
    if (stored !== null) {
      return stored === 'true';
    }
    try {
      return window.matchMedia('(prefers-color-scheme: dark)').matches;
    } catch (e) {
      // matchMedia unavailable (extreme environment) → default to light
      return false;
    }
  });
  const [expandedSet, setExpandedSet] = useState(function () {
    return new Set();
  });
  // Language epoch: switchUiLang bumps the module-level UI_LANG and fires
  // 'notes-lang-change'; this state change re-renders the whole tree in the
  // new language in place (no reload → reading position, expansions, and
  // view state all survive).
  const [, setLangEpoch] = useState(UI_LANG_EPOCH);
  useEffect(function () {
    function onLangChange() {
      setLangEpoch(UI_LANG_EPOCH);
    }
    window.addEventListener('notes-lang-change', onLangChange);
    return function () {
      window.removeEventListener('notes-lang-change', onLangChange);
    };
  }, []);
  const [dataError, setDataError] = useState('');
  const [searchMessage, setSearchMessage] = useState('');
  // Current chapter index (the right content area renders only that chapter's sections)
  const [activeChapter, setActiveChapter] = useState(0);
  // Current page within the chapter (section-level pagination; owned here so
  // sidebar navigation / search hits can target a specific page directly)
  const [activePage, setActivePage] = useState(0);
  // Upload modal: the notes view has a persistent "upload new file" entry that
  // opens SetupPanel (same component: fullscreen in the data-not-ready branch,
  // modal in the READY branch)
  const [uploadOpen, setUploadOpen] = useState(false);
  // Code playground as a full-page view: opening it replaces the whole notes
  // view (not a panel below); closing returns to the notes. Drafts persist in
  // localStorage either way.
  const [view, setView] = useState('notes'); // 'notes' | 'playground' | 'search-results' | 'flashcards'
  // Search results for the results view: {query, hits: [{section_index,
  // section, chapter, hits}]} sorted by hit count desc; null = not searching
  const [searchResults, setSearchResults] = useState(null);
  // Delete-notes request in flight (topbar button shows "deleting…" and blocks re-clicks)
  const [deleting, setDeleting] = useState(false);
  // Themed delete confirmation dialog open (replaced the native window.confirm)
  const [confirmDelete, setConfirmDelete] = useState(false);

  // ── Bootstrap flow: load status + data + search ─────────────

  /**
   * Run the full bootstrap loading flow (once on mount; reused when ErrorBanner retries).
   * Every fetch inside has error handling; unhandled rejections are forbidden.
   */
  const bootstrap = useCallback(
    async function () {
      setPhase(PHASE.LOADING_STATUS);
      setSearchMessage('');

      // ── Step 1: GET /api/status (once only, polling forbidden) ──
      let status;
      try {
        status = await fetchJson('/api/status');
      } catch (statusError) {
        // /api/status failure (server.py not running) → the same fullscreen error
        // as /api/data, with the error details tagged as coming from /api/status
        setDataError('[GET /api/status] ' + statusError.message);
        setPhase(PHASE.ERROR);
        return;
      }
      // Defensive: validate the status response shape
      if (!status || typeof status !== 'object') {
        setDataError(t('error.invalidStatusResponse'));
        setPhase(PHASE.ERROR);
        return;
      }

      // ── data_ready=false → prompt to run python main.py first ──
      if (status.data_ready !== true) {
        setPhase(PHASE.DATA_NOT_READY);
        return;
      }

      // ── Step 2: data_ready=true → GET /api/data ──
      setPhase(PHASE.LOADING_DATA);
      try {
        const fetchedData = await fetchJson('/api/data');
        if (!isValidData(fetchedData)) {
          throw new Error(t('error.invalidData'));
        }
        setData(fetchedData);
      } catch (dataError2) {
        // /api/data failure → fullscreen notice + error details + retry button
        setDataError('[GET /api/data] ' + dataError2.message);
        setPhase(PHASE.ERROR);
        return;
      }

      setPhase(PHASE.READY);

      // ── Step 3: GET /api/search (failure → silently disabled, browsing unaffected) ──
      // Both status.search_ready=false and a fetch failure disable search.
      // Every branch converges searchAvailable from null (probing) to
      // true/false, so the search box never stays stuck in "Loading search index…"
      if (status.search_ready === true) {
        try {
          const idx = await fetchJson('/api/search');
          if (idx && typeof idx === 'object' && !Array.isArray(idx)) {
            setSearchIndex(idx);
            setSearchAvailable(true);
          } else {
            // Invalid inverted-index shape → treat as a search failure (silently disabled)
            setSearchAvailable(false);
          }
        } catch (searchError) {
          // /api/search failure → search silently disabled, no error banner
          setSearchAvailable(false);
        }
      } else {
        // status.search_ready=false → confirm unavailable immediately (stop showing the probing state)
        setSearchAvailable(false);
      }
    },
    []
  );

  // Run the bootstrap flow once on mount (empty dependency array → no polling)
  useEffect(
    function () {
      // All exceptions inside the async function are already caught; this catch is the last line of defense
      bootstrap().catch(function (uncaught) {
        setDataError('[bootstrap] ' + (uncaught && uncaught.message ? uncaught.message : String(uncaught)));
        setPhase(PHASE.ERROR);
      });
    },
    [bootstrap]
  );

  // ── dark mode: sync localStorage + root element class ──────
  // useLayoutEffect (runs before paint): avoids a white first-frame flash for dark-preference users
  useLayoutEffect(
    function () {
      // Persist the state to localStorage ('true'/'false')
      safeSetLocalStorage(DARK_MODE_STORAGE_KEY, darkMode ? 'true' : 'false');
      // Toggle the 'dark' class on <html> (documentElement):
      // if it were only attached to the #root div, the body background and the
      // global scrollbar styles (outside #root, referencing :root variables)
      // would stay light in dark mode
      const rootEl = document.documentElement;
      if (rootEl) {
        if (darkMode) {
          rootEl.classList.add('dark');
        } else {
          rootEl.classList.remove('dark');
        }
      }
    },
    [darkMode]
  );

  // ── Interaction handlers ────────────────────────────────────

  /** Toggle dark mode (DarkModeToggle callback) */
  function handleToggleDarkMode() {
    setDarkMode(function (prev) {
      return !prev;
    });
  }

  /** Toggle a single section's expand/collapse (SectionCard callback) */
  function handleToggleSection(sectionIndex) {
    setExpandedSet(function (prev) {
      const next = new Set(prev);
      if (next.has(sectionIndex)) {
        next.delete(sectionIndex);
      } else {
        next.add(sectionIndex);
      }
      return next;
    });
  }

  /**
   * Locate the target section in page mode: compute (chapter, page) from the
   * data structure directly and set both — ContentArea renders that page.
   * @param {number} sectionIndex the target section_index
   */
  function scrollToSection(sectionIndex) {
    const chapters = data && Array.isArray(data.chapters) ? data.chapters : [];
    for (let ci = 0; ci < chapters.length; ci++) {
      const g = chapters[ci];
      if (!g || !Array.isArray(g.section_indices)) continue;
      const pos = g.section_indices.indexOf(sectionIndex);
      if (pos !== -1) {
        setActiveChapter(ci);
        setActivePage(pos);
        return;
      }
    }
    // Not found in any chapter (defensive) → no-op
  }

  /**
   * Find which chapter a section belongs to (sidebar clicks / search hits can
   * cross chapters). chapters is [{name, section_indices}]: returns the index
   * of the first chapter containing the section_index; not found (defensive)
   * → the current chapter.
   * @param {number} sectionIndex
   * @returns {number} index into the chapters array
   */
  function chapterOfSection(sectionIndex) {
    const chapters = data && Array.isArray(data.chapters) ? data.chapters : [];
    for (let ci = 0; ci < chapters.length; ci++) {
      const g = chapters[ci];
      if (
        g &&
        Array.isArray(g.section_indices) &&
        g.section_indices.indexOf(sectionIndex) !== -1
      ) {
        return ci;
      }
    }
    return activeChapter;
  }

  /**
   * Delete this subject's generated notes (topbar "🗑 delete notes" button):
   * themed ConfirmDialog (the native window.confirm froze the page and
   * ignored dark mode — round-4 audit) → DELETE /api/notes →
   * window.location.reload() into the data-not-ready (setup) branch. Input
   * files are kept on the server side; regenerating from the same sources is
   * a single click.
   */
  function handleDeleteNotes() {
    if (deleting) return;
    setConfirmDelete(true); // open the themed dialog; the API call happens onConfirm
  }

  /** Confirmed in the dialog → actually call the DELETE endpoint. */
  function handleDeleteNotesConfirmed() {
    if (deleting) return;
    setConfirmDelete(false);
    setDeleting(true);
    // The notes are going away → their flashcard progress goes with them (the
    // marks store is keyed by card text; a regeneration makes new cards anyway)
    safeSetLocalStorage('notes.flashmarks.' + CURRENT_SUBJECT, JSON.stringify({}));
    fetch('/api/notes?subject=' + encodeURIComponent(CURRENT_SUBJECT), {
      method: 'DELETE',
    })
      .then(function (resp) {
        if (!resp.ok) {
          return resp
            .json()
            .catch(function () { return {}; })
            .then(function (err) {
              throw new Error(err && err.error ? err.error : 'HTTP ' + resp.status);
            });
        }
        return null;
      })
      .then(function () {
        // Deleted → reload; /api/status now reports data_ready=false → setup view
        window.location.reload();
      })
      .catch(function (deleteError) {
        setDeleting(false);
        setSearchMessage(
          t('topbar.delete.fail', { msg: deleteError.message || String(deleteError) })
        );
      });
  }

  /**
   * Save an edit of one section (SectionCard/SectionEditor callback):
   * PATCH /api/notes {section_index, changes} → merge the updated section
   * into the App data state (immediate re-render, no page reload; the
   * server also rebuilds the search index so the new text is searchable).
   * @param {number} sectionIndex 0-based section_index
   * @param {object} changes whitelisted field changes
   * @returns {Promise} resolves on success, rejects with the server error
   */
  const handleEditSave = useCallback(
    function (sectionIndex, changes) {
      return fetchJson('/api/notes?subject=' + encodeURIComponent(CURRENT_SUBJECT), {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ section_index: sectionIndex, changes: changes }),
      }).then(function () {
        setData(function (prev) {
          if (!prev || !Array.isArray(prev.sections)) return prev;
          const nextSections = prev.sections.map(function (s, i) {
            // Shallow-merge the changes into the matching section (copy kept
            // intact so memo'd SectionCards see the identity change)
            return i === sectionIndex ? Object.assign({}, s, changes) : s;
          });
          return Object.assign({}, prev, { sections: nextSections });
        });
        setSearchMessage('');
      });
    },
    []  // CURRENT_SUBJECT is a module constant; setData/setSearchMessage are stable
  );

  /**
   * Sidebar navigation: switch to the page containing the target section
   * (single-page mode shows that section expanded; scrollToSection computes
   * and sets both the chapter and the page index).
   */
  function handleNavigate(sectionIndex) {
    scrollToSection(sectionIndex);
  }

  /**
   * Search handler (SearchBar callback).
   * Flow:
   *   1. tokenizeQuery tokenization (same logic as the backend)
   *   2. Look up each token in the inverted index, union the hit lists,
   *      then rank sections where all tokens appear (intersection) first:
   *      this MVP implementation = count the tokens hit per section;
   *      more hits rank higher (both a union and a weighted intersection)
   *   3. Multiple hits → expand all + scroll to the first; single hit → expand
   *      + scroll; no hits → "no matching content"
   *   4. No tokens (a whitespace-only query) → clear the notice
   * @param {string} query the user's raw query
   * @param {object} index the inverted index {"token": [section_index,...]}
   */
  /** Input content changed (SearchBar callback): clear the stale search notice */
  function handleSearchQueryChange() {
    setSearchMessage('');
  }

  function handleSearch(query, index) {
    // Missing index → treat search as unavailable (defensive; the normal flow never gets here)
    if (!index || typeof index !== 'object') {
      setSearchMessage(t('search.message.unavailable'));
      return;
    }
    // Shared tokenization logic, matching the backend
    const tokens = tokenizeQuery(query);
    if (tokens.length === 0) {
      // Empty query → clear the notice and leave the results view if open
      setSearchMessage('');
      setSearchResults(null);
      if (view === 'search-results') setView('notes');
      return;
    }

    // Count tokens hit per section (union of hit lists;
    // the hit count doubles as the token-hit weight used for ranking).
    // Substring matching (user request: typing "el" must find "hello"):
    // instead of an exact key lookup, every index key CONTAINING the query
    // token contributes its section list. Exact-key matches are counted as
    // one hit (no double counting); keys only matched as substrings each
    // contribute as well, weighted the same (MVP ranking: number of tokens
    // matched, not occurrences).
    const hitCounts = new Map(); // section_index -> number of tokens hit
    for (const token of tokens) {
      const matchedSections = new Set(); // one pass over the keys → dedup by section
      for (const key in index) {
        // A query token matches an index key when the key contains it
        // ("el" ⊂ "hello"); short single-CJK tokens stay effectively exact
        // because every Chinese character is its own key.
        if (key.indexOf(token) === -1) continue;
        const sectionList = index[key];
        if (!Array.isArray(sectionList)) continue; // defensive against dirty data
        for (const si of sectionList) {
          if (typeof si === 'number') matchedSections.add(si);
        }
      }
      for (const si of matchedSections) {
        hitCounts.set(si, (hitCounts.get(si) || 0) + 1);
      }
    }

    if (hitCounts.size === 0) {
      // No hits → notice + a results page with an empty state (user request:
      // searches open the results view instead of silently jumping)
      setSearchMessage(t('search.message.noHits'));
      setSearchResults({ query: query, hits: [] });
      setView('search-results');
      return;
    }

    // Sort: by hit-token count descending (sections hitting all tokens — the
    // intersection — rank first), then section_index ascending for a deterministic order
    const sortedHits = Array.from(hitCounts.entries()).sort(function (a, b) {
      if (b[1] !== a[1]) return b[1] - a[1];
      return a[0] - b[0];
    });

    // Build the results-view rows: section data + owning chapter name
    const sections = (data && Array.isArray(data.sections)) ? data.sections : [];
    const chapters = (data && Array.isArray(data.chapters)) ? data.chapters : [];
    const rows = sortedHits.map(function (entry) {
      const si = entry[0];
      const section = sections[si];
      // Find the owning chapter's name (fallback: the empty-string badge hides)
      let chapterName = '';
      for (let ci = 0; ci < chapters.length; ci++) {
        const g = chapters[ci];
        if (g && Array.isArray(g.section_indices) && g.section_indices.indexOf(si) !== -1) {
          chapterName = g.name || '';
          break;
        }
      }
      return { section_index: si, section: section, chapter: localizeChapterName(chapterName), hits: entry[1] };
    });

    // Open the full-page results view (clicking a row navigates; no more
    // "only the first hit is reachable" — user request)
    setSearchMessage('');
    setSearchResults({ query: query, hits: rows });
    setView('search-results');
  }

  /** Open one search result: navigate to its page and leave the results view */
  function handleOpenSearchResult(sectionIndex) {
    scrollToSection(sectionIndex);
    setSearchResults(null);
    setView('notes');
  }

  /** Leave the results view without navigating (back to the notes) */
  function handleBackFromSearch() {
    setSearchResults(null);
    setView('notes');
  }

  // ── Render branches ─────────────────────────────────────────

  // Branch 1/2: starting up / data not generated (StatusChecker placeholder view)
  if (phase === PHASE.LOADING_STATUS || phase === PHASE.DATA_NOT_READY) {
    return (
      <div className={'notes-root' + (darkMode ? ' dark' : '')}>
        <StatusChecker phase={phase} />
      </div>
    );
  }

  // Branch 3: /api/data failure (fullscreen ErrorBanner + retryable)
  if (phase === PHASE.ERROR) {
    return (
      <div className={'notes-root' + (darkMode ? ' dark' : '')}>
        <ErrorBanner
          errorMessage={dataError}
          onRetry={function () {
            // Retry = re-run the bootstrap flow (all fetches start over)
            bootstrap().catch(function (uncaught) {
              setDataError('[bootstrap] ' + (uncaught && uncaught.message ? uncaught.message : String(uncaught)));
              setPhase(PHASE.ERROR);
            });
          }}
        />
      </div>
    );
  }

  // Branch 4: data still loading (a brief transitional state after data_ready)
  if (phase === PHASE.LOADING_DATA) {
    return (
      <div className={'notes-root' + (darkMode ? ' dark' : '')}>
        <div className="notes-fullscreen-status">
          <div className="notes-spinner" aria-hidden="true" />
          <p>{t('status.loading.data')}</p>
        </div>
      </div>
    );
  }

  // Branch 5: READY — normal rendering (sidebar + content + search + dark mode toggle)
  // Defensive null check on data (theoretically unreachable; prevents a blank-page crash)
  if (!data || !Array.isArray(data.sections)) {
    return (
      <div className={'notes-root' + (darkMode ? ' dark' : '')}>
        <ErrorBanner
          errorMessage={t('error.internal')}
          onRetry={function () {
            bootstrap().catch(function () {
              setPhase(PHASE.ERROR);
            });
          }}
        />
      </div>
    );
  }

  const sections = data.sections;
  const documentTitle =
    typeof data.title === 'string' && data.title.trim() !== '' ? data.title : t('app.title');

  // The sidebar nav shows every section (nav items are lightweight anchor links,
  // excluded from lazy rendering; App handles the scroll fallback when clicking an
  // unrendered section)

  return (
    <div className={'notes-root' + (darkMode ? ' dark' : '')}>
      {/* Subject bookshelf (multi-subject library: switching subjects = a full-page navigation ?subject=) */}
      <SubjectLibraryBar currentSubject={CURRENT_SUBJECT} />
      {/* Top bar: document title + playground view switch + upload + delete notes + dark mode + language */}
      <header className="notes-topbar">
        <div className="notes-topbar-title">
          <h1 className="notes-doc-title">{documentTitle}</h1>
          <span className="notes-doc-meta">
            {t('docmeta.total', { n: data.total_sections != null ? data.total_sections : sections.length })}
          </span>
        </div>
        <button
          type="button"
          className="notes-topbar-upload"
          onClick={function () {
            // Toggle: notes/search-results → playground; playground → notes
            setView(view === 'playground' ? 'notes' : 'playground');
          }}
        >
          {view === 'playground' ? t('topbar.backToNotes') : t('topbar.playground')}
        </button>
        {view === 'notes' ? (
          <button
            type="button"
            className="notes-topbar-upload"
            onClick={function () {
              setUploadOpen(true);
            }}
          >
            {t('topbar.upload')}
          </button>
        ) : null}
        {view === 'notes' && phase === PHASE.READY ? (
          <a
            className="notes-topbar-upload notes-topbar-export"
            href={'/api/export/markdown?subject=' + encodeURIComponent(CURRENT_SUBJECT)}
            download
            title={t('topbar.export.hint')}
          >
            {t('topbar.export')}
          </a>
        ) : null}
        {view === 'notes' && phase === PHASE.READY ? (
          <button
            type="button"
            className="notes-topbar-upload"
            title={t('topbar.flashcards.hint')}
            onClick={function () {
              setView('flashcards');
            }}
          >
            {t('topbar.flashcards')}
          </button>
        ) : null}
        {view === 'notes' ? (
          <button
            type="button"
            className="notes-topbar-delete"
            disabled={deleting}
            title={t('topbar.delete.hint')}
            onClick={handleDeleteNotes}
          >
            {deleting ? t('topbar.delete.deleting') : t('topbar.delete')}
          </button>
        ) : null}
        <DarkModeToggle darkMode={darkMode} onToggle={handleToggleDarkMode} />
        <LanguageToggle />
      </header>

      {/* Search bar stays visible in the notes AND results views (refining the
       * query from the results page should not require going back first) */}
      {view === 'notes' || view === 'search-results' ? (
        <div className="notes-searchbar-wrap">
          <SearchBar
            searchReady={searchAvailable}
            searchIndex={searchIndex}
            onSearch={handleSearch}
            searchMessage={searchMessage}
            onQueryChange={handleSearchQueryChange}
            resultsOpen={searchResults !== null}
          />
        </div>
      ) : null}

      {/* Main body: view switch — notes (sidebar + content), search results,
       * or the full-page playground */}
      {view === 'notes' ? (
        <div className="notes-layout">
          <Sidebar
            sections={sections}
            chapters={data.chapters}
            onNavigate={handleNavigate}
          />
          <ContentArea
            sections={sections}
            chapters={data.chapters}
            activeChapter={activeChapter}
            onChapterChange={setActiveChapter}
            activePage={activePage}
            onPageChange={setActivePage}
            expandedSet={expandedSet}
            onToggleSection={handleToggleSection}
            onEditSave={handleEditSave}
            documentSummary={
              typeof data.document_summary === 'string' ? data.document_summary : ''
            }
          />
        </div>
      ) : view === 'search-results' ? (
        /* Full-page search results: every hit is listed and clickable (the
         * query can be refined in the search bar above) */
        <SearchResultsView
          results={searchResults ? searchResults.hits : []}
          query={searchResults ? searchResults.query : ''}
          onOpen={handleOpenSearchResult}
          onBack={handleBackFromSearch}
        />
      ) : view === 'flashcards' ? (
        /* Full-page flashcard drill mode (derived from loaded data, no fetch) */
        <FlashcardsView
          sections={sections}
          chapters={data.chapters}
          onBack={function () {
            setView('notes');
          }}
        />
      ) : (
        /* Full-page playground view: replaces the whole notes layout */
        <CodePlayground />
      )}

      {/* Delete-notes confirmation (themed dialog, replaces native confirm) */}
      {confirmDelete ? (
        <ConfirmDialog
          title={t('topbar.delete.confirmTitle')}
          message={t('topbar.delete.confirm', { subject: CURRENT_SUBJECT })}
          yesLabel={t('topbar.delete.confirmYes')}
          noLabel={t('topbar.delete.confirmNo')}
          danger
          onConfirm={handleDeleteNotesConfirmed}
          onCancel={function () { setConfirmDelete(false); }}
        />
      ) : null}

      {/* Upload modal: a persistent entry (after generation finishes, SetupPanel reloads the page internally) */}
      {uploadOpen ? (
        <div
          className="notes-upload-modal-overlay"
          onClick={function (e) {
            // Close only when the overlay itself is clicked (clicking the card content does not bubble-close)
            if (e.target === e.currentTarget) setUploadOpen(false);
          }}
        >
          <div className="notes-upload-modal-card">
            <button
              type="button"
              className="notes-upload-modal-close"
              aria-label={t('modal.close')}
              onClick={function () {
                setUploadOpen(false);
              }}
            >
              ×
            </button>
            <SetupPanel />
          </div>
        </div>
      ) : null}
    </div>
  );
}

/* ============================================================
 * 12. Mount entry
 * ============================================================ */

/**
 * Entry: mount App onto #root.
 * All render exceptions are caught by the last line of defense, guaranteeing
 * no silent blank-page crash.
 */
(function mountApp() {
  const container = document.getElementById('root');
  if (!container) {
    // #root missing (index.html is broken) → output a notice via raw DOM
    document.body.innerHTML =
      '<div style="padding:24px;font-family:sans-serif;">' +
      '<strong>' + (typeof t === 'function' ? t('mount.noRoot') : 'mount failed: #root not found') + '</strong></div>';
    return;
  }
  try {
    const root = createRoot(container);
    root.render(<App />);
  } catch (renderError) {
    // React rendering-layer exception (extreme case) → raw DOM notice; a blank page is forbidden
    container.innerHTML =
      '<div style="padding:24px;font-family:sans-serif;">' +
      '<strong>' + (typeof t === 'function' ? t('mount.renderFail') : 'render failed: ') + '</strong>' +
      String(renderError && renderError.message ? renderError.message : renderError) +
      '</div>';
  }
})();
