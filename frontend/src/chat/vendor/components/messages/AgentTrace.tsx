import { useTranslate } from '../../i18n/index.js'
import type {
  AgentTracePart,
  ReplyBlock,
  ToolCallPart,
  ToolResultPart,
} from '../../services/chat/types.js'
import styles from './AgentTrace.module.css'

/**
 * RDH 扩展：把 agent 的执行轨迹显示出来。
 *
 * 官方聊天界面只渲染正文与思考；RDH 的助手会调用本地工具，用户必须能看见
 * "它查了什么、拿到什么、失败在哪里"。这里按消息块的原始顺序渲染步骤、待办
 * 与工具卡片，正文仍由官方 Markdown 渲染器负责。
 */
const isTrace = (block: ReplyBlock): block is AgentTracePart =>
  block.type === 'rdh_step' ||
  block.type === 'tool_use' ||
  block.type === 'tool_result' ||
  block.type === 'rdh_todos' ||
  block.type === 'rdh_notice'

const asText = (value: unknown): string => {
  if (typeof value === 'string') {
    return value
  }
  try {
    return JSON.stringify(value, null, 2) ?? ''
  } catch {
    return String(value)
  }
}

const statusLabel = (status: string): string =>
  status === 'completed' ? '已完成' : status === 'in_progress' ? '进行中' : '待处理'

const ToolCard = ({
  call,
  result,
  running,
}: {
  call: ToolCallPart
  result?: ToolResultPart
  running: boolean
}) => {
  const state = result ? (result.ok ? 'ok' : 'failed') : running ? 'running' : 'pending'
  return (
    <details className={styles.tool} data-state={state}>
      <summary className={styles.toolHead}>
        <span className={styles.dot} aria-hidden />
        <span className={styles.toolName}>{call.name}</span>
        <span className={styles.toolStatus}>
          {result ? (result.ok ? '完成' : '失败') : running ? '执行中…' : '等待结果'}
        </span>
      </summary>
      <div className={styles.toolBody}>
        <div className={styles.label}>参数</div>
        <pre className={styles.code}>{asText(call.input)}</pre>
        {result ? (
          <>
            <div className={styles.label}>结果</div>
            <pre className={styles.code} data-failed={result.ok ? undefined : 'true'}>
              {result.summary || '（无摘要）'}
            </pre>
          </>
        ) : null}
      </div>
    </details>
  )
}

export const AgentTrace = ({
  blocks,
  streaming,
}: {
  blocks: ReplyBlock[]
  streaming: boolean
}) => {
  const t = useTranslate()
  const trace = blocks.filter(isTrace)
  if (trace.length === 0) {
    return null
  }
  const results = new Map<string, ToolResultPart>()
  for (const block of trace) {
    if (block.type === 'tool_result') {
      results.set(block.toolUseId, block)
    }
  }
  let latestTodos: { text: string; status: string }[] = []

  return (
    <section className={styles.trace} aria-label="Agent 执行轨迹">
      {trace.map((block, index) => {
        if (block.type === 'rdh_step') {
          return (
            <div key={`step-${index}`} className={styles.step}>
              <span>{t('thinkingSwitch') === '深度思考' ? '步骤' : 'Step'} {block.step}</span>
              {block.maxSteps > 0 ? <span className={styles.stepOf}>/ {block.maxSteps}</span> : null}
            </div>
          )
        }
        if (block.type === 'rdh_todos') {
          latestTodos = block.items
          return null
        }
        if (block.type === 'tool_use') {
          const result = results.get(block.id)
          const last = index === trace.length - 1
          return (
            <ToolCard
              key={`call-${block.id}-${index}`}
              call={block}
              result={result}
              running={streaming && last}
            />
          )
        }
        if (block.type === 'tool_result') {
          // 结果已经挂在对应的调用卡片里；找不到调用的孤立结果仍要显示，避免信息丢失。
          const hasCall = trace.some(
            (item) => item.type === 'tool_use' && item.id === block.toolUseId
          )
          if (hasCall) {
            return null
          }
          return (
            <div key={`result-${block.toolUseId}-${index}`} className={styles.orphan}>
              {block.name}：{block.summary || '（无摘要）'}
            </div>
          )
        }
        return (
          <div key={`notice-${index}`} className={styles.notice} data-level={block.level}>
            {block.text}
          </div>
        )
      })}
      {latestTodos.length > 0 ? (
        <ol className={styles.todos}>
          {latestTodos.map((item, index) => (
            <li key={`todo-${index}`} data-status={item.status}>
              <span className={styles.todoBox} aria-hidden>
                {item.status === 'completed' ? '✓' : item.status === 'in_progress' ? '▸' : ''}
              </span>
              <span>{item.text}</span>
              <span className={styles.todoStatus}>{statusLabel(item.status)}</span>
            </li>
          ))}
        </ol>
      ) : null}
    </section>
  )
}
