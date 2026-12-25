<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NConfigProvider,
  NLayout,
  NLayoutContent,
  NLayoutHeader,
  NMenu,
  NMessageProvider,
  NSpace,
  NTag,
  dateZhCN,
  zhCN,
  type GlobalThemeOverrides,
  type MenuOption,
} from 'naive-ui'

import { fetchHealth, type HealthResponse } from '@/api/system'

const route = useRoute()
const router = useRouter()

const health = ref<HealthResponse | null>(null)
const connectionState = ref<'loading' | 'online' | 'offline'>('loading')
let healthTimerId: number | undefined
let wsReconnectTimerId: number | undefined
let lifecycleWs: WebSocket | null = null
let isPageClosing = false
const clientId =
  typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `tab-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`

const themeOverrides: GlobalThemeOverrides = {
  common: {
    primaryColor: '#1664ff',
    primaryColorHover: '#3b82f6',
    primaryColorPressed: '#1d4ed8',
    primaryColorSuppl: '#1664ff',
    borderRadius: '8px',
  },
  Card: {
    borderRadius: '12px',
  },
}

const navOptions: MenuOption[] = [
  { label: '仪表盘', key: '/dashboard' },
  { label: '自动化采集', key: '/collect' },
  { label: '执行记录', key: '/records' },
  { label: '登录管理', key: '/accounts' },
]

const activeNav = computed(() => {
  const matched = navOptions.find((item) => item.key === route.path)
  return (matched?.key as string) || '/dashboard'
})

const statusTagType = computed(() => {
  if (connectionState.value === 'online') return 'success'
  if (connectionState.value === 'offline') return 'error'
  return 'warning'
})

const statusText = computed(() => {
  if (connectionState.value === 'online') return '后端在线'
  if (connectionState.value === 'offline') return '后端离线'
  return '检测中'
})

function handleNavSelect(key: string) {
  if (key !== route.path) {
    router.push(key)
  }
}

async function pollHealth() {
  try {
    health.value = await fetchHealth()
    connectionState.value = health.value.status === 'ok' ? 'online' : 'offline'
  } catch {
    connectionState.value = 'offline'
  }
}

function connectLifecycleSocket() {
  if (isPageClosing) return
  if (lifecycleWs && (lifecycleWs.readyState === WebSocket.OPEN || lifecycleWs.readyState === WebSocket.CONNECTING)) {
    return
  }

  const wsProto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const wsUrl = `${wsProto}//${window.location.host}/api/lifecycle/ws?client_id=${encodeURIComponent(clientId)}`
  try {
    const ws = new WebSocket(wsUrl)
    lifecycleWs = ws
    ws.onclose = () => {
      if (lifecycleWs === ws) {
        lifecycleWs = null
      }
      if (!isPageClosing) {
        wsReconnectTimerId = window.setTimeout(connectLifecycleSocket, 1500)
      }
    }
    ws.onerror = () => {
      // onclose will handle reconnect if page is still open.
    }
  } catch {
    if (!isPageClosing) {
      wsReconnectTimerId = window.setTimeout(connectLifecycleSocket, 1500)
    }
  }
}

function handlePageClose() {
  isPageClosing = true
  if (wsReconnectTimerId !== undefined) {
    window.clearTimeout(wsReconnectTimerId)
    wsReconnectTimerId = undefined
  }
  if (lifecycleWs) {
    try {
      lifecycleWs.close(1000, 'page_closed')
    } catch {
      // Ignore close error.
    }
    lifecycleWs = null
  }
}

onMounted(() => {
  pollHealth()
  connectLifecycleSocket()
  healthTimerId = window.setInterval(pollHealth, 15000)
  window.addEventListener('pagehide', handlePageClose)
  window.addEventListener('beforeunload', handlePageClose)
})

onBeforeUnmount(() => {
  if (healthTimerId !== undefined) {
    window.clearInterval(healthTimerId)
  }
  window.removeEventListener('pagehide', handlePageClose)
  window.removeEventListener('beforeunload', handlePageClose)
  handlePageClose()
})
</script>

<template>
  <NConfigProvider :locale="zhCN" :date-locale="dateZhCN" :theme-overrides="themeOverrides">
    <NMessageProvider>
      <NLayout class="app-shell">
        <NLayoutHeader bordered class="app-header">
          <div class="header-inner">
            <div class="brand" @click="handleNavSelect('/dashboard')">
              <div class="brand-logo" aria-hidden="true">
                <svg viewBox="0 0 24 24" width="20" height="20" fill="none">
                  <rect x="3" y="3" width="18" height="18" rx="5" fill="#1664FF" />
                  <path
                    d="M8 14.5L10.8 11.7L13 13.8L16.5 9.5"
                    stroke="white"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                  />
                </svg>
              </div>
              <span class="brand-title">{{ health?.app_name || '舆情采集工作台' }}</span>
              <NTag size="small" :bordered="false" type="info">
                v{{ health?.version || '0.3.0' }}
              </NTag>
            </div>

            <div class="nav-center">
              <NMenu
                mode="horizontal"
                :value="activeNav"
                :options="navOptions"
                @update:value="handleNavSelect"
              />
            </div>

            <NSpace align="center" :size="10" class="header-status">
              <NTag size="small" round :type="statusTagType" :bordered="false">
                {{ statusText }}
              </NTag>
              <span v-if="health?.server_time_display" class="server-clock">
                {{ health.server_time_display }} (UTC+8)
              </span>
            </NSpace>
          </div>
        </NLayoutHeader>

        <NLayoutContent class="app-content">
          <div class="page-container">
            <RouterView />
          </div>
        </NLayoutContent>
      </NLayout>
    </NMessageProvider>
  </NConfigProvider>
</template>

<style scoped>
.app-shell {
  min-height: 100vh;
  background-color: #f5f7fb;
}

.app-header {
  position: sticky;
  top: 0;
  z-index: 20;
  background-color: #ffffff;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
}

.header-inner {
  max-width: 1240px;
  margin: 0 auto;
  height: 60px;
  padding: 0 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  cursor: pointer;
  flex-shrink: 0;
}

.brand-logo {
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.brand-title {
  font-size: 16px;
  font-weight: 600;
  color: #111827;
  letter-spacing: 0.2px;
}

.nav-center {
  flex: 1;
  display: flex;
  justify-content: center;
  min-width: 0;
}

.header-status {
  flex-shrink: 0;
}

.server-clock {
  font-size: 12px;
  color: #6b7280;
  font-variant-numeric: tabular-nums;
}

.app-content {
  background-color: transparent;
}

.page-container {
  max-width: 1240px;
  margin: 0 auto;
  padding: 24px;
}
</style>
