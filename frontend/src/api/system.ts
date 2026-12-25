export interface DatabaseStatus {
  status: string
  engine: string
  path: string
}

export interface RuntimeInfo {
  mode: string
  python_version: string
  log_file: string
  portable_dirs: Record<string, string>
}

export interface HealthResponse {
  status: string
  app_name: string
  version: string
  timezone: string
  server_time: string
  server_time_display: string
  started_at: string
  uptime_seconds: number
  database: DatabaseStatus
  runtime: RuntimeInfo
}

export interface VersionResponse {
  app_name: string
  version: string
  timezone: string
  server_time: string
  server_time_display: string
}

export interface PluginStatItem {
  plugin_name: string
  executions: number
  success_executions: number
  collected_rows: number
  avg_duration_seconds: number
}

export interface RecentRecordItem {
  id: number
  plugin_name: string
  target_url: string
  status: string
  collected_rows: number
  duration_seconds: number
  started_at: string
}

export interface DashboardStatsResponse {
  total_executions: number
  success_executions: number
  failed_executions: number
  success_rate: number
  total_collected_rows: number
  avg_duration_seconds: number
  total_duration_seconds: number
  today_executions: number
  today_collected_rows: number
  estimated_saved_minutes: number
  manual_seconds_per_row: number
  plugin_breakdown: PluginStatItem[]
  recent_records: RecentRecordItem[]
  server_time: string
  server_time_display: string
}

export async function fetchHealth(): Promise<HealthResponse> {
  const response = await fetch('/api/health', {
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(`健康检查请求失败 (${response.status})`)
  }
  return (await response.json()) as HealthResponse
}

export async function fetchVersion(): Promise<VersionResponse> {
  const response = await fetch('/api/version', {
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(`版本信息请求失败 (${response.status})`)
  }
  return (await response.json()) as VersionResponse
}

export interface PluginItem {
  id: string
  name: string
  platform: string
  description: string
  version: string
  url_hint: string
}

export interface TaskLogEntry {
  seq: number
  time: string
  level: 'INFO' | 'WARN' | 'ERROR' | 'SUCCESS' | string
  message: string
}

export interface TaskSnapshotResponse {
  record_id: number | null
  plugin_id: string | null
  plugin_name: string | null
  status: 'idle' | 'running' | 'success' | 'failed' | 'cancelled' | string
  collected_rows: number
  started_at: string | null
  finished_at: string | null
  export_file: string | null
  error_message: string | null
  logs: TaskLogEntry[]
  last_seq: number
}

export interface ExecutionRecordItem {
  id: number
  plugin_name: string
  target_url: string
  target_urls: string[]
  status: string
  collected_rows: number
  duration_seconds: number
  has_log: boolean
  has_export: boolean
  error_message: string | null
  started_at: string
  finished_at: string | null
}

export interface ExecutionRecordListResponse {
  records: ExecutionRecordItem[]
  total: number
}

export interface RecordLogResponse {
  record_id: number
  log_file: string | null
  content: string
}

export interface PluginListResponse {
  plugins: PluginItem[]
}

export interface PlatformAccountItem {
  platform_key: string
  name: string
  site_url: string
  login_url: string
  status: 'not_logged_in' | 'logged_in' | string
  last_login_at: string | null
  last_login_display: string | null
  active_mode: 'login' | 'view' | null
  browser_open: boolean
  profile_dir: string
}

export interface AccountListResponse {
  accounts: PlatformAccountItem[]
  browser_busy: boolean
  active_platform_key: string | null
  active_mode: 'login' | 'view' | null
}

export interface AccountActionResponse {
  ok: boolean
  message: string
  account: PlatformAccountItem
}

async function parseErrorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: string }
    if (body?.detail) return body.detail
  } catch {
    // Ignore non-JSON error body.
  }
  return `${fallback} (${response.status})`
}

export async function fetchDashboardStats(): Promise<DashboardStatsResponse> {
  const response = await fetch('/api/dashboard/stats', {
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(`仪表盘统计加载失败 (${response.status})`)
  }
  return (await response.json()) as DashboardStatsResponse
}

export async function fetchPlugins(): Promise<PluginItem[]> {
  const response = await fetch('/api/plugins', {
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(`插件列表加载失败 (${response.status})`)
  }
  const data = (await response.json()) as PluginListResponse
  return data.plugins ?? []
}

export async function fetchAccounts(): Promise<AccountListResponse> {
  const response = await fetch('/api/accounts', {
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, '加载登录管理列表失败'))
  }
  return (await response.json()) as AccountListResponse
}

export async function startPlatformLogin(platformKey: string): Promise<AccountActionResponse> {
  const response = await fetch(`/api/accounts/${encodeURIComponent(platformKey)}/login/start`, {
    method: 'POST',
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, '唤起登录页面失败'))
  }
  return (await response.json()) as AccountActionResponse
}

export async function confirmPlatformLogin(platformKey: string): Promise<AccountActionResponse> {
  const response = await fetch(`/api/accounts/${encodeURIComponent(platformKey)}/login/confirm`, {
    method: 'POST',
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, '确认登录失败'))
  }
  return (await response.json()) as AccountActionResponse
}

export async function startPlatformView(platformKey: string): Promise<AccountActionResponse> {
  const response = await fetch(`/api/accounts/${encodeURIComponent(platformKey)}/view`, {
    method: 'POST',
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, '打开查看页面失败'))
  }
  return (await response.json()) as AccountActionResponse
}

export async function closePlatformSession(platformKey: string): Promise<AccountActionResponse> {
  const response = await fetch(`/api/accounts/${encodeURIComponent(platformKey)}/session/close`, {
    method: 'POST',
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, '关闭浏览器窗口失败'))
  }
  return (await response.json()) as AccountActionResponse
}

export async function startCollectTask(pluginId: string, urls: string[]): Promise<{
  record_id: number
  plugin_id: string
  plugin_name: string
  status: string
}> {
  const response = await fetch('/api/tasks/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ plugin_id: pluginId, urls }),
  })
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, '启动采集任务失败'))
  }
  return (await response.json()) as {
    record_id: number
    plugin_id: string
    plugin_name: string
    status: string
  }
}

export async function stopCollectTask(): Promise<{ stopped: boolean; message: string }> {
  const response = await fetch('/api/tasks/stop', {
    method: 'POST',
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, '停止采集任务失败'))
  }
  return (await response.json()) as { stopped: boolean; message: string }
}

export async function fetchCurrentTask(afterSeq = 0): Promise<TaskSnapshotResponse> {
  const response = await fetch(`/api/tasks/current?after_seq=${afterSeq}`, {
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, '获取任务状态失败'))
  }
  return (await response.json()) as TaskSnapshotResponse
}

export async function fetchRecords(keyword = '', status = ''): Promise<ExecutionRecordListResponse> {
  const params = new URLSearchParams()
  if (keyword.trim()) params.set('keyword', keyword.trim())
  if (status.trim()) params.set('status', status.trim())
  const query = params.toString() ? `?${params.toString()}` : ''
  const response = await fetch(`/api/records${query}`, {
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, '加载执行记录失败'))
  }
  return (await response.json()) as ExecutionRecordListResponse
}

export async function fetchRecordLogs(recordId: number): Promise<RecordLogResponse> {
  const response = await fetch(`/api/records/${recordId}/logs`, {
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) {
    throw new Error(await parseErrorMessage(response, '加载任务日志失败'))
  }
  return (await response.json()) as RecordLogResponse
}

export function getRecordExportUrl(recordId: number): string {
  return `/api/records/${recordId}/export`
}
