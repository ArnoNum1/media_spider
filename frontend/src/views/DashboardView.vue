<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  NAlert,
  NButton,
  NCard,
  NEmpty,
  NGi,
  NGrid,
  NSpace,
  NSpin,
  NStatistic,
  NTable,
  NTag,
  NText,
  useMessage,
} from 'naive-ui'

import { fetchDashboardStats, type DashboardStatsResponse } from '@/api/system'

const router = useRouter()
const message = useMessage()

const loading = ref(false)
const errorText = ref('')
const stats = ref<DashboardStatsResponse | null>(null)

function formatDuration(seconds: number): string {
  if (!seconds || seconds <= 0) return '0 秒'
  if (seconds < 60) return `${seconds.toFixed(1)} 秒`
  const mins = Math.floor(seconds / 60)
  const rem = Math.round(seconds % 60)
  if (mins < 60) return rem > 0 ? `${mins} 分 ${rem} 秒` : `${mins} 分钟`
  const hours = Math.floor(mins / 60)
  const remMins = mins % 60
  return remMins > 0 ? `${hours} 小时 ${remMins} 分` : `${hours} 小时`
}

const savedTimeLabel = computed(() => {
  const mins = stats.value?.estimated_saved_minutes ?? 0
  if (mins <= 0) return '0 分钟'
  if (mins < 60) return `${mins.toFixed(1)} 分钟`
  const hours = Math.floor(mins / 60)
  const remMins = Math.round(mins % 60)
  return remMins > 0 ? `${hours} 小时 ${remMins} 分钟` : `${hours} 小时`
})

const avgRowsPerRun = computed(() => {
  const runs = stats.value?.total_executions ?? 0
  const rows = stats.value?.total_collected_rows ?? 0
  if (runs <= 0) return '0'
  return (rows / runs).toFixed(1)
})

function statusMeta(status: string): { label: string; type: 'success' | 'error' | 'info' | 'warning' } {
  switch (status) {
    case 'success':
      return { label: '成功', type: 'success' }
    case 'failed':
      return { label: '失败', type: 'error' }
    case 'running':
      return { label: '采集中', type: 'info' }
    default:
      return { label: status || '等待中', type: 'warning' }
  }
}

async function loadStats(showToast = false) {
  loading.value = true
  errorText.value = ''
  try {
    stats.value = await fetchDashboardStats()
    if (showToast) {
      message.success('采集业务统计已刷新')
    }
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '无法加载采集统计数据'
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  loadStats(false)
})
</script>

