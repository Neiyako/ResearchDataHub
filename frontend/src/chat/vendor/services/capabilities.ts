import { create } from 'zustand'

/**
 * RDH 适配：从后端读取 Provider 能力表，据此开关界面功能。
 *
 * 规则（见 docs/architecture/AI_PROVIDER_ARCHITECTURE.md）：
 * - `SUPPORTED` 才显示对应控件；
 * - `UNSUPPORTED` / `UNKNOWN` / `NOT_CONFIGURED` 一律不显示，绝不能把 UNKNOWN
 *   当成可用（否则会给模型发不兼容参数，普通对话也会失败）。
 */
export type CapabilityState = 'SUPPORTED' | 'UNSUPPORTED' | 'UNKNOWN' | 'NOT_CONFIGURED'

export type CapabilityName =
  | 'streaming'
  | 'tool_calling'
  | 'reasoning'
  | 'vision'
  | 'file_upload'
  | 'web_search'
  | 'citation'
  | 'speech'
  | 'structured_output'

export type ProviderSummary = {
  provider_id: string
  label: string
  protocol: string
  default_model: string
  has_secret?: boolean
}

type CapabilitiesState = {
  loaded: boolean
  configured: boolean
  error: string | null
  provider: ProviderSummary | null
  states: Partial<Record<CapabilityName, CapabilityState>>
  tools: string[]
}

export const useCapabilities = create<CapabilitiesState>(() => ({
  loaded: false,
  configured: false,
  error: null,
  provider: null,
  states: {},
  tools: [],
}))

const STATUS_URL = '/api/ai/chat/v1/status'

/** 读取后端能力表；失败时保留上一次结果，只记录原因。 */
export const loadCapabilities = async (): Promise<void> => {
  try {
    const response = await fetch(STATUS_URL, { credentials: 'same-origin' })
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`)
    }
    const body = (await response.json()) as {
      configured?: boolean
      provider?: ProviderSummary | null
      capabilities?: Record<string, CapabilityState>
      tools?: string[]
    }
    useCapabilities.setState({
      loaded: true,
      configured: Boolean(body.configured),
      error: null,
      provider: body.provider ?? null,
      states: (body.capabilities ?? {}) as CapabilitiesState['states'],
      tools: body.tools ?? [],
    })
  } catch (error) {
    useCapabilities.setState({
      loaded: true,
      error: error instanceof Error ? error.message : String(error),
    })
  }
}

/** 组件里用：某一项能力是否确定可用。 */
export const capabilitySupported = (name: CapabilityName): boolean =>
  useCapabilities.getState().states[name] === 'SUPPORTED'

/** 给提示文案用的人话解释。 */
export const describeCapability = (name: CapabilityName): string => {
  const state = useCapabilities.getState().states[name]
  if (state === 'SUPPORTED') {
    return '当前服务商支持'
  }
  if (state === 'NOT_CONFIGURED') {
    return '尚未配置 AI 服务商'
  }
  if (state === 'UNKNOWN') {
    return '当前服务商未声明这项能力，已隐藏相关功能'
  }
  return '当前服务商不支持这项能力'
}
