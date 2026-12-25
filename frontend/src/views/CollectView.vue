<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  NBadge,
  NButton,
  NCard,
  NEmpty,
  NForm,
  NFormItem,
  NInput,
  NSpace,
  NSpin,
  NSwitch,
  NTag,
  NText,
  useMessage,
} from 'naive-ui'

import {
  fetchCurrentTask,
  fetchPlugins,
  getRecordExportUrl,
  startCollectTask,
  stopCollectTask,
  type PluginItem,
  type TaskLogEntry,
} from '@/api/system'

const router = useRouter()
const message = useMessage()

const loadingPlugins = ref(false)
const plugins = ref<PluginItem[]>([])
const pluginKeyword = ref('')
const selectedPluginId = ref<string | null>(null)

const targetUrls = ref('')
const starting = ref(false)
const stopping = ref(false)
const autoScroll = ref(true)
const logContainerRef = ref<HTMLElement | null>(null)

const taskStatus = ref<string>('idle')
const currentRecordId = ref<number | null>(null)
const collectedRows = ref(0)
const exportFile = ref<string | null>(null)
const logs = ref<TaskLogEntry[]>([])
let lastSeq = 0
let pollTimerId: number | undefined

const isRunning = computed(() => taskStatus.value === 'running')

const filteredPlugins = computed(() => {
  const kw = pluginKeyword.value.trim().toLowerCase()
  if (!kw) return plugins.value
  return plugins.value.filter(
    (p) =>
      p.name.toLowerCase().includes(kw) ||
      p.platform.toLowerCase().includes(kw) ||
      p.description.toLowerCase().includes(kw),
  )
})

const selectedPlugin = computed(
  () => plugins.value.find((p) => p.id === selectedPluginId.value) ?? null,
)

const parsedUrlList = computed(() =>
  targetUrls.value
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0),
)

const canStart = computed(
  () => Boolean(selectedPlugin.value && parsedUrlList.value.length > 0 && !isRunning.value),
)

const statusBadge = computed(() => {
  switch (taskStatus.value) {
    case 'running':
      return { label: `采集中 · 已获取 ${collectedRows.value} 条`, type: 'info' as const }
    case 'success':
      return { label: `已完成 · 共 ${collectedRows.value} 条`, type: 'success' as const }
    case 'cancelled':
      return { label: `已停止 · 共 ${collectedRows.value} 条`, type: 'warning' as const }
    case 'failed':
      return { label: '执行失败', type: 'error' as const }
    default:
      return { label: '空闲', type: 'default' as const }
  }
})

async function scrollLogsToBottom() {
  if (!autoScroll.value) return
  await nextTick()
  if (logContainerRef.value) {
    logContainerRef.value.scrollTop = logContainerRef.value.scrollHeight
  }
}

function startPolling() {
  if (pollTimerId !== undefined) return
  pollTimerId = window.setInterval(pollTaskState, 1200)
}

function stopPolling() {
  if (pollTimerId !== undefined) {
    window.clearInterval(pollTimerId)
    pollTimerId = undefined
  }
}

async function pollTaskState() {
  try {
    const snap = await fetchCurrentTask(lastSeq)
    taskStatus.value = snap.status
    currentRecordId.value = snap.record_id
    collectedRows.value = snap.collected_rows
    exportFile.value = snap.export_file

    if (snap.plugin_id && !selectedPluginId.value) {
      selectedPluginId.value = snap.plugin_id
    }

    if (snap.logs.length > 0) {
      logs.value.push(...snap.logs)
      lastSeq = snap.last_seq
      await scrollLogsToBottom()
    }

    if (snap.status !== 'running') {
      stopPolling()
    }
  } catch {
    // Keep UI resilient on transient poll errors.
  }
}

async function loadPlugins(showToast = false) {
  loadingPlugins.value = true
  try {
    plugins.value = await fetchPlugins()
    if (plugins.value.length > 0 && !selectedPluginId.value) {
      selectedPluginId.value = plugins.value[0].id
    }
    if (showToast) {
      message.success(`已刷新插件列表（共 ${plugins.value.length} 个）`)
    }
  } catch (err) {
    message.error(err instanceof Error ? err.message : '加载插件列表失败')
  } finally {
    loadingPlugins.value = false
  }
}

function handleSelectPlugin(plugin: PluginItem) {
  if (isRunning.value) {
    message.warning('当前任务正在运行中，请先停止后再切换插件')
    return
  }
  selectedPluginId.value = plugin.id
}

