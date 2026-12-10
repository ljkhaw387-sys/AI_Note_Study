/**
 * ============================================================
 * AI Study Notes Pipeline — 前端应用 (static/app.js)
 * ============================================================
 * 技术栈（CDN no-build 架构，无 npm/webpack）：
 *   - React 18.x（UMD 全局：window.React / window.ReactDOM）
 *   - Babel standalone（浏览器内编译 JSX）
 *   - KaTeX 0.16.x（公式渲染）
 *   - Prism.js 1.29.x（代码高亮）
 *   - Tailwind CDN（工具类样式）
 *
 * 组件树（严格对应规范 §八）：
 *   App                    根组件，管理全局 state
 *   ├── StatusChecker       mount 时调用 GET /api/status（仅一次，禁止 polling）
 *   ├── ErrorBanner        /api/data 失败时全屏提示
 *   ├── DarkModeToggle     切换 dark mode，状态存入 localStorage
 *   ├── Sidebar            sticky，section 导航
 *   │   └── SectionNavItem
 *   ├── SearchBar          search 不可用时 disabled，显示"搜索不可用"
 *   └── ContentArea
 *       └── SectionCard    每个 section 的展开/折叠卡片
 *           ├── SummaryBlock
 *           ├── BulletList
 *           ├── FormulaBlock   KaTeX 渲染（纯 LaTeX，前端包装 $$）
 *           ├── CodeBlock      Prism.js 高亮
 *           ├── ImageBlock     调用 /api/images/ 路由
 *           └── ExampleBlock
 *
 * 约束：
 *   - 仅使用 functional component + useState/useEffect/useRef
 *   - 禁止 class component、Redux/Zustand、DOM traversal 搜索、
 *     遍历 data.json 搜索、自动 polling
 *   - 所有 fetch 均有错误处理，禁止 unhandled rejection / 空白页崩溃
 */

/* ============================================================
 * 0. 从 UMD 全局解构 React（CDN 环境下无 import 语句）
 * ============================================================ */
const { useState, useEffect, useLayoutEffect, useRef, useMemo, useCallback } = window.React;
const { createRoot } = window.ReactDOM;

/* ============================================================
 * 1. 全局常量
 * ============================================================ */

/** Prism 支持的语言集合（与 index.html 中加载的语言包一一对应）。
 *  不在集合内的语言降级为 plaintext 显示。 */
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
]);

/** localStorage 中 dark mode 的存储 key */
const DARK_MODE_STORAGE_KEY = 'darkMode';

/** 懒渲染阈值：sections > 20 才启用 IntersectionObserver 懒加载 */
const LAZY_RENDER_THRESHOLD = 20;

/** 懒渲染初始渲染数量与每次追加数量 */
const LAZY_INITIAL_COUNT = 10;
const LAZY_BATCH_SIZE = 10;

/* ============================================================
 * 2. 工具函数
 * ============================================================ */

/**
 * 与后端（merger.py tokenize_text）完全一致的查询分词函数。
 * 规则（见规范 §5.10）：
 *   - regex \w+ 提取英文单词和数字（Python \w 含 Unicode 字母）
 *   - 中文按单汉字切分
 * 实现与后端逐句对齐：先 lower() 再用 \w+ 等价正则
 * （[\p{L}\p{N}_]+，u 标志启用 Unicode 属性）切出连续段，
 * 段内中文字符逐个输出单字 token，非中文部分整段保留。
 * 中文区间与后端 _CJK_RE 一致：基本区 一-鿿 + 扩展A 㐀-䶿。
 * @param {string} query 用户输入的原始查询字符串
 * @returns {string[]} token 列表（保持出现顺序，不去重）
 */
