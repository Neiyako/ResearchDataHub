import { openDB, type DBSchema, type IDBPDatabase } from 'idb'
import { toSessionSummary, type Session, type SessionSummary } from './types.js'

/**
 * RDH 适配：会话改为**服务端持久化**（`/api/ai/chat/sessions`），浏览器只保留
 * 附件原件与导入暂存的 IndexedDB 缓存。
 *
 * 为什么不再把会话放在 IndexedDB：RDH 的会话属于本机数据资产，换了浏览器或清了
 * 站点数据就丢，是用户不可接受的。服务端存储同时满足"单一会话系统"与"不静默丢历史"。
 * 旧版 chat-demo 留在 IndexedDB 的会话会在首次打开时自动上迁（`migrateBrowserSessions`）。
 */

/** IndexedDB 存储结构版本；新增或调整存储、索引时递增。 */
const DB_VERSION = 11

/** 文件原件按附件的本地 id 存储，所有引用同一 id 的消息共用一份；用于缩略图、打开查看，以及没有 serverId 时补传。 */
export type StoredFile = {
  id: string
  blob: Blob
}

/** 文件引用留在摘要中，删除会话时通过索引判断原件是否仍被引用。 */
type StoredSessionSummary = SessionSummary & { fileIds: string[] }

interface ChatDB extends DBSchema {
  /** 旧版本地会话：只读，用于一次性上迁到服务端 */
  sessions: { key: string; value: Session }
  sessionSummaries: {
    key: string
    value: StoredSessionSummary
    indexes: { fileIds: string }
  }
  /** 当前使用的文件原件 */
  files: { key: string; value: StoredFile }
  /**
   * 历史导入的暂存：导入过程中会话与原件只写入这两个存储，确认后由
   * `commitStaging` 一次性提交到服务端；失败时只清空暂存。
   */
  sessionsStaging: { key: string; value: Session }
  filesStaging: { key: string; value: StoredFile }
}

const CHAT_API = '/api/ai/chat'
const SESSIONS_API = `${CHAT_API}/sessions`

let dbPromise: Promise<IDBPDatabase<ChatDB>> | null = null

const storedSummary = (session: Session): StoredSessionSummary => ({
  ...toSessionSummary(session),
  fileIds: [
    ...new Set(
      session.messages.flatMap((message) =>
        message.role === 'user' ? message.files.map((file) => file.id) : []
      )
    ),
  ],
})

const abortTransaction = (tx: { abort(): void }) => {
  try {
    tx.abort()
  } catch {
    // 事务已因请求失败中止。
  }
}

const getDB = () =>
  (dbPromise ??= openDB<ChatDB>('chat-demo', DB_VERSION, {
    upgrade(db, _oldVersion, _newVersion, tx) {
      for (const name of ['sessions', 'files', 'sessionsStaging', 'filesStaging'] as const) {
        if (!db.objectStoreNames.contains(name)) {
          db.createObjectStore(name, { keyPath: 'id' })
        }
      }
      const summaries = db.objectStoreNames.contains('sessionSummaries')
        ? tx.objectStore('sessionSummaries')
        : db.createObjectStore('sessionSummaries', { keyPath: 'id' })
      if (!summaries.indexNames.contains('fileIds')) {
        summaries.createIndex('fileIds', 'fileIds', { multiEntry: true })
      }
    },
  }).catch((error: unknown) => {
    dbPromise = null
    throw error
  }))

// ---------- 会话：服务端 ----------

const requestJson = async <T>(url: string, init: RequestInit = {}): Promise<T> => {
  const response = await fetch(url, {
    credentials: 'same-origin',
    headers: { 'content-type': 'application/json', ...(init.headers ?? {}) },
    ...init
  })
  if (!response.ok) {
    const text = await response.text().catch(() => '')
    throw new Error(text || `HTTP ${response.status}`)
  }
  return (response.status === 204 ? undefined : await response.json()) as T
}

export const loadSessionSummaries = async (): Promise<SessionSummary[]> =>
  requestJson<SessionSummary[]>(SESSIONS_API)

export const loadSession = async (id: string): Promise<Session | undefined> => {
  try {
    return await requestJson<Session>(`${SESSIONS_API}/${encodeURIComponent(id)}`)
  } catch {
    return undefined
  }
}

export const saveSession = async (session: Session, files: StoredFile[] = []): Promise<void> => {
  await saveFiles(files)
  await requestJson<Session>(`${SESSIONS_API}/${encodeURIComponent(session.id)}`, {
    method: 'PUT',
    body: JSON.stringify(session)
  })
}

