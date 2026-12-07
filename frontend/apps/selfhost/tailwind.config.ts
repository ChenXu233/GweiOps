import type { Config } from 'tailwindcss'

/**
 * 颜色令牌全部走 CSS 变量(见 assets/css/main.css),组件只写语义名。
 * 形如 rgb(var(--x) / <alpha-value>) 才能用 bg-panel/70 这类透明度修饰符。
 */
export default <Partial<Config>>{
  darkMode: ['class'],
  // Nuxt 4 把页面源码收进 app/;路径要从仓库里实际的物理位置写,
  // 因为 Tailwind 的 content 是相对本文件解析的,不跟着 srcDir 走。
  content: [
    './app.vue',
    './app/**/*.{vue,ts}',
    '../../packages/core/{components,composables}/**/*.{vue,ts}',
  ],
  theme: {
    extend: {
      colors: {
        paper: 'rgb(var(--paper) / <alpha-value>)',
        panel: {
          DEFAULT: 'rgb(var(--panel) / <alpha-value>)',
          2: 'rgb(var(--panel-2) / <alpha-value>)',
        },
        well: 'rgb(var(--well) / <alpha-value>)',
        sunken: 'rgb(var(--sunken) / <alpha-value>)',
        solid: 'rgb(var(--solid) / <alpha-value>)',
        'solid-ink': 'rgb(var(--solid-ink) / <alpha-value>)',
        // 主操作色:晨里是品牌色,纸里是墨色,暗里是浅色。组件只认 action。
        action: {
          DEFAULT: 'rgb(var(--action) / <alpha-value>)',
          ink: 'rgb(var(--action-ink) / <alpha-value>)',
          hover: 'rgb(var(--action-hover) / <alpha-value>)',
        },
        ink: {
          DEFAULT: 'rgb(var(--ink) / <alpha-value>)',
          soft: 'rgb(var(--ink-soft) / <alpha-value>)',
          faint: 'rgb(var(--ink-faint) / <alpha-value>)',
        },
        // line = 控件的边(输入框、按钮);divider = 面内的分隔线,更淡一档
        line: {
          DEFAULT: 'rgb(var(--line) / <alpha-value>)',
          soft: 'rgb(var(--line-soft) / <alpha-value>)',
          strong: 'rgb(var(--line-strong) / <alpha-value>)',
        },
        divider: 'rgb(var(--divider) / <alpha-value>)',
        brand: 'rgb(var(--brand) / <alpha-value>)',
        lime: {
          DEFAULT: 'rgb(var(--lime) / <alpha-value>)',
          ink: 'rgb(var(--lime-ink) / <alpha-value>)',
        },
        amber: 'rgb(var(--amber) / <alpha-value>)',
        coral: 'rgb(var(--coral) / <alpha-value>)',
        ok: 'rgb(var(--ok) / <alpha-value>)',
      },
      fontFamily: {
        sans: [
          'Inter',
          'Gwei Sans SC',
          'system-ui',
          '-apple-system',
          'Segoe UI Variable Text',
          'Segoe UI',
          'PingFang SC',
          'HarmonyOS Sans SC',
          'Microsoft YaHei UI',
          'Noto Sans SC',
          'sans-serif',
        ],
        mono: [
          'JetBrains Mono',
          // 等宽字体没有汉字,中文标签(系统态势/工作区)继续落到中文字体上,
          // 不放进来的话这些字会掉回系统字体,和正文不是一套
          'Gwei Sans SC',
          'Cascadia Code',
          'SFMono-Regular',
          'SF Mono',
          'ui-monospace',
          'Menlo',
          'Consolas',
          'monospace',
        ],
      },
      letterSpacing: { tightest: '-0.035em' },
      // 描边与分隔线一律走 --hairline(1x 屏 1px,2x 屏 0.5px)。写死 1px 在高分屏上
      // 就是两个物理像素。兜底值不能省:--hairline 取不到时 calc() 整体失效,
      // 描边会退回 medium(3px),比不写还粗。
      borderWidth: { DEFAULT: 'var(--hairline, 1px)' },
      borderRadius: {
        // 收敛的节奏:外壳 16 / 分区 12 / 小块 12 / 控件 10。
        // 原来 24/18/16/14 太圆,和胶囊按钮叠在一起像一堆药丸,读不出主次。
        panel: '16px',
        card: '12px',
        tile: '12px',
        control: '10px',
      },
      boxShadow: {
        panel: 'var(--shadow-1)',
        raised: 'var(--shadow-2)',
        float: 'var(--shadow-3)',
        pop: 'var(--shadow-pop)',
      },
      transitionDuration: { 150: '150ms', 220: '220ms', 380: '380ms' },
      keyframes: {
        rise: { '0%': { opacity: '0', transform: 'translateY(6px)' }, '100%': { opacity: '1', transform: 'translateY(0)' } },
        fade: { '0%': { opacity: '0' }, '100%': { opacity: '1' } },
        slide: { '0%': { opacity: '0', transform: 'translateX(24px)' }, '100%': { opacity: '1', transform: 'translateX(0)' } },
        'slide-in': { '0%': { opacity: '0', transform: 'translateX(-12px)' }, '100%': { opacity: '1', transform: 'translateX(0)' } },
        shimmer: {
          '0%': { backgroundPosition: '-180% 0' },
          '100%': { backgroundPosition: '180% 0' },
        },
      },
      animation: {
        rise: 'rise .32s cubic-bezier(.22,.68,0,1) both',
        fade: 'fade .2s ease both',
        slide: 'slide .28s cubic-bezier(.22,.68,0,1) both',
        'slide-in': 'slide-in .26s cubic-bezier(.22,.68,0,1) both',
        shimmer: 'shimmer 1.6s linear infinite',
      },
    },
  },
  plugins: [],
}