function tokenizeQuery(query) {
  // 防御性处理：非字符串或空值返回空数组
  if (typeof query !== 'string') return [];
  const tokens = [];
  const lower = query.toLowerCase();
  // \w+ 等价段（Unicode 字母 / 数字 / 下划线），与 Python re \w 对齐
  const segments = lower.match(/[\p{L}\p{N}_]+/gu) || [];
  // 中文单字判断（与后端 _CJK_RE = [一-鿿㐀-䶿] 一致）
  const isCjk = /[一-鿿㐀-䶿]/;
  for (const segment of segments) {
    // 段内：中文字符单字输出，其余（英文/数字）累计成整词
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

/**
 * 将 image path 转换为 /api/images/<filename> 请求 URL。
 * 数据中的 path 形如 "output/images/page_003_img_01.png"，
 * 需剥离 "output/images/" 前缀（同时兼容正/反斜杠写法与
 * 不带前缀的裸文件名）。
 * @param {string} imagePath data.json 中 images[].path 字段
 * @returns {string} 请求 URL，如 "/api/images/page_003_img_01.png"
 */
function toImageUrl(imagePath) {
  // 防御：空值返回空字符串，由调用方跳过渲染
  if (typeof imagePath !== 'string' || imagePath.trim() === '') return '';
  // 统一替换正斜杠与反斜杠后剥离已知前缀
  const normalized = imagePath.replace(/\\/g, '/');
  const stripped = normalized.replace(/^\/?(?:output\/)?images\//i, '');
  // encodeURIComponent 防御路径中的特殊字符
  return '/api/images/' + encodeURIComponent(stripped);
}

/**
 * 安全读取 localStorage（防御隐私模式 / 存储被禁用等异常环境）。
 * @param {string} key
 * @returns {string | null}
 */
function safeGetLocalStorage(key) {
  try {
    return window.localStorage.getItem(key);
  } catch (e) {
    // localStorage 不可用时静默返回 null（dark mode 回退系统偏好）
    return null;
  }
}

/**
 * 安全写入 localStorage（防御存储被禁用 / 配额溢出）。
 * @param {string} key
 * @param {string} value
 */
function safeSetLocalStorage(key, value) {
  try {
    window.localStorage.setItem(key, value);
  } catch (e) {
    // 写入失败不影响功能（仅本次会话生效）
  }
}

/**
 * 安全 JSON fetch 封装：所有网络请求统一走此处，保证
 * - 非 2xx 状态码抛出带状态码的 Error
 * - JSON 解析失败抛出明确 Error
 * - 网络/服务器不可达抛出原始异常
 * @param {string} url 请求地址
 * @returns {Promise<any>} 解析后的 JSON 数据
 */
async function fetchJson(url) {
  let response;
  try {
    response = await fetch(url, {
      method: 'GET',
      headers: { Accept: 'application/json' },
    });
  } catch (networkError) {
    // 网络层失败（服务器未启动 / DNS 失败 / 断网）
    throw new Error('网络请求失败: ' + (networkError && networkError.message ? networkError.message : String(networkError)));
  }
  if (!response.ok) {
    throw new Error('HTTP ' + response.status + ' ' + response.statusText);
  }
  try {
    return await response.json();
  } catch (parseError) {
    throw new Error('JSON 解析失败（响应可能不是合法 JSON）');
  }
}

/**
 * 对数据做防御性校验：data.json 必须含 sections 数组且每个
 * section 的关键字段形状正确。损坏数据返回 null，由上层
 * 进入 ErrorBanner 全屏提示（禁止空白页崩溃）。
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
 * 3. 基础展示组件
 * ============================================================ */

/**
 * SummaryBlock —— section 摘要块。
 * summary 为空时不渲染（规范允许空字符串字段）。
 */
function SummaryBlock({ summary }) {
  if (!summary || typeof summary !== 'string' || summary.trim() === '') {
    return null;
  }
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">摘要</h4>
      <p className="text-sm leading-relaxed" style={{ color: 'var(--notes-text)' }}>
        {summary}
      </p>
    </div>
  );
}

/**
 * BulletList —— 要点列表。
 * bullets 为空数组时不渲染。
 */
function BulletList({ bullets }) {
  if (!Array.isArray(bullets) || bullets.length === 0) return null;
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">要点</h4>
      <ul className="notes-bullet-list">
        {bullets.map(function (b, i) {
          return <li key={i}>{typeof b === 'string' ? b : String(b)}</li>;
        })}
      </ul>
    </div>
  );
}

/**
 * FormulaBlock —— 公式块（KaTeX 渲染）。
 * 规范要求：
 *   - formulas 字段存储纯 LaTeX（不含 $$、\[、\]）
 *   - 块级公式语义（$$...$$）由 KaTeX displayMode: true 等价实现
 *     （KaTeX API 不接受字面 $$ 分隔符，传 "$$x$$" 必抛 ParseError）
 *   - KaTeX 渲染抛异常（try/catch）→ fallback 显示原始 LaTeX
 *   - 禁止崩溃
 * 使用 useMemo 缓存渲染结果（同公式不重复渲染）。
 */
function FormulaBlock({ formula }) {
  const latex = typeof formula === 'string' ? formula : String(formula);

  // useMemo 缓存：输入 LaTeX 不变时不重复调用 katex.renderToString
  const rendered = useMemo(
    function () {
      // KaTeX 未加载（CDN 失败）时直接走 fallback
      if (typeof window.katex === 'undefined' || !window.katex) {
        return { ok: false, html: null, latex: latex };
      }
      try {
        // displayMode: true 承担 $$...$$ 的块级公式语义。
        // 注意：KaTeX API 不接受字面的 $$ 分隔符——传入 "$$...$$"
        // 会稳定抛出 ParseError（"Can't use function '$' in math
        // mode"，见 KaTeX 官方 issue #665/#2805），导致所有公式
        // 都降级为原始文本。因此此处直接传纯 LaTeX（规范 §八
        // "包装 $$" 的块级语义由 displayMode: true 等价实现）
        const html = window.katex.renderToString(latex, {
          displayMode: true,
          throwOnError: true, // 抛异常后由 catch 降级
          strict: 'ignore',
        });
        return { ok: true, html: html, latex: latex };
      } catch (e) {
        // 渲染失败 → fallback：显示原始 LaTeX 文本，禁止崩溃
        return { ok: false, html: null, latex: latex };
      }
    },
    [latex]
  );

  if (rendered.ok) {
    // dangerouslySetInnerHTML 的内容来自 katex.renderToString，
    // KaTeX 对 LaTeX 源文本做了 HTML 转义，安全可控
    return (
      <div
        className="notes-formula katex-display"
        dangerouslySetInnerHTML={{ __html: rendered.html }}
      />
    );
  }
  // fallback：原始 LaTeX 纯文本显示（等宽字体，便于人工识别）
  return <pre className="notes-formula-fallback">{rendered.latex}</pre>;
}

/** 公式容器：标题 + 多个 FormulaBlock，空数组时不渲染 */
function FormulaList({ formulas }) {
  if (!Array.isArray(formulas) || formulas.length === 0) return null;
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">公式</h4>
      {formulas.map(function (f, i) {
        return <FormulaBlock key={i} formula={f} />;
      })}
    </div>
  );
}

/**
 * CodeBlock —— 代码块（Prism.js 高亮）。
 * 规范要求：language 不在支持列表 → fallback plaintext。
 * 使用 useEffect 在 DOM 挂载后调用 Prism.highlight（输出前由
 * Prism.util.encode 做过 HTML 实体转义，安全）。
 */
function CodeBlock({ language, code }) {
  const codeRef = useRef(null);
  const rawCode = typeof code === 'string' ? code : String(code == null ? '' : code);
  const rawLang = typeof language === 'string' ? language.toLowerCase().trim() : '';
  // 不在支持列表 → plaintext（Prism 内置别名，无需额外语言包）
  const lang = SUPPORTED_PRISM_LANGS.has(rawLang) ? rawLang : 'plaintext';

  useEffect(
    function () {
      const el = codeRef.current;
      // 元素未挂载 → 什么都不做（禁止崩溃）
      if (!el) return;
      // Prism 未加载（CDN 失败）/ 语言包缺失 / plaintext → 纯文本显示
      // 说明：effect 完全接管 <code> 的内容（textContent/innerHTML），
      // React 渲染的 children 恒为空，避免 Prism 重写 innerHTML 与
      // React DOM 属主权冲突（rawCode 变化时 React 对已被替换的
      // 文本节点更新会失败）。Prism.highlight 输出前会对代码做
      // HTML 实体转义（Prism.util.encode），XSS 安全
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
        // 高亮失败 → 保持纯文本显示
        el.textContent = rawCode;
      }
    },
    [lang, rawCode]
  );

  return (
    <div className="mb-4">
      <div className="notes-code-lang-tag">{lang}</div>
      <pre className="notes-code-pre">
        <code ref={codeRef} className={'language-' + lang} />
      </pre>
    </div>
  );
}

/** 代码容器：多个 CodeBlock，空数组时不渲染 */
function CodeList({ codeBlocks }) {
  if (!Array.isArray(codeBlocks) || codeBlocks.length === 0) return null;
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">代码</h4>
      {codeBlocks.map(function (cb, i) {
        // 防御：单条损坏不拖垮整页
        if (!cb || typeof cb !== 'object') return null;
        return <CodeBlock key={i} language={cb.language} code={cb.code} />;
      })}
    </div>
  );
}