/** 未打开的会话也可重命名，服务端只改标题字段。 */
export const renameSession = async (id: string, title: string): Promise<void> => {
  await requestJson(`${SESSIONS_API}/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    body: JSON.stringify({ title })
  })
}

/** 删除会话，仅清理已无会话引用的本地原件；服务端会话与附件由 RDH 管理。 */
export const deleteSession = async (sessionId: string): Promise<void> => {
  await requestJson<void>(`${SESSIONS_API}/${encodeURIComponent(sessionId)}`, { method: 'DELETE' })
  const db = await getDB()
  const tx = db.transaction(['sessionSummaries', 'files'], 'readwrite')
  await Promise.all([
    (async () => {
      try {
        const summaries = tx.objectStore('sessionSummaries')
        const summary = await summaries.get(sessionId)
        await summaries.delete(sessionId)
        for (const id of summary?.fileIds ?? []) {
          if ((await summaries.index('fileIds').count(id)) === 0) {
            await tx.objectStore('files').delete(id)
          }
        }
      } catch (error) {
        abortTransaction(tx)
        throw error
      }
    })(),
    tx.done
  ])
}

/** 把旧版留在浏览器里的会话一次性上迁到服务端（幂等：服务端已有的 id 直接跳过）。 */
export const migrateBrowserSessions = async (): Promise<number> => {
  const db = await getDB()
  const sessions = (await db.getAll('sessions')) as Session[]
  if (!sessions.length) {
    return 0
  }
  const existing = new Set((await loadSessionSummaries()).map((item) => item.id))
  let migrated = 0
  for (const session of sessions) {
    if (existing.has(session.id)) {
      continue
    }
    await requestJson(`${SESSIONS_API}/${encodeURIComponent(session.id)}`, {
      method: 'PUT',
      body: JSON.stringify(session)
    })
    migrated += 1
  }
  return migrated
}

/** 导入旧版规划对话（RDH 2.0 之前存在 studio 存储里的会话）。 */
export const importLegacyPlanningSessions = async (): Promise<number> => {
  const result = await requestJson<{ imported: number }>(`${SESSIONS_API}/import-legacy`, {
    method: 'POST'
  })
  return result?.imported ?? 0
}

// ---------- 文件原件：本地缓存 ----------

const putFiles = async (store: 'files' | 'filesStaging', files: StoredFile[]) => {
  if (!files.length) {
    return
  }
  const tx = (await getDB()).transaction(store, 'readwrite')
  await Promise.all([...files.map((file) => tx.store.put(file)), tx.done])
}

export const saveFiles = (files: StoredFile[]): Promise<void> => putFiles('files', files)

export const loadFile = async (id: string): Promise<Blob | undefined> =>
  (await (await getDB()).get('files', id))?.blob

// ---------- 历史导入：暂存 ----------

export const clearStaging = async (): Promise<void> => {
  const tx = (await getDB()).transaction(['sessionsStaging', 'filesStaging'], 'readwrite')
  await Promise.all([
    tx.objectStore('sessionsStaging').clear(),
    tx.objectStore('filesStaging').clear(),
    tx.done
  ])
}

export const addStagingSessions = async (sessions: Session[]): Promise<void> => {
  if (!sessions.length) {
    return
  }
  const tx = (await getDB()).transaction('sessionsStaging', 'readwrite')
  await Promise.all([...sessions.map((session) => tx.store.add(session)), tx.done])
}

export const saveStagingFiles = (files: StoredFile[]): Promise<void> =>
  putFiles('filesStaging', files)

/** 回填 MIME，保留归档中的 isImage 标识。 */
export const updateStagingFileTypes = async (
  types: ReadonlyMap<string, string>,
  sessionIds: ReadonlySet<string>
): Promise<void> => {
  if (sessionIds.size === 0) {
    return
  }
  const tx = (await getDB()).transaction('sessionsStaging', 'readwrite')
  await Promise.all([
    (async () => {
      try {
        for (const id of sessionIds) {
          const session = await tx.store.get(id)
          if (!session) {
            continue
          }
          let changed = false
          for (const message of session.messages) {
            if (message.role !== 'user') {
              continue
            }
            for (const file of message.files) {
              const type = types.get(file.id) ?? ''
              if (file.mimeType !== type) {
                file.mimeType = type
                changed = true
              }
            }
          }
          if (changed) {
            await tx.store.put(session)
          }
        }
      } catch (error) {
        abortTransaction(tx)
        throw error
      }
    })(),
    tx.done
  ])
}

/**
 * 导入完成：先清空服务端会话，再把暂存会话提交上去，最后把暂存原件移入本地缓存。
 * 全部成功才返回摘要列表；中途失败时保留暂存，正式数据不受影响。
 */
export const commitStaging = async (): Promise<SessionSummary[]> => {
  const db = await getDB()
  const staged = (await db.getAll('sessionsStaging')) as Session[]
  const removing = await loadSessionSummaries()
  for (const summary of removing) {
    await requestJson<void>(`${SESSIONS_API}/${encodeURIComponent(summary.id)}`, {
      method: 'DELETE'
    })
  }
  const summaries: SessionSummary[] = []
  for (const session of staged) {
    await requestJson<Session>(`${SESSIONS_API}/${encodeURIComponent(session.id)}`, {
      method: 'PUT',
      body: JSON.stringify(session)
    })
    summaries.push(toSessionSummary(session))
  }
  const files = (await db.getAll('filesStaging')) as StoredFile[]
  const tx = db.transaction(['files', 'filesStaging'], 'readwrite')
  await Promise.all([
    (async () => {
      try {
        const target = tx.objectStore('files')
        await target.clear()
        for (const file of files) {
          await target.put(file)
        }
        await tx.objectStore('filesStaging').clear()
      } catch (error) {
        abortTransaction(tx)
        throw error
      }
    })(),
    tx.done
  ])
  await clearStaging()
  return summaries
}

/** 本地存储失败不打断对话，只在控制台留痕 */
export const reportStorageError = (action: string) => (error: unknown) => {
  // eslint-disable-next-line no-console
  console.error(`[storage] ${action} failed`, error)
}