async function handleStartTask() {
  if (!selectedPlugin.value) return
  const urls = parsedUrlList.value
  if (urls.length === 0) {
    message.warning('请先粘贴至少一条目标网址')
    return
  }

  starting.value = true
  try {
    logs.value = []
    lastSeq = 0
    exportFile.value = null
    const res = await startCollectTask(selectedPlugin.value.id, urls)
    currentRecordId.value = res.record_id
    taskStatus.value = 'running'
    collectedRows.value = 0
    message.success(`已启动采集任务 #${res.record_id}`)
    await pollTaskState()
    startPolling()
  } catch (err) {
    message.error(err instanceof Error ? err.message : '启动采集失败')
  } finally {
    starting.value = false
  }
}

async function handleStopTask() {
  stopping.value = true
  try {
    const res = await stopCollectTask()
    message.warning(res.message)
    await pollTaskState()
  } catch (err) {
    message.error(err instanceof Error ? err.message : '停止任务失败')
  } finally {
    stopping.value = false
  }
}

function handleClearLogs() {
  logs.value = []
}

async function handleCopyLogs() {
  if (logs.value.length === 0) {
    message.info('当前暂无可复制的日志')
    return
  }
  const content = logs.value.map((l) => `${l.time} | ${l.level.padEnd(7)} | ${l.message}`).join('\n')
  try {
    await navigator.clipboard.writeText(content)
    message.success('采集日志已复制到剪贴板')
  } catch {
    message.warning('复制失败，请手动选中日志内容复制')
  }
}

function handleDownloadExcel() {
  if (!currentRecordId.value) return
  window.open(getRecordExportUrl(currentRecordId.value), '_blank')
}

onMounted(async () => {
  await loadPlugins(false)
  await pollTaskState()
  if (taskStatus.value === 'running') {
    startPolling()
  }
})

onBeforeUnmount(() => {
  stopPolling()
})
</script>

<template>
  <div class="collect-workspace">
    <!-- 左侧侧边栏：已实现插件列表 -->
    <aside class="plugin-sidebar">
      <NCard :bordered="false" size="small" class="sidebar-card">
        <template #header>
          <NSpace align="center" :size="8">
            <span class="sidebar-title">已实现插件</span>
            <NBadge :value="plugins.length" show-zero type="info" />
          </NSpace>
        </template>
        <template #header-extra>
          <NButton text size="tiny" type="primary" :loading="loadingPlugins" @click="loadPlugins(true)">
            刷新
          </NButton>
        </template>

        <NInput
          v-model:value="pluginKeyword"
          size="small"
          clearable
          placeholder="搜索插件名称或平台..."
          style="margin-bottom: 12px"
        />

        <NSpin :show="loadingPlugins">
          <div v-if="filteredPlugins.length > 0" class="plugin-list">
            <div
              v-for="plugin in filteredPlugins"
              :key="plugin.id"
              class="plugin-item"
              :class="{ active: plugin.id === selectedPluginId }"
              @click="handleSelectPlugin(plugin)"
            >
              <div class="plugin-item-head">
                <span class="plugin-name">{{ plugin.name }}</span>
                <NTag size="tiny" :bordered="false" type="info">v{{ plugin.version }}</NTag>
              </div>
              <div class="plugin-meta">平台：{{ plugin.platform }}</div>
              <div class="plugin-desc">{{ plugin.description }}</div>
            </div>
          </div>

          <NEmpty
            v-else
            size="small"
            description="暂无已实现插件"
            style="padding: 40px 8px"
          />
        </NSpin>
      </NCard>
    </aside>

    <!-- 右侧主区：采集配置 + 实时采集日志 -->
    <main class="collect-main">
      <NCard :bordered="false" size="small" class="panel-card">
        <template #header>
          <NSpace align="center" :size="10">
            <span>采集任务配置</span>
            <NTag v-if="selectedPlugin" size="small" type="primary" :bordered="false">
              {{ selectedPlugin.name }}
            </NTag>
            <NTag v-else size="small" type="warning" :bordered="false">
              未选择插件
            </NTag>
          </NSpace>
        </template>

        <NForm label-placement="top" size="small">
          <NFormItem :label="`目标网址（每行一条，已识别 ${parsedUrlList.length} 条）`">
            <NInput
              v-model:value="targetUrls"
              type="textarea"
              :rows="4"
              :disabled="!selectedPlugin || isRunning"
              :placeholder="
                selectedPlugin?.url_hint || '请先在左侧侧边栏选择一个已实现插件'
              "
            />
          </NFormItem>

          <NSpace align="center" justify="space-between">
            <NSpace>
              <NButton
                type="primary"
                :disabled="!canStart"
                :loading="starting"
                @click="handleStartTask"
              >
                开始采集
              </NButton>
              <NButton
                type="error"
                secondary
                :disabled="!isRunning"
                :loading="stopping"
                @click="handleStopTask"
              >
                停止任务
              </NButton>
              <NButton
                v-if="exportFile && currentRecordId && !isRunning"
                type="success"
                secondary
                @click="handleDownloadExcel"
              >
                导出本次 Excel
              </NButton>
              <NButton
                v-if="currentRecordId && !isRunning"
                quaternary
                @click="router.push('/records')"
              >
                查看执行记录
              </NButton>
            </NSpace>
            <NText depth="3" style="font-size: 12px">
              请先在「登录管理」完成对应平台登录，采集时将自动复用登录态与防风控冷却
            </NText>
          </NSpace>
        </NForm>
      </NCard>

      <!-- 实时采集日志打印区 -->
      <NCard :bordered="false" size="small" class="panel-card log-card">
        <template #header>
          <NSpace align="center" :size="10">
            <span>采集日志</span>
            <NTag size="small" :bordered="false" :type="statusBadge.type">
              {{ statusBadge.label }}
            </NTag>
          </NSpace>
        </template>
        <template #header-extra>
          <NSpace align="center" :size="12">
            <NSpace align="center" :size="6">
              <NText depth="3" style="font-size: 12px">自动滚动</NText>
              <NSwitch v-model:value="autoScroll" size="small" />
            </NSpace>
            <NButton text size="tiny" @click="handleCopyLogs">复制</NButton>
            <NButton text size="tiny" @click="handleClearLogs">清空</NButton>
          </NSpace>
        </template>

        <div ref="logContainerRef" class="log-console">
          <template v-if="logs.length > 0">
            <div v-for="entry in logs" :key="entry.seq" class="log-line">
              <span class="log-time">{{ entry.time }}</span>
              <span class="log-level" :class="`lvl-${entry.level.toLowerCase()}`">
                {{ entry.level }}
              </span>
              <span class="log-msg">{{ entry.message }}</span>
            </div>
          </template>
          <div v-else class="log-placeholder">
            [等待采集任务启动] 选择左侧已实现插件并输入目标商品网址，点击「开始采集」后将在此实时打印访问、点击评价、分段滚动、大小冷却与抓取条数日志...
          </div>
        </div>
      </NCard>
    </main>
  </div>