/**
 * ImageBlock —— 图片块。
 * src 通过 /api/images/<filename> 获取：剥离 path 中的
 * "output/images/" 前缀。图片加载失败（onError）显示占位提示，
 * 禁止出现破图图标。
 */
function ImageBlock({ image }) {
  const [failed, setFailed] = useState(false);
  // path 为空 / 非法 → 渲染占位提示
  const url = image && typeof image.path === 'string' ? toImageUrl(image.path) : '';
  if (!url) return null;
  const description =
    image && typeof image.description === 'string' && image.description.trim() !== ''
      ? image.description
      : '';

  if (failed) {
    return (
      <figure className="notes-image-figure">
        <div className="notes-image-error">图片加载失败（{image.path}）</div>
        {description ? <figcaption>{description}</figcaption> : null}
      </figure>
    );
  }
  return (
    <figure className="notes-image-figure">
      <img
        src={url}
        alt={description || '文档插图'}
        loading="lazy"
        className="notes-image"
        onError={function () {
          // 404 / 403 / 网络失败 → 占位提示，禁止破图
          setFailed(true);
        }}
      />
      {description ? <figcaption>{description}</figcaption> : null}
    </figure>
  );
}

/** 图片容器：多个 ImageBlock，空数组时不渲染 */
function ImageList({ images }) {
  if (!Array.isArray(images) || images.length === 0) return null;
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">插图</h4>
      {images.map(function (img, i) {
        if (!img || typeof img !== 'object') return null;
        return <ImageBlock key={i} image={img} />;
      })}
    </div>
  );
}

/**
 * ExampleBlock —— 示例块，空数组时不渲染。
 */
function ExampleBlock({ examples }) {
  if (!Array.isArray(examples) || examples.length === 0) return null;
  return (
    <div className="mb-4">
      <h4 className="notes-block-title">示例</h4>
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
 * 4. SectionCard —— 展开/折叠（accordion）卡片
 * ============================================================ */

/**
 * 单个 section 卡片。
 * @param {object}   props.section     section 数据（data.json sections[] 元素）
 * @param {boolean}  props.expanded    是否展开（受控：由 App 统一管理，支持搜索批量展开）
 * @param {function} props.onToggle    切换展开/折叠的回调
 */
function SectionCard({ section, expanded, onToggle }) {
  const idx = section.section_index;
  const heading =
    typeof section.raw_heading === 'string' && section.raw_heading.trim() !== ''
      ? section.raw_heading
      : '未命名小节';
  const pageRange =
    Array.isArray(section.page_range) && section.page_range.length === 2
      ? section.page_range
      : null;

  return (
    <section
      id={'section-' + idx}
      className={'notes-card' + (expanded ? ' notes-card-expanded' : '')}
    >
      {/* 卡片头：点击切换展开/折叠（tap 区域足够大，移动端友好） */}
      <button
        type="button"
        className="notes-card-header"
        onClick={onToggle}
        aria-expanded={expanded}
        aria-controls={'section-body-' + idx}
      >
        <span className="notes-card-index">#{idx}</span>
        <span className="notes-card-heading">{heading}</span>
        <span className="notes-card-pages">
          {pageRange ? 'p.' + pageRange[0] + '–' + pageRange[1] : ''}
        </span>
        <span className={'notes-chevron' + (expanded ? ' notes-chevron-open' : '')}>▾</span>
      </button>

      {/* 卡片体：accordion 展开/折叠（CSS max-height 过渡动画） */}
      <div
        id={'section-body-' + idx}
        className={'notes-card-body' + (expanded ? ' notes-card-body-open' : '')}
      >
        <SummaryBlock summary={section.summary} />
        <BulletList bullets={section.bullets} />
        <FormulaList formulas={section.formulas} />
        <CodeList codeBlocks={section.code_blocks} />
        <ImageList images={section.images} />
        <ExampleBlock examples={section.examples} />
      </div>
    </section>
  );
}

/* ============================================================
 * 5. Sidebar + SectionNavItem —— sticky 导航
 * ============================================================ */

/**
 * 侧栏单个导航项。
 * 点击后 smooth-scroll 到对应 section（id=section-{section_index}）。
 * @param {object}   props.section  section 数据
 * @param {function} props.onNavigate 点击导航回调（滚动 + 展开）
 */
function SectionNavItem({ section, onNavigate }) {
  const idx = section.section_index;
  const heading =
    typeof section.raw_heading === 'string' && section.raw_heading.trim() !== ''
      ? section.raw_heading
      : '未命名小节';
  return (
    <a
      href={'#section-' + idx}
      className="notes-nav-item"
      onClick={function (e) {
        // 阻止默认锚点跳转，改用受控 smooth scroll
        e.preventDefault();
        onNavigate(idx);
      }}
    >
      <span className="notes-nav-index">{idx}</span>
      <span className="notes-nav-label">{heading}</span>
    </a>
  );
}

/**
 * 侧栏：sticky 定位的 section 导航列表。
 * 显示全部 section 的 raw_heading（导航项为轻量锚点链接，
 * 不参与懒渲染裁剪）。
 * @param {Array}    props.sections   全量 sections 数据
 * @param {function} props.onNavigate 导航回调（App 中处理滚动 + 展开 + 懒渲染兜底）
 */
function Sidebar({ sections, onNavigate }) {
  return (
    <aside className="notes-sidebar">
      <nav className="notes-sidebar-nav">
        <div className="notes-sidebar-title">目录</div>
        {sections.map(function (s) {
          return <SectionNavItem key={s.section_index} section={s} onNavigate={onNavigate} />;
        })}
      </nav>
    </aside>
  );
}

/* ============================================================
 * 6. SearchBar —— 倒排索引搜索
 * ============================================================ */

/**
 * 搜索栏。
 * - searchReady=false（/api/search 失败或 status.search_ready=false）
 *   → disabled + placeholder "搜索不可用"
 * - 搜索逻辑：tokenizeQuery 分词（与后端一致）→ 查询倒排索引 →
 *   多命中：全部展开 + 滚动至第一个；单命中：展开 + 滚动；
 *   无命中：提示"未找到相关内容"
 * - 禁止 DOM traversal / 遍历 data.json
 *
 * @param {boolean|null} searchReady   搜索可用性：null=检测中，
 *   false=不可用（disabled + "搜索不可用"），true=可用
 * @param {object}   searchIndex      倒排索引 {"token": [section_index, ...]}
 * @param {function} props.onSearch   搜索结果回调（App 处理展开 + 滚动）
 * @param {string}   props.searchMessage 搜索结果提示文案
 * @param {function} props.onQueryChange 输入变化回调（App 清除过期提示）
 */
function SearchBar({ searchReady, searchIndex, onSearch, searchMessage, onQueryChange }) {
  const [query, setQuery] = useState('');

  // 受控输入（直接绑定 value，不涉及"不重渲染 focused input"问题：
  // 输入本身由用户触发，state 更新即时反映用户输入）

  // searchReady=null（索引加载中）→ 显示"加载搜索索引…"而非
  // 误导性的"搜索不可用"；false → 真不可用，disabled
  const checking = searchReady === null;
  const disabled = !searchReady;
  const placeholder = checking
    ? '正在加载搜索索引…'
    : searchReady
      ? '搜索笔记内容…'
      : '搜索不可用';

  function handleSubmit(e) {
    e.preventDefault();
    if (!searchReady || typeof onSearch !== 'function') return;
    // 分词逻辑与后端一致（共享 tokenizeQuery 函数）
    onSearch(query, searchIndex);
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
            // 输入变化 → 清除上一次搜索的过期提示文案
            if (typeof onQueryChange === 'function') onQueryChange();
          }}
          aria-label="搜索笔记"
        />
        <button
          type="submit"
          className="notes-search-button"
          disabled={disabled}
        >
          搜索
        </button>
      </form>
      {/* 搜索结果提示（无命中 / 不可用等） */}
      {searchMessage ? (
        <div className="notes-search-message" role="status">
          {searchMessage}
        </div>
      ) : null}
    </div>
  );
}

