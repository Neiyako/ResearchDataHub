import { createRoot, type Root } from 'react-dom/client'
import { App } from './app/App.js'
import { setupTheme } from './app/theme.js'
import { ensureKatex } from './services/markdown/katex.js'
import './app/theme.css'
import './app/global.css'

let root: Root | null = null

/**
 * RDH 适配：不再自动挂载到 `#root`。由 Vue 的 AI 助手页面在 onMounted 时调用，
 * 由 React 负责官方聊天界面，Vue 负责外层导航与路由。
 */
export const mountChat = (element: HTMLElement): void => {
  ensureKatex()
  setupTheme()
  if (root) {
    root.unmount()
  }
  root = createRoot(element)
  root.render(<App />)
}

export const unmountChat = (): void => {
  root?.unmount()
  root = null
}
