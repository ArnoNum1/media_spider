<script setup lang="ts">
import { onMounted, ref } from 'vue'
import {
  NButton,
  NCard,
  NEmpty,
  NInput,
  NModal,
  NSelect,
  NSpace,
  NSpin,
  NTable,
  NTag,
  NText,
  useMessage,
} from 'naive-ui'

import {
  fetchRecordLogs,
  fetchRecords,
  getRecordExportUrl,
  type ExecutionRecordItem,
} from '@/api/system'

const message = useMessage()

const loading = ref(false)
const keyword = ref('')
const statusFilter = ref<string | null>(null)
const records = ref<ExecutionRecordItem[]>([])

const logModalVisible = ref(false)
const logModalTitle = ref('')
const logModalContent = ref('')
const loadingLog = ref(false)
const logRecordId = ref<number | null>(null)

// Rows whose full target URL list is expanded.
const expandedIds = ref<Set<number>>(new Set())

const statusOptions = [
  { label: '全部状态', value: '' },
  { label: '成功', value: 'success' },
  { label: '采集中', value: 'running' },
  { label: '已停止', value: 'cancelled' },
  { label: '失败', value: 'failed' },
]

function statusMeta(status: string): { label: string; type: 'success' | 'error' | 'info' | 'warning' } {
  switch (status) {
    case 'success':
      return { label: '成功', type: 'success' }
    case 'failed':
      return { label: '失败', type: 'error' }
    case 'running':
      return { label: '采集中', type: 'info' }
    case 'cancelled':
      return { label: '已停止', type: 'warning' }
    default:
      return { label: status || '未知', type: 'warning' }
  }
}

function formatDuration(seconds: number): string {
  if (!seconds || seconds <= 0) return '0 秒'
  if (seconds < 60) return `${seconds.toFixed(1)} 秒`
  const mins = Math.floor(seconds / 60)
  const rem = Math.round(seconds % 60)
  return rem > 0 ? `${mins} 分 ${rem} 秒` : `${mins} 分钟`
}

async function loadRecords() {
  loading.value = true
  try {
    const res = await fetchRecords(keyword.value, statusFilter.value || '')
    records.value = res.records
  } catch (err) {
    message.error(err instanceof Error ? err.message : '加载执行记录失败')
  } finally {
    loading.value = false
  }
}

async function handleViewLogs(item: ExecutionRecordItem) {
  logModalTitle.value = `任务 #${item.id} 执行日志 · ${item.plugin_name}`
  logModalContent.value = ''
  logRecordId.value = item.id
  logModalVisible.value = true
  loadingLog.value = true
  try {
    const res = await fetchRecordLogs(item.id)
    logModalContent.value = res.content || '暂无日志内容'
  } catch (err) {
    logModalContent.value = err instanceof Error ? err.message : '读取日志失败'
  } finally {
    loadingLog.value = false
  }
}

function handleDownloadExcel(item: ExecutionRecordItem) {
  window.open(getRecordExportUrl(item.id), '_blank')
}

function handleDownloadTaskLog() {
  if (logRecordId.value === null) return
  window.open(`/api/records/${logRecordId.value}/logs/download`, '_blank')
}

function handleDownloadAllLogs() {
  window.open('/api/logs/export', '_blank')
}

function recordUrls(item: ExecutionRecordItem): string[] {
  const urls = (item.target_urls || []).filter((url) => Boolean(url && url.trim()))
  if (urls.length > 0) return urls
  return item.target_url ? [item.target_url] : []
}

function isExpanded(id: number): boolean {
  return expandedIds.value.has(id)
}

function toggleExpand(id: number): void {
  const next = new Set(expandedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedIds.value = next
}

async function writeClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // Fall back to the textarea based copy below.
  }
  try {
    const textarea = document.createElement('textarea')
    textarea.value = text
    textarea.setAttribute('readonly', 'readonly')
    textarea.style.position = 'fixed'
    textarea.style.top = '-1000px'
    textarea.style.opacity = '0'
    document.body.appendChild(textarea)
    textarea.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(textarea)
    return ok
  } catch {
    return false
  }
}

async function handleCopyUrls(item: ExecutionRecordItem): Promise<void> {
  const urls = recordUrls(item)
  if (urls.length === 0) {
    message.warning('该记录没有可复制的链接')
    return
  }
  const ok = await writeClipboard(urls.join('\n'))
  if (ok) message.success(urls.length > 1 ? `已复制 ${urls.length} 条链接` : '已复制链接')
  else message.error('复制失败，请展开后手动选中链接复制')
}

async function handleCopyOne(url: string): Promise<void> {
  const ok = await writeClipboard(url)
  if (ok) message.success('已复制该链接')
  else message.error('复制失败，请手动选中链接复制')
}

onMounted(() => {
  loadRecords()
})
</script>