/* ============================================================
 * 7. DarkModeToggle —— dark mode 切换
 * ============================================================ */

/**
 * dark mode 切换按钮。
 * 初始化：localStorage.getItem('darkMode')；若为 null →
 * matchMedia('(prefers-color-scheme: dark)')。
 * 切换：写 localStorage + 在根 div 上切换 'dark' class。
 * @param {boolean}  darkMode    当前 dark mode 状态
 * @param {function} onToggle    切换回调
 */
function DarkModeToggle({ darkMode, onToggle }) {
  return (
    <button
      type="button"
      className="notes-dark-toggle"
      onClick={onToggle}
      aria-label={darkMode ? '切换到亮色模式' : '切换到暗色模式'}
      title={darkMode ? '切换到亮色模式' : '切换到暗色模式'}
    >
      {darkMode ? '☀️ 亮色' : '🌙 暗色'}
    </button>
  );
}

/* ============================================================
 * 8. ContentArea —— 内容区（含懒渲染）
 * ============================================================ */

/**
 * 内容区。
 * 懒渲染规则（规范 §八）：
 *   - sections > 20 → 初始渲染前 10 个 + 不可见哨兵 <div ref={sentinelRef}/>
 *     + IntersectionObserver 触发时追加 10 个
 *   - sections ≤ 20 → 全量渲染，不启用 IntersectionObserver
 *
 * @param {Array}    props.sections   全量 sections
 * @param {Set}      props.expandedSet 展开的 section_index 集合
 * @param {function} props.onToggleSection 展开/折叠回调
 * @param {number}   props.revealTick  全量渲染信号（侧栏导航/搜索定位到
 *                尚未懒渲染的 section 时由 App 递增，触发全量展开渲染）
 */
function ContentArea({ sections, expandedSet, onToggleSection, revealTick }) {
  const total = sections.length;
  const lazyEnabled = total > LAZY_RENDER_THRESHOLD;
  const [visibleCount, setVisibleCount] = useState(
    lazyEnabled ? LAZY_INITIAL_COUNT : total
  );
  const sentinelRef = useRef(null);

  // 懒渲染：IntersectionObserver 监听哨兵元素，触发时追加一批
  useEffect(
    function () {
      // sections ≤ 20 → 不启用 observer（全量渲染）
      if (!lazyEnabled) return;
      const sentinelEl = sentinelRef.current;
      if (!sentinelEl) return;
      // 浏览器不支持 IntersectionObserver → 保守降级为全量渲染
      if (typeof IntersectionObserver === 'undefined') {
        setVisibleCount(total);
        return;
      }
      const observer = new IntersectionObserver(
        function (entries) {
          for (const entry of entries) {
            if (entry.isIntersecting) {
              setVisibleCount(function (prev) {
                const next = Math.min(prev + LAZY_BATCH_SIZE, total);
                // 全部渲染完后断开 observer，避免无效观察
                if (next >= total) {
                  observer.disconnect();
                }
                return next;
              });
            }
          }
        },
        { rootMargin: '200px' } // 提前 200px 触发，减少滚动等待
      );
      observer.observe(sentinelEl);
      // 卸载时清理 observer，防止内存泄漏
      return function () {
        observer.disconnect();
      };
    },
    [lazyEnabled, total]
  );

  // revealTick 变化 → 目标 section 尚未渲染，一次性全量渲染兜底
  // （revealTick 仅在确需定位未渲染 section 时由 App 递增）
  useEffect(
    function () {
      if (revealTick > 0) {
        setVisibleCount(total);
      }
    },
    [revealTick, total]
  );

  const visibleSections = sections.slice(0, visibleCount);

  return (
    <main className="notes-content">
      {/* 空数据防御：sections 为空数组时给出明确占位提示，
          避免出现无反馈的空白内容区 */}
      {total === 0 ? (
        <div className="notes-empty-state">笔记内容为空（sections 数量为 0）</div>
      ) : null}
      {visibleSections.map(function (s) {
        return (
          <SectionCard
            key={s.section_index}
            section={s}
            expanded={expandedSet.has(s.section_index)}
            onToggle={function () {
              onToggleSection(s.section_index);
            }}
          />
        );
      })}

      {/* 懒渲染哨兵：不可见，仅在 sections > 20 时存在 */}
      {lazyEnabled && visibleCount < total ? (
        <div ref={sentinelRef} style={{ height: '1px' }} aria-hidden="true" />
      ) : null}
    </main>
  );
}

/* ============================================================
 * 9. ErrorBanner —— /api/data 失败全屏提示
 * ============================================================ */

/**
 * 全屏错误提示：无法加载笔记数据 + 可折叠错误详情 + 重试按钮。
 * 重试 = 重新执行启动流程（status → data），非整页刷新。
 * @param {string}   props.errorMessage 错误详情文本
 * @param {function} props.onRetry      重试回调
 */