</template>

<style scoped>
.collect-workspace {
  display: flex;
  align-items: flex-start;
  gap: 16px;
}

.plugin-sidebar {
  width: 280px;
  flex-shrink: 0;
}

.sidebar-card {
  min-height: calc(100vh - 112px);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
}

.sidebar-title {
  font-size: 15px;
  font-weight: 600;
}

.plugin-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.plugin-item {
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid #e5e7eb;
  background-color: #ffffff;
  cursor: pointer;
  transition: all 0.15s ease;
}

.plugin-item:hover {
  border-color: #93c5fd;
  background-color: #f8fbff;
}

.plugin-item.active {
  border-color: #1664ff;
  background-color: #eff6ff;
  box-shadow: 0 0 0 1px rgba(22, 100, 255, 0.15);
}

.plugin-item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.plugin-name {
  font-size: 14px;
  font-weight: 600;
  color: #111827;
}

.plugin-meta {
  margin-top: 2px;
  font-size: 12px;
  color: #4b5563;
}

.plugin-desc {
  margin-top: 4px;
  font-size: 12px;
  color: #6b7280;
  line-height: 1.45;
}

.collect-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.panel-card {
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
}

.log-card {
  flex: 1;
}

.log-console {
  height: 400px;
  overflow-y: auto;
  padding: 12px 14px;
  border-radius: 8px;
  background-color: #0f172a;
  color: #e2e8f0;
  font-family:
    'JetBrains Mono',
    'Cascadia Mono',
    'Consolas',
    'Courier New',
    monospace;
  font-size: 12.5px;
  line-height: 1.65;
}

.log-line {
  display: flex;
  gap: 10px;
  word-break: break-all;
}

.log-time {
  color: #94a3b8;
  flex-shrink: 0;
  font-variant-numeric: tabular-nums;
}

.log-level {
  width: 56px;
  flex-shrink: 0;
  font-weight: 600;
}

.lvl-info {
  color: #60a5fa;
}

.lvl-success {
  color: #34d399;
}

.lvl-warn {
  color: #fbbf24;
}

.lvl-error {
  color: #f87171;
}

.log-msg {
  color: #f1f5f9;
}

.log-placeholder {
  color: #94a3b8;
  line-height: 1.7;
}

@media (max-width: 860px) {
  .collect-workspace {
    flex-direction: column;
  }

  .plugin-sidebar {
    width: 100%;
  }

  .sidebar-card {
    min-height: auto;
  }
}
</style>
