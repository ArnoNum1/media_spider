<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import {
  NAlert,
  NButton,
  NCard,
  NGi,
  NGrid,
  NSpace,
  NSpin,
  NTag,
  NText,
  useMessage,
} from 'naive-ui'

import {
  closePlatformSession,
  confirmPlatformLogin,
  fetchAccounts,
  startPlatformLogin,
  startPlatformView,
  type PlatformAccountItem,
} from '@/api/system'

const message = useMessage()

const loading = ref(false)
const busyKey = ref<string | null>(null)
const accounts = ref<PlatformAccountItem[]>([])
const browserBusy = ref(false)
const errorText = ref('')
let pollTimerId: number | undefined

function domainLabel(url: string): string {
  try {
    return new URL(url).host
  } catch {
    return url
  }
}

function platformAccent(key: string): { bg: string; label: string } {
  if (key === 'taobao') {
    return { bg: '#ff5000', label: '淘' }
  }
  if (key === 'jd') {
    return { bg: '#e1251b', label: '京' }
  }
  return { bg: '#1664ff', label: key.slice(0, 1).toUpperCase() }
}

function statusBadge(item: PlatformAccountItem): {
  label: string
  type: 'success' | 'info' | 'warning' | 'default'
} {
  if (item.active_mode === 'login') {
    return { label: item.browser_open ? '等待确认登录' : '待确认登录', type: 'warning' }
  }
  if (item.active_mode === 'view') {
    return { label: '查看中', type: 'info' }
  }
  if (item.status === 'logged_in') {
    return { label: '已保存登录态', type: 'success' }
  }
  return { label: '未登录', type: 'default' }
}

function syncPolling() {
  const hasActive = accounts.value.some((item) => item.active_mode !== null)
  if (hasActive && pollTimerId === undefined) {
    pollTimerId = window.setInterval(() => {
      loadAccounts(true)
    }, 3000)
  } else if (!hasActive && pollTimerId !== undefined) {
    window.clearInterval(pollTimerId)
    pollTimerId = undefined
  }
}

async function loadAccounts(silent = false) {
  if (!silent) {
    loading.value = true
  }
  errorText.value = ''
  try {
    const data = await fetchAccounts()
    accounts.value = data.accounts
    browserBusy.value = data.browser_busy
    syncPolling()
  } catch (err) {
    if (!silent) {
      errorText.value = err instanceof Error ? err.message : '加载平台登录列表失败'
    }
  } finally {
    if (!silent) {
      loading.value = false
    }
  }
}

async function handleStartLogin(item: PlatformAccountItem) {
  busyKey.value = `${item.platform_key}:login`
  try {
    const res = await startPlatformLogin(item.platform_key)
    message.info(res.message)
    await loadAccounts(true)
  } catch (err) {
    message.error(err instanceof Error ? err.message : '唤起登录页面失败')
  } finally {
    busyKey.value = null
  }
}

async function handleConfirmLogin(item: PlatformAccountItem) {
  busyKey.value = `${item.platform_key}:confirm`
  try {
    const res = await confirmPlatformLogin(item.platform_key)
    message.success(res.message)
    await loadAccounts(true)
  } catch (err) {
    message.error(err instanceof Error ? err.message : '确认登录失败')
  } finally {
    busyKey.value = null
  }
}

async function handleStartView(item: PlatformAccountItem) {
  busyKey.value = `${item.platform_key}:view`
  try {
    const res = await startPlatformView(item.platform_key)
    message.info(res.message)
    await loadAccounts(true)
  } catch (err) {
    message.error(err instanceof Error ? err.message : '打开查看页面失败')
  } finally {
    busyKey.value = null
  }
}

async function handleCloseSession(item: PlatformAccountItem) {
  busyKey.value = `${item.platform_key}:close`
  try {
    const res = await closePlatformSession(item.platform_key)
    message.info(res.message)
    await loadAccounts(true)
  } catch (err) {
    message.error(err instanceof Error ? err.message : '关闭窗口失败')
  } finally {
    busyKey.value = null
  }
}

onMounted(() => {
  loadAccounts(false)
})

onBeforeUnmount(() => {
  if (pollTimerId !== undefined) {
    window.clearInterval(pollTimerId)
  }
})
</script>