function ErrorBanner({ errorMessage, onRetry }) {
  const [showDetail, setShowDetail] = useState(false);
  return (
    <div className="notes-fullscreen-error" role="alert">
      <div className="notes-error-icon">⚠</div>
      <h2 className="notes-error-title">无法加载笔记数据，请确认 server.py 正在运行</h2>
      <p className="notes-error-hint">
        启动命令：<code>python server.py</code>，然后访问
        <code>http://localhost:8080</code>
      </p>
      {/* 可折叠错误详情：默认收起，点击展开 */}
      <button
        type="button"
        className="notes-error-detail-toggle"
        onClick={function () {
          setShowDetail(function (prev) {
            return !prev;
          });
        }}
      >
        {showDetail ? '收起错误详情 ▴' : '展开错误详情 ▾'}
      </button>
      {showDetail ? (
        <pre className="notes-error-detail">{errorMessage || '未知错误'}</pre>
      ) : null}
      <button type="button" className="notes-retry-button" onClick={onRetry}>
        重试
      </button>
    </div>
  );
}

/* ============================================================
 * 10. StatusChecker —— 启动状态检查
 * ============================================================ */

/**
 * SetupPanel —— 数据未生成时的引导表单（data-not-ready 分支）。
 *
 * 功能（对应 server.py 的 /api/upload / /api/config / /api/generate）：
 *   1. 文件选择（.pdf/.pptx）→ POST /api/upload
 *   2. Provider 下拉（openai/anthropic/gemini）+ Model 输入（可选）+
 *      API key 密码框 → 随生成请求一起提交
 *   3. 点击"生成笔记"→ POST /api/generate → 轮询 /api/generate/status
 *      （pipeline 运行中显示日志尾部 + spinner）
 *   4. 成功（exit_code=0 且 data_ready）→ window.location.reload()
 *      重载后走正常 READY 渲染分支
 *
 * 状态：SetupPanel 自持 state（上传状态/表单/生成进度），不提升到
 * App —— 仅 data-not-ready 分支渲染本组件。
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
        <p>正在检查笔记数据状态…</p>
      </div>
    );
  }
  // data_ready=false → 渲染 SetupPanel（上传 + 配置 + 生成）
  return <SetupPanel />;
}

/**
 * SetupPanel —— 上传 + LLM 配置 + 一键生成（data-not-ready 视图）。
 *
 * 三个子步骤合一表单：
 *   1. 选择 .pdf/.pptx 文件 → 上传到 input/（POST /api/upload）
 *   2. 选 provider / 填 model（可选）/ 填 API key
 *   3. "生成笔记" → POST /api/generate（携带表单配置）→ 轮询
 *      /api/generate/status（1.5s 间隔）→ exit_code=0 且
 *      data_ready=true → window.location.reload() 进入笔记视图
 *
 * 错误处理：上传/生成请求失败显示错误行；pipeline 失败（exit_code
 * 非 0）显示失败提示 + 日志尾部，用户可修正后重试。
 * mount 时 GET /api/config 回显已保存配置（has_key 时不要求重填 key）。
 */