<template>
  <NSpace vertical :size="20">
    <div class="page-head">
      <div>
        <h2 class="page-title">仪表盘</h2>
        <NText depth="3">数据来源：本地执行记录表 · 实时汇总采集产出与人工提效成果</NText>
      </div>
      <NSpace>
        <NButton secondary :loading="loading" @click="loadStats(true)">刷新统计</NButton>
        <NButton type="primary" @click="router.push('/collect')">前往自动化采集</NButton>
      </NSpace>
    </div>

    <NAlert v-if="errorText" type="error" :title="errorText">
      请确认本地后端服务正常运行，然后点击「刷新统计」重试。
    </NAlert>

    <NSpin :show="loading && !stats">
      <NSpace vertical :size="20">
        <!-- 提效成果总览 -->
        <NCard :bordered="false" class="hero-card">
          <div class="hero-inner">
            <div>
              <div class="hero-eyebrow">累计提效估算</div>
              <div class="hero-value">{{ savedTimeLabel }}</div>
              <div class="hero-desc">
                按人工翻页并整理记录约 {{ stats?.manual_seconds_per_row ?? 15 }} 秒/条折算，扣除工具实际执行耗时（{{
                  formatDuration(stats?.total_duration_seconds ?? 0)
                }}）
              </div>
            </div>
            <div class="hero-side">
              <div class="hero-mini">
                <div class="hero-mini-label">今日执行次数</div>
                <div class="hero-mini-value">{{ stats?.today_executions ?? 0 }} 次</div>
              </div>
              <div class="hero-divider" />
              <div class="hero-mini">
                <div class="hero-mini-label">今日采集行数</div>
                <div class="hero-mini-value">
                  {{ (stats?.today_collected_rows ?? 0).toLocaleString() }} 行
                </div>
              </div>
              <div class="hero-divider" />
              <div class="hero-mini">
                <div class="hero-mini-label">单次均产</div>
                <div class="hero-mini-value">{{ avgRowsPerRun }} 行/次</div>
              </div>
            </div>
          </div>
        </NCard>

        <!-- 核心业务指标卡片 -->
        <NGrid :cols="4" :x-gap="16" :y-gap="16" responsive="screen" item-responsive>
          <NGi span="4 m:2 l:1">
            <NCard size="small" :bordered="false" class="metric-card">
              <NStatistic label="总执行次数" :value="stats?.total_executions ?? 0">
                <template #suffix>次</template>
              </NStatistic>
              <div class="metric-sub">
                成功 {{ stats?.success_executions ?? 0 }} 次 · 失败 {{ stats?.failed_executions ?? 0 }} 次
              </div>
            </NCard>
          </NGi>

          <NGi span="4 m:2 l:1">
            <NCard size="small" :bordered="false" class="metric-card">
              <NStatistic label="累计采集数据行数" :value="stats?.total_collected_rows ?? 0">
                <template #suffix>行</template>
              </NStatistic>
              <div class="metric-sub">
                今日新增 {{ (stats?.today_collected_rows ?? 0).toLocaleString() }} 行
              </div>
            </NCard>
          </NGi>

          <NGi span="4 m:2 l:1">
            <NCard size="small" :bordered="false" class="metric-card">
              <NStatistic
                label="平均单次耗时"
                :value="formatDuration(stats?.avg_duration_seconds ?? 0)"
              />
              <div class="metric-sub">
                累计运行 {{ formatDuration(stats?.total_duration_seconds ?? 0) }}
              </div>
            </NCard>
          </NGi>

          <NGi span="4 m:2 l:1">
            <NCard size="small" :bordered="false" class="metric-card">
              <NStatistic label="执行成功率" :value="(stats?.success_rate ?? 0).toFixed(1)">
                <template #suffix>%</template>
              </NStatistic>
              <div class="metric-sub">统计口径：成功任务数 / 总执行次数</div>
            </NCard>
          </NGi>
        </NGrid>

        <!-- 下半区：按插件统计 & 最近执行记录 -->
        <NGrid :cols="2" :x-gap="16" :y-gap="16" responsive="screen" item-responsive>
          <NGi span="2 l:1">
            <NCard title="各插件采集产出统计" :bordered="false" class="section-card">
              <NTable
                v-if="stats && stats.plugin_breakdown.length > 0"
                :bordered="false"
                :single-line="false"
                size="small"
              >
                <thead>
                  <tr>
                    <th>插件名称</th>
                    <th>执行次数</th>
                    <th>累计行数</th>
                    <th>平均耗时</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="item in stats.plugin_breakdown" :key="item.plugin_name">
                    <td>{{ item.plugin_name }}</td>
                    <td>{{ item.executions }}</td>
                    <td>{{ item.collected_rows.toLocaleString() }}</td>
                    <td>{{ formatDuration(item.avg_duration_seconds) }}</td>
                  </tr>
                </tbody>
              </NTable>
              <NEmpty
                v-else
                description="暂无采集数据，完成首次采集任务后将按插件自动统计"
                style="padding: 36px 0"
              />
            </NCard>
          </NGi>

          <NGi span="2 l:1">
            <NCard title="最近执行记录" :bordered="false" class="section-card">
              <template #header-extra>
                <NButton text type="primary" size="small" @click="router.push('/records')">
                  查看全部
                </NButton>
              </template>

              <NTable
                v-if="stats && stats.recent_records.length > 0"
                :bordered="false"
                :single-line="false"
                size="small"
              >
                <thead>
                  <tr>
                    <th>插件</th>
                    <th>状态</th>
                    <th>采集行数</th>
                    <th>耗时</th>
                    <th>开始时间 (UTC+8)</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="rec in stats.recent_records" :key="rec.id">
                    <td>{{ rec.plugin_name }}</td>
                    <td>
                      <NTag size="small" :bordered="false" :type="statusMeta(rec.status).type">
                        {{ statusMeta(rec.status).label }}
                      </NTag>
                    </td>
                    <td>{{ rec.collected_rows.toLocaleString() }}</td>
                    <td>{{ formatDuration(rec.duration_seconds) }}</td>
                    <td class="time-cell">{{ rec.started_at.replace('T', ' ').slice(0, 19) }}</td>
                  </tr>
                </tbody>
              </NTable>
              <NEmpty
                v-else
                description="执行记录表暂无数据"
                style="padding: 36px 0"
              />
            </NCard>
          </NGi>
        </NGrid>
      </NSpace>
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

.hero-card {
  background: linear-gradient(135deg, #1664ff 0%, #1d4ed8 100%);
  color: #ffffff;
  box-shadow: 0 6px 20px rgba(22, 100, 255, 0.16);
}

.hero-inner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 24px;
}

.hero-eyebrow {
  font-size: 13px;
  opacity: 0.85;
  margin-bottom: 4px;
}

.hero-value {
  font-size: 32px;
  font-weight: 700;
  line-height: 1.2;
  letter-spacing: 0.3px;
}

.hero-desc {
  margin-top: 6px;
  font-size: 12px;
  opacity: 0.82;
}

.hero-side {
  display: flex;
  align-items: center;
  gap: 20px;
  padding: 12px 20px;
  border-radius: 10px;
  background-color: rgba(255, 255, 255, 0.12);
}

.hero-mini-label {
  font-size: 12px;
  opacity: 0.82;
}

.hero-mini-value {
  margin-top: 2px;
  font-size: 18px;
  font-weight: 600;
}

.hero-divider {
  width: 1px;
  height: 28px;
  background-color: rgba(255, 255, 255, 0.25);
}

.metric-card {
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
}

.metric-sub {
  margin-top: 8px;
  font-size: 12px;
  color: #6b7280;
}

.section-card {
  height: 100%;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
}

.time-cell {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
</style>