<template>
  <NSpace vertical :size="20">
    <div class="page-head">
      <div>
        <h2 class="page-title">登录管理</h2>
        <NText depth="3">
          所有平台共用本地持久化浏览器目录保存 Cookies 与登录态，采集时自动复用、无需重复登录
        </NText>
      </div>
      <NButton secondary :loading="loading" @click="loadAccounts(false)">刷新状态</NButton>
    </div>

    <NAlert v-if="errorText" type="error" :title="errorText" />

    <NSpin :show="loading && accounts.length === 0">
      <NGrid :cols="3" :x-gap="16" :y-gap="16" responsive="screen" item-responsive>
        <NGi v-for="item in accounts" :key="item.platform_key" span="3 m:3 l:1">
          <NCard :bordered="false" class="account-card">
            <div class="card-top">
              <div class="platform-identity">
                <div
                  class="platform-avatar"
                  :style="{ backgroundColor: platformAccent(item.platform_key).bg }"
                >
                  {{ platformAccent(item.platform_key).label }}
                </div>
                <div>
                  <div class="platform-name">{{ item.name }}</div>
                  <div class="platform-domain">{{ domainLabel(item.site_url) }}</div>
                </div>
              </div>
              <NTag size="small" :bordered="false" :type="statusBadge(item).type">
                {{ statusBadge(item).label }}
              </NTag>
            </div>

            <div class="meta-box">
              <div class="meta-row">
                <span class="meta-label">目标网站</span>
                <span class="meta-value">{{ item.site_url }}</span>
              </div>
              <div class="meta-row">
                <span class="meta-label">上次登录时间</span>
                <span class="meta-value time-val">
                  {{ item.last_login_display ? `${item.last_login_display} (UTC+8)` : '尚未登录' }}
                </span>
              </div>
              <div class="meta-row">
                <span class="meta-label">会话目录</span>
                <code class="meta-code">{{ item.profile_dir }}</code>
              </div>
            </div>

            <!-- 登录中提示 -->
            <NAlert
              v-if="item.active_mode === 'login'"
              type="warning"
              :show-icon="false"
              class="step-tip"
            >
              {{
                item.browser_open
                  ? `已在内置浏览器打开 ${domainLabel(item.site_url)}，请完成登录后点击下方「确认登录」保存登录状态。`
                  : '检测到浏览器窗口已关闭，如已完成登录请点击「确认登录」记录登录状态，否则点击「取消」。'
              }}
            </NAlert>

            <!-- 查看中提示 -->
            <NAlert
              v-else-if="item.active_mode === 'view'"
              type="info"
              :show-icon="false"
              class="step-tip"
            >
              正在浏览器中访问 {{ domainLabel(item.site_url) }}，可直接确认当前是否处于登录状态。
            </NAlert>

            <!-- 操作区 -->
            <div class="card-actions">
              <template v-if="item.active_mode === 'login'">
                <NButton
                  type="primary"
                  :loading="busyKey === `${item.platform_key}:confirm`"
                  @click="handleConfirmLogin(item)"
                >
                  确认登录
                </NButton>
                <NButton
                  secondary
                  :loading="busyKey === `${item.platform_key}:close`"
                  @click="handleCloseSession(item)"
                >
                  取消
                </NButton>
              </template>

              <template v-else-if="item.active_mode === 'view'">
                <NButton
                  type="warning"
                  secondary
                  :loading="busyKey === `${item.platform_key}:close`"
                  @click="handleCloseSession(item)"
                >
                  关闭查看窗口
                </NButton>
              </template>

              <template v-else>
                <NButton
                  type="primary"
                  :disabled="browserBusy"
                  :loading="busyKey === `${item.platform_key}:login`"
                  @click="handleStartLogin(item)"
                >
                  登录
                </NButton>
                <NButton
                  secondary
                  :disabled="browserBusy"
                  :loading="busyKey === `${item.platform_key}:view`"
                  @click="handleStartView(item)"
                >
                  查看
                </NButton>
              </template>
            </div>
          </NCard>
        </NGi>
      </NGrid>
    </NSpin>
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

.account-card {
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.06);
  transition: box-shadow 0.15s ease;
}

.account-card:hover {
  box-shadow: 0 6px 18px rgba(15, 23, 42, 0.08);
}

.card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
}

.platform-identity {
  display: flex;
  align-items: center;
  gap: 12px;
}

.platform-avatar {
  width: 40px;
  height: 40px;
  border-radius: 10px;
  color: #ffffff;
  font-size: 18px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.platform-name {
  font-size: 16px;
  font-weight: 600;
  color: #111827;
}

.platform-domain {
  font-size: 12px;
  color: #6b7280;
}

.meta-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border-radius: 8px;
  background-color: #f8fafc;
  border: 1px solid #eef2f7;
  margin-bottom: 14px;
}

.meta-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 13px;
}

.meta-label {
  color: #6b7280;
  flex-shrink: 0;
}

.meta-value {
  color: #1f2937;
  font-weight: 500;
  text-align: right;
  word-break: break-all;
}

.time-val {
  font-variant-numeric: tabular-nums;
}

.meta-code {
  font-size: 12px;
  color: #374151;
}

.step-tip {
  margin-bottom: 14px;
  font-size: 12.5px;
}

.card-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
</style>