function SetupPanel() {
  // ── 表单 state ──
  const [fileName, setFileName] = useState('');
  const [provider, setProvider] = useState('');
  const [model, setModel] = useState('');
  const [apiKey, setApiKey] = useState('');
  // 已保存配置回显（server 端 /api/config）
  const [savedHasKey, setSavedHasKey] = useState(false);
  const [savedProvider, setSavedProvider] = useState('');
  // 上传/生成状态机：'' idle | 'uploading' | 'generating' | 'success' | 'failed'
  const [action, setAction] = useState('');
  const [message, setMessage] = useState('');
  const [logTail, setLogTail] = useState([]);

  // mount：GET /api/config 回显（失败静默 —— 首次使用时无保存配置属正常）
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
        /* 静默：/api/config 失败不阻塞表单使用 */
      });
  }, []);

  /** 手动查看生成进度（点击"查看进度"按钮触发，非自动轮询） */
  function checkProgress() {
    fetchJson('/api/generate/status')
      .then(function (status) {
        if (!status || typeof status !== 'object') return;
        if (Array.isArray(status.log_tail)) setLogTail(status.log_tail);
        if (status.running === true) {
          setMessage('生成仍在进行中… 可再次点击"查看进度"或稍后刷新页面。');
          return;
        }
        if (status.exit_code === 0 && status.data_ready === true) {
          setAction('success');
          setMessage('生成完成，点击下方"刷新"查看笔记。');
        } else if (status.exit_code != null) {
          setAction('failed');
          setMessage(
            '生成失败（exit_code=' +
              status.exit_code +
              '）。请检查 API key / 文件后重试。' +
              ' 2=provider 非法 / 3=API key 缺失 / 5=全部 chunk 失败。'
          );
        }
      })
      .catch(function (progressError) {
        setMessage('[进度查询失败] ' + (progressError.message || String(progressError)));
      });
  }

  /** 表单校验 + 上传文件 + 启动生成 */
  async function handleGenerate() {
    setMessage('');
    setLogTail([]);
    if (!fileName) {
      setMessage('请先选择 .pdf 或 .pptx 文件');
      setAction('failed');
      return;
    }
    if (!provider) {
      setMessage('请选择 LLM provider');
      setAction('failed');
      return;
    }
    // key 已在 server 保存（savedHasKey）时允许留空
    if (!apiKey && !savedHasKey) {
      setMessage('请填写 API key');
      setAction('failed');
      return;
    }

    // ── 步骤 1：上传文件 ──
    setAction('uploading');
    setMessage('正在上传 ' + fileName + ' …');
    try {
      const fileInput = document.getElementById('setup-file-input');
      const file = fileInput && fileInput.files ? fileInput.files[0] : null;
      if (file) {
        const form = new FormData();
        form.append('file', file);
        const resp = await fetch('/api/upload', { method: 'POST', body: form });
        const result = await resp.json().catch(function () {
          return {};
        });
        if (!resp.ok) {
          throw new Error(result && result.error ? result.error : '上传失败 HTTP ' + resp.status);
        }
      }
    } catch (uploadError) {
      setAction('failed');
      setMessage('[上传失败] ' + (uploadError.message || String(uploadError)));
      return;
    }

    // ── 步骤 2：启动生成 ──
    setAction('generating');
    setMessage('正在启动流水线…');
    try {
      const body = { provider: provider, model: model };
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
        throw new Error(result && result.error ? result.error : '启动失败 HTTP ' + resp.status);
      }
      // 启动成功 → 提示用户手动查看进度（禁止前端自动轮询）
      setMessage('流水线已启动。点击"查看进度"按钮检查状态，完成后用"刷新"查看笔记。');
    } catch (generateError) {
      setAction('failed');
      setMessage('[启动失败] ' + (generateError.message || String(generateError)));
    }
  }

  const busy = action === 'uploading' || action === 'generating';
  // provider 占位提示（未选择时）
  const defaultModelHint = SETUP_PROVIDERS.find(function (p) {
    return p.value === provider;
  });
  // 用户已填 model 时显示已填值，未填时 placeholder 显示默认模型
  const modelPlaceholder = defaultModelHint
    ? '默认 ' + defaultModelHint.defaultModel
    : '先选择 provider';

  return (
    <div className="notes-setup-wrap">
      <div className="notes-setup-card">
        <div className="notes-setup-icon">📚</div>
        {/* §八 规范文案：data_ready=false 时提示先运行 python main.py */}
        <h2 className="notes-setup-title">数据尚未生成，请先运行 python main.py</h2>
        <p className="notes-setup-hint">
          或在下方表单直接上传文件、选择 LLM 并生成（等价于运行
          <code>python main.py</code>）。命令行方式：上传 PDF/PPTX 到
          <code>input/</code> → 配置 <code>.env</code> →
          <code>python main.py</code> → <code>python server.py</code>。
        </p>

        {/* ── 1. 文件选择 ── */}
        <label className="notes-setup-file-label" htmlFor="setup-file-input">
          <span className="notes-setup-step">1</span>
          选择文件（.pdf / .pptx）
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

        {/* ── 2. Provider 选择 ── */}
        <label className="notes-setup-file-label" htmlFor="setup-provider-select">
          <span className="notes-setup-step">2</span>
          选择 LLM 服务商
        </label>
        <select
          id="setup-provider-select"
          className="notes-setup-select"
          value={provider}
          disabled={busy}
          onChange={function (e) {
            setProvider(e.target.value);
            if (savedHasKey && e.target.value === savedProvider) {
              // 切回已保存 key 的 provider → 不要求重填
            } else {
              setSavedHasKey(false);
            }
            setMessage('');
          }}
        >
          <option value="">— 请选择 —</option>
          {SETUP_PROVIDERS.map(function (p) {
            return (
              <option key={p.value} value={p.value}>
                {p.label}
              </option>
            );
          })}
        </select>

        {/* ── 3. Model（可选）+ API key ── */}
        <label className="notes-setup-file-label" htmlFor="setup-model-input">
          <span className="notes-setup-step">3</span>
          模型（可选）与 API key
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
          placeholder={savedHasKey ? '已保存（留空沿用）' : 'API key（仅保存在本机内存）'}
          value={apiKey}
          disabled={busy}
          autoComplete="new-password"
          onChange={function (e) {
            setApiKey(e.target.value);
          }}
        />

        {/* ── 生成 / 进度 / 刷新按钮（§八：刷新 = window.location.reload 全页刷新）── */}
        <button
          type="button"
          className="notes-setup-generate-button"
          disabled={busy}
          onClick={function () {
            handleGenerate().catch(function (uncaught) {
              setAction('failed');
              setMessage('[内部错误] ' + (uncaught && uncaught.message ? uncaught.message : String(uncaught)));
            });
          }}
        >
          {busy ? '生成中…' : '生成笔记'}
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
            查看进度
          </button>
        ) : null}
        <button
          type="button"
          className="notes-setup-secondary-button"
          onClick={function () {
            // §八 规范：刷新按钮直接 window.location.reload()，
            // 不在 React state 中维护刷新逻辑，直接全页刷新
            window.location.reload();
          }}
        >
          刷新
        </button>

        {/* ── 状态提示 / 日志 ── */}
        {message ? (
          <p className={'notes-setup-message' + (action === 'failed' ? ' is-error' : '')}>
            {message}
          </p>
        ) : null}
        {busy ? <div className="notes-spinner" aria-hidden="true" /> : null}
        {logTail.length > 0 ? (
          <pre className="notes-setup-log">{logTail.slice(-15).join('\n')}</pre>
        ) : null}

        <p className="notes-setup-privacy">
          🔒 API key 仅保存在本机 server 进程内存，不会写盘、不会回传浏览器。
        </p>
      </div>
    </div>
  );
}

/* ============================================================
 * 11. App —— 根组件（全局 state 管理）
 * ============================================================ */

/** 启动阶段状态机 */
const PHASE = {
  LOADING_STATUS: 'loading-status', // 正在请求 /api/status
  DATA_NOT_READY: 'data-not-ready', // data_ready=false
  LOADING_DATA: 'loading-data', // 正在请求 /api/data
  ERROR: 'error', // /api/data 失败（全屏 ErrorBanner）
  READY: 'ready', // 数据加载成功，正常渲染
};

/**
 * App 根组件。
 * 全局 state：
 *   - phase            启动阶段状态机
 *   - data             data.json 数据
 *   - searchIndex      倒排索引（search_index.json）
 *   - searchAvailable  搜索可用性（status.search_ready && /api/search 成功）
 *   - darkMode         dark mode 布尔状态
 *   - expandedSet      展开的 section_index 集合（Set）
 *   - dataError        /api/data 错误详情
 *   - searchMessage    搜索结果提示
 *
 * 启动流程（规范 §八）：
 *   App mount → GET /api/status（仅一次，无 polling）
 *     data_ready=false → "数据尚未生成，请先运行 python main.py" + 刷新按钮
 *     data_ready=true  → GET /api/data → 渲染内容
 *   /api/data 失败  → 全屏 "无法加载笔记数据…" + 错误详情 + 重试
 *   /api/search 失败 → 搜索静默禁用，浏览正常
 */