<template>
  <NSpace vertical :size="20">
    <div class="page-head">
      <div>
        <h2 class="page-title">执行记录</h2>
        <NText depth="3">查看历史采集任务明细、单次运行日志并导出 Excel 结果表格</NText>
      </div>
      <NSpace :size="10">
        <NButton secondary @click="handleDownloadAllLogs">下载全部日志</NButton>
        <NButton secondary :loading="loading" @click="loadRecords">刷新列表</NButton>
      </NSpace>
    </div>

    <NCard :bordered="false" class="panel-card">
      <NSpace :size="12" style="margin-bottom: 16px">
        <NInput
          v-model:value="keyword"
          clearable
          placeholder="按插件名、网址或任务 ID 筛选"
          style="width: 280px"
          @keyup.enter="loadRecords"
        />
        <NSelect
          v-model:value="statusFilter"
          clearable
          placeholder="全部状态"
          :options="statusOptions"
          style="width: 150px"
          @update:value="loadRecords"
        />
        <NButton type="primary" secondary @click="loadRecords">查询</NButton>
      </NSpace>

      <NSpin :show="loading">
        <NTable v-if="records.length > 0" :bordered="false" :single-line="false" size="small">
          <thead>
            <tr>
              <th style="width: 64px">ID</th>
              <th style="width: 150px">插件</th>
              <th>目标网址</th>
              <th style="width: 90px">状态</th>
              <th style="width: 96px">采集行数</th>
              <th style="width: 100px">耗时</th>
              <th style="width: 168px">开始时间 (UTC+8)</th>
              <th style="width: 168px">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in records" :key="item.id">
              <td>#{{ item.id }}</td>
              <td>{{ item.plugin_name }}</td>
              <td class="url-cell">
                <span class="url-text" :title="item.target_url">{{ item.target_url }}</span>
                <div class="url-actions">
                  <NButton size="tiny" quaternary type="primary" @click="toggleExpand(item.id)">
                    {{ isExpanded(item.id) ? '收起' : '展开' }}
                  </NButton>
                  <NButton size="tiny" quaternary type="primary" @click="handleCopyUrls(item)">
                    复制
                  </NButton>
                  <span v-if="recordUrls(item).length > 1" class="url-count">
                    共 {{ recordUrls(item).length }} 条
                  </span>
                </div>
                <div v-if="isExpanded(item.id)" class="url-list">
                  <div v-for="(url, idx) in recordUrls(item)" :key="idx" class="url-line">
                    <span class="url-line-text">{{ url }}</span>
                    <NButton size="tiny" text type="primary" @click="handleCopyOne(url)">
                      复制
                    </NButton>
                  </div>
                </div>
              </td>
              <td>
                <NTag size="small" :bordered="false" :type="statusMeta(item.status).type">
                  {{ statusMeta(item.status).label }}
                </NTag>
              </td>
              <td>{{ item.collected_rows.toLocaleString() }}</td>
              <td>{{ formatDuration(item.duration_seconds) }}</td>
              <td class="time-cell">{{ item.started_at.replace('T', ' ').slice(0, 19) }}</td>
              <td>
                <NSpace :size="8">
                  <NButton
                    size="tiny"
                    secondary
                    :disabled="!item.has_log"
                    @click="handleViewLogs(item)"
                  >
                    查看日志
                  </NButton>
                  <NButton
                    size="tiny"
                    type="primary"
                    secondary
                    :disabled="!item.has_export"
                    @click="handleDownloadExcel(item)"
                  >
                    导出 Excel
                  </NButton>
                </NSpace>
              </td>
            </tr>
          </tbody>
        </NTable>

        <NEmpty v-else description="暂无执行记录" style="padding: 44px 0" />
      </NSpin>
    </NCard>

    <NModal
      v-model:show="logModalVisible"
      preset="card"
      :title="logModalTitle"
      style="width: 820px; max-width: 92vw"
    >
      <NSpin :show="loadingLog">
        <div class="log-modal-toolbar">
          <NText depth="3" style="font-size: 12px">
            遇到问题时请下载日志发给开发者排查（包含运行日志与浏览器/生命周期诊断信息）
          </NText>
          <NButton
            size="small"
            type="primary"
            secondary
            :disabled="logRecordId === null"
            @click="handleDownloadTaskLog"
          >
            下载任务日志
          </NButton>
        </div>
        <pre class="log-viewer">{{ logModalContent }}</pre>
      </NSpin>
    </NModal>
  </NSpace>
</template>

<style scoped>
.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.page-title {
  margin: 0 0 4px;
  font-size: 22px;
  font-weight: 600;
  color: #111827;
}

.panel-card {
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
}

.url-cell {
  max-width: 340px;
  vertical-align: top;
}

.url-text {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.url-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 2px;
}

.url-count {
  font-size: 12px;
  color: #94a3b8;
}

.url-list {
  margin-top: 6px;
  padding: 6px 8px;
  border-radius: 6px;
  background-color: #f8fafc;
  max-height: 220px;
  overflow: auto;
}

.url-line {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 2px 0;
}

.url-line-text {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  line-height: 1.5;
  color: #334155;
  word-break: break-all;
  white-space: normal;
}

.time-cell {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.log-modal-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.log-viewer {
  margin: 0;
  max-height: 62vh;
  overflow: auto;
  padding: 14px;
  border-radius: 8px;
  background-color: #0f172a;
  color: #e2e8f0;
  font-family: 'JetBrains Mono', 'Cascadia Mono', Consolas, monospace;
  font-size: 12.5px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>