function App() {
  // ── 全局 state ──────────────────────────────────────────────
  const [phase, setPhase] = useState(PHASE.LOADING_STATUS);
  const [data, setData] = useState(null);
  const [searchIndex, setSearchIndex] = useState(null);
  // null = 索引检测中（"正在加载搜索索引…"），false = 确认不可用
  const [searchAvailable, setSearchAvailable] = useState(null);
  const [darkMode, setDarkMode] = useState(function () {
    // 初始化：localStorage 优先；null → 系统偏好 prefers-color-scheme
    const stored = safeGetLocalStorage(DARK_MODE_STORAGE_KEY);
    if (stored !== null) {
      return stored === 'true';
    }
    try {
      return window.matchMedia('(prefers-color-scheme: dark)').matches;
    } catch (e) {
      // matchMedia 不可用（极端环境）→ 默认亮色
      return false;
    }
  });
  const [expandedSet, setExpandedSet] = useState(function () {
    return new Set();
  });
  const [dataError, setDataError] = useState('');
  const [searchMessage, setSearchMessage] = useState('');
  // 全量渲染信号：定位到尚未懒渲染的 section 时递增（配合
  // ContentArea 的 revealTick effect 一次性渲染全部 sections）
  const [revealTick, setRevealTick] = useState(0);

  // ── 启动流程：加载 status + data + search ──────────────────

  /**
   * 执行完整启动加载流程（mount 时执行一次，ErrorBanner 重试时复用）。
   * 内部所有 fetch 均有错误处理，禁止 unhandled rejection。
   */
  const bootstrap = useCallback(
    async function () {
      setPhase(PHASE.LOADING_STATUS);
      setSearchMessage('');

      // ── 步骤 1：GET /api/status（仅一次，禁止 polling）──
      let status;
      try {
        status = await fetchJson('/api/status');
      } catch (statusError) {
        // /api/status 失败（server.py 未运行）→ 走 /api/data 同款全屏错误，
        // 错误详情标注来源为 /api/status
        setDataError('[GET /api/status] ' + statusError.message);
        setPhase(PHASE.ERROR);
        return;
      }
      // 防御：status 响应形状校验
      if (!status || typeof status !== 'object') {
        setDataError('[GET /api/status] 响应格式非法（非 JSON 对象）');
        setPhase(PHASE.ERROR);
        return;
      }

      // ── data_ready=false → 提示先运行 python main.py ──
      if (status.data_ready !== true) {
        setPhase(PHASE.DATA_NOT_READY);
        return;
      }

      // ── 步骤 2：data_ready=true → GET /api/data ──
      setPhase(PHASE.LOADING_DATA);
      try {
        const fetchedData = await fetchJson('/api/data');
        if (!isValidData(fetchedData)) {
          throw new Error('data.json 结构校验失败（缺少 sections 数组或字段形状非法）');
        }
        setData(fetchedData);
      } catch (dataError2) {
        // /api/data 失败 → 全屏提示 + 错误详情 + 重试按钮
        setDataError('[GET /api/data] ' + dataError2.message);
        setPhase(PHASE.ERROR);
        return;
      }

      setPhase(PHASE.READY);

      // ── 步骤 3：GET /api/search（失败 → 静默禁用，浏览正常）──
      // status.search_ready=false 或 fetch 失败均禁用搜索。
      // 所有分支都会把 searchAvailable 从 null（检测中）收敛为
      // true/false，避免搜索框停留在"正在加载搜索索引…"状态
      if (status.search_ready === true) {
        try {
          const idx = await fetchJson('/api/search');
          if (idx && typeof idx === 'object' && !Array.isArray(idx)) {
            setSearchIndex(idx);
            setSearchAvailable(true);
          } else {
            // 倒排索引形状非法 → 按搜索失败处理（静默禁用）
            setSearchAvailable(false);
          }
        } catch (searchError) {
          // /api/search 失败 → 搜索静默禁用，不显示错误横幅
          setSearchAvailable(false);
        }
      } else {
        // status.search_ready=false → 直接确认不可用（不再显示检测中）
        setSearchAvailable(false);
      }
    },
    []
  );

  // mount 时执行一次启动流程（依赖数组为空 → 无 polling）
  useEffect(
    function () {
      // async 函数内的所有异常均已被捕获；此处的 catch 为最终防线
      bootstrap().catch(function (uncaught) {
        setDataError('[bootstrap] ' + (uncaught && uncaught.message ? uncaught.message : String(uncaught)));
        setPhase(PHASE.ERROR);
      });
    },
    [bootstrap]
  );

  // ── dark mode：同步 localStorage + 根节点 class ────────────
  // useLayoutEffect（绘制前执行）：避免深色偏好用户首帧白屏闪烁
  useLayoutEffect(
    function () {
      // 状态写入 localStorage（'true'/'false'）
      safeSetLocalStorage(DARK_MODE_STORAGE_KEY, darkMode ? 'true' : 'false');
      // 在 <html>（documentElement）上切换 'dark' class：
      // 若只挂在 #root div 上，body 背景与全局滚动条样式
      // （位于 #root 之外，引用 :root 变量）在深色模式下仍为浅色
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

  // ── 交互处理函数 ────────────────────────────────────────────

  /** 切换 dark mode（DarkModeToggle 回调） */
  function handleToggleDarkMode() {
    setDarkMode(function (prev) {
      return !prev;
    });
  }

  /** 切换单个 section 展开/折叠（SectionCard 回调） */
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
   * 定位到目标 section：若其尚未懒渲染 → 先触发全量渲染，
   * 再等两帧后 smooth scroll（等待 React 渲染提交完成）。
   * @param {number} sectionIndex 目标 section_index
   */
  function scrollToSection(sectionIndex) {
    // 目标 section 尚未渲染 → 递增 revealTick 触发全量渲染
    const lazyEnabled =
      data && Array.isArray(data.sections) && data.sections.length > LAZY_RENDER_THRESHOLD;
    if (lazyEnabled) {
      const renderedNow =
        revealTick > 0
          ? data.sections.length
          : Math.min(LAZY_INITIAL_COUNT, data.sections.length);
      if (sectionIndex >= renderedNow) {
        setRevealTick(function (prev) {
          return prev + 1;
        });
        // 全量渲染需要两帧（state 更新 → React 提交 DOM）
        requestAnimationFrame(function () {
          requestAnimationFrame(function () {
            const el = document.getElementById('section-' + sectionIndex);
            if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
          });
        });
        return;
      }
    }
    // 已渲染：延迟一帧（等待展开状态渲染）后滚动
    requestAnimationFrame(function () {
      const el = document.getElementById('section-' + sectionIndex);
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  }

  /**
   * 侧栏导航：展开目标 section + smooth scroll 到
   * id=section-{section_index}（未渲染时先全量渲染）。
   */
  function handleNavigate(sectionIndex) {
    // 展开目标 section（导航到折叠 section 时自动展开）
    setExpandedSet(function (prev) {
      if (prev.has(sectionIndex)) return prev; // 已展开，无需新 Set
      const next = new Set(prev);
      next.add(sectionIndex);
      return next;
    });
    scrollToSection(sectionIndex);
  }

  /**
   * 搜索处理（SearchBar 回调）。
   * 流程：
   *   1. tokenizeQuery 分词（与后端相同逻辑）
   *   2. 逐 token 查询倒排索引，命中列表求并集（union），
   *      再按 token 全部出现（交集）优先排序：
   *      本 MVP 实现 = 计算每个 section 命中的 token 数，
   *      命中越多排序越前（既是 union 也是带权交集）
   *   3. 多命中 → 全部展开 + 滚动至第一个；单命中 → 展开 + 滚动；
   *      无命中 → "未找到相关内容"
   *   4. 无 token（纯空白查询）→ 清除提示
   * @param {string} query 用户原始查询
   * @param {object} index 倒排索引 {"token": [section_index,...]}
   */
  /** 输入框内容变化（SearchBar 回调）：清除过期的搜索提示文案 */
  function handleSearchQueryChange() {
    setSearchMessage('');
  }

  function handleSearch(query, index) {
    // 索引缺失 → 视为搜索不可用（防御，正常流程不会走到）
    if (!index || typeof index !== 'object') {
      setSearchMessage('搜索不可用');
      return;
    }
    // 与后端一致的共享分词逻辑
    const tokens = tokenizeQuery(query);
    if (tokens.length === 0) {
      // 空查询 → 清除提示
      setSearchMessage('');
      return;
    }

    // 统计每个 section 命中的 token 数（union of hit lists，
    // 命中数即 token 命中权重，用于排序）
    const hitCounts = new Map(); // section_index -> 命中 token 数
    for (const token of tokens) {
      const sectionList = index[token];
      if (!Array.isArray(sectionList)) continue; // token 不在索引中
      for (const si of sectionList) {
        if (typeof si !== 'number') continue; // 防御脏数据
        hitCounts.set(si, (hitCounts.get(si) || 0) + 1);
      }
    }

    if (hitCounts.size === 0) {
      // 无命中
      setSearchMessage('未找到相关内容');
      return;
    }

    // 排序：命中 token 数降序（多 token 全命中的交集结果排最前），
    // section_index 升序保证 deterministic 排序
    const sortedHits = Array.from(hitCounts.entries()).sort(function (a, b) {
      if (b[1] !== a[1]) return b[1] - a[1];
      return a[0] - b[0];
    });
    const hitIndices = sortedHits.map(function (entry) {
      return entry[0];
    });

    // 命中的 section 全部展开
    setExpandedSet(function (prev) {
      const next = new Set(prev);
      for (const si of hitIndices) {
        next.add(si);
      }
      return next;
    });

    // 提示文案：多命中显示数量，单/多命中均滚动至第一个
    if (hitIndices.length === 1) {
      setSearchMessage('找到 1 个相关小节');
    } else {
      setSearchMessage('找到 ' + hitIndices.length + ' 个相关小节');
    }

    // 滚动到第一个命中结果（未渲染时先全量渲染，见 scrollToSection）
    const first = hitIndices[0];
    scrollToSection(first);
  }

  // ── 渲染分支 ────────────────────────────────────────────────

  // 分支 1/2：启动中 / 数据未生成（StatusChecker 占位视图）
  if (phase === PHASE.LOADING_STATUS || phase === PHASE.DATA_NOT_READY) {
    return (
      <div className={'notes-root' + (darkMode ? ' dark' : '')}>
        <StatusChecker phase={phase} />
      </div>
    );
  }

  // 分支 3：/api/data 失败（ErrorBanner 全屏 + 可重试）
  if (phase === PHASE.ERROR) {
    return (
      <div className={'notes-root' + (darkMode ? ' dark' : '')}>
        <ErrorBanner
          errorMessage={dataError}
          onRetry={function () {
            // 重试 = 重新执行启动流程（fetch 全部重来）
            bootstrap().catch(function (uncaught) {
              setDataError('[bootstrap] ' + (uncaught && uncaught.message ? uncaught.message : String(uncaught)));
              setPhase(PHASE.ERROR);
            });
          }}
        />
      </div>
    );
  }

  // 分支 4：正在加载 data（data_ready 后短暂过渡态）
  if (phase === PHASE.LOADING_DATA) {
    return (
      <div className={'notes-root' + (darkMode ? ' dark' : '')}>
        <div className="notes-fullscreen-status">
          <div className="notes-spinner" aria-hidden="true" />
          <p>正在加载笔记数据…</p>
        </div>
      </div>
    );
  }

  // 分支 5：READY —— 正常渲染（侧栏 + 内容 + 搜索 + dark mode 切换）
  // data 为 null 的防御（理论不可达，防止空白页崩溃）
  if (!data || !Array.isArray(data.sections)) {
    return (
      <div className={'notes-root' + (darkMode ? ' dark' : '')}>
        <ErrorBanner
          errorMessage="内部错误：data 状态异常（sections 缺失）"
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
    typeof data.title === 'string' && data.title.trim() !== '' ? data.title : '学习笔记';

  // 侧栏导航显示全部 section（导航项是轻量锚点链接，
  // 不参与懒渲染；点击未渲染的 section 时 App 处理滚动兜底）

  return (
    <div className={'notes-root' + (darkMode ? ' dark' : '')}>
      {/* 顶栏：文档标题 + dark mode 切换 + 搜索栏 */}
      <header className="notes-topbar">
        <div className="notes-topbar-title">
          <h1 className="notes-doc-title">{documentTitle}</h1>
          <span className="notes-doc-meta">
            共 {data.total_sections != null ? data.total_sections : sections.length} 个小节
          </span>
        </div>
        <DarkModeToggle darkMode={darkMode} onToggle={handleToggleDarkMode} />
      </header>

      <div className="notes-searchbar-wrap">
        <SearchBar
          searchReady={searchAvailable}
          searchIndex={searchIndex}
          onSearch={handleSearch}
          searchMessage={searchMessage}
          onQueryChange={handleSearchQueryChange}
        />
      </div>

      {/* 主体：sticky 侧栏 + 内容区 */}
      <div className="notes-layout">
        <Sidebar sections={sections} onNavigate={handleNavigate} />
        <ContentArea
          sections={sections}
          expandedSet={expandedSet}
          onToggleSection={handleToggleSection}
          revealTick={revealTick}
        />
      </div>
    </div>
  );
}

/* ============================================================
 * 12. 挂载入口
 * ============================================================ */

/**
 * 入口：挂载 App 到 #root。
 * 所有渲染异常由最终防线捕获，保证不出现空白页无提示崩溃。
 */
(function mountApp() {
  const container = document.getElementById('root');
  if (!container) {
    // #root 缺失（index.html 被破坏）→ 用原生 DOM 输出提示
    document.body.innerHTML =
      '<div style="padding:24px;font-family:sans-serif;">' +
      '<strong>应用挂载失败：找不到 #root 元素</strong></div>';
    return;
  }
  try {
    const root = createRoot(container);
    root.render(<App />);
  } catch (renderError) {
    // React 渲染层异常（极端情况）→ 原生 DOM 提示，禁止空白页
    container.innerHTML =
      '<div style="padding:24px;font-family:sans-serif;">' +
      '<strong>应用渲染失败：</strong>' +
      String(renderError && renderError.message ? renderError.message : renderError) +
      '</div>';
  }
})();
