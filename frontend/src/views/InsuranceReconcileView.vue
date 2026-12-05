<template>
  <section class="page" data-module="insurance-reconcile">
    <header class="page-head">
      <div>
        <h2>保险核对</h2>
        <p class="page-desc">
          缺保时先出缺保核对单：外借可继续整理交接材料，正式借出与正式延期只在实际承保的期限内办成。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="reload" type="button" @click="reload">刷新</button>
      </div>
    </header>

    <p v-if="state === 'error'" role="alert" class="error-text">
      保险核对数据读取失败。 <button class="btn" type="button" @click="reload">重试</button>
    </p>
    <p v-else-if="state === 'loading'" role="status">正在读取保险核对台账…</p>

    <template v-else>
      <div class="stat-row">
        <article class="stat-card">
          <span class="stat-label">核对单总数</span>
          <strong class="stat-value">{{ overview.case_count }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">未结束核对</span>
          <strong class="stat-value" style="color:#b45309">{{ overview.open_cases }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">已采用依据</span>
          <strong class="stat-value">{{ overview.adopted_cases }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">唯一有效费用</span>
          <strong class="stat-value">{{ overview.effective_fee_count }}</strong>
        </article>
        <article class="stat-card">
          <span class="stat-label">已结案</span>
          <strong class="stat-value" style="color:#15803d">{{ overview.closed_cases }}</strong>
        </article>
      </div>

      <div v-if="!cases.length" class="empty-state">暂无缺保核对单</div>

      <article v-for="gapCase in cases" :key="String(gapCase.id)" class="recon-case"
               :data-testid="`case-${gapCase.id}`">
        <header class="recon-case-head">
          <div>
            <strong>{{ gapCase['核对单号'] }}</strong>
            <span class="recon-chip">{{ gapCase['核对状态'] }}</span>
          </div>
          <div class="recon-case-meta">
            <span>{{ gapCase['藏品编号'] }} {{ gapCase['藏品名称'] }}</span>
            <span>{{ gapCase['借用单位'] }}</span>
            <span>缺口 {{ fmtPeriod(gapCase['缺口区间']) }}（{{ gapCase['缺口天数'] }} 天）</span>
          </div>
        </header>

        <div v-if="detailFor(gapCase.id)" class="recon-grid">
          <!-- 缺保核对单 -->
          <section class="recon-panel">
            <h4>缺保核对单</h4>
            <dl class="recon-dl">
              <dt>待补单号</dt><dd>{{ checklistFor(gapCase.id)['待补单号'] }}</dd>
              <dt>原保险区间</dt><dd>{{ fmtPeriod(checklistFor(gapCase.id)['原保险区间']) }}</dd>
              <dt>缺口区间</dt><dd>{{ fmtPeriod(checklistFor(gapCase.id)['缺口区间']) }}</dd>
              <dt>保额要求</dt><dd>{{ money(checklistFor(gapCase.id)['保额要求']) }}</dd>
            </dl>
            <h5>可继续办理</h5>
            <ul class="recon-list">
              <li v-for="item in checklistFor(gapCase.id)['可继续办理']" :key="item['事项']">
                <strong>{{ item['事项'] }}</strong>：{{ item['说明'] }}
              </li>
            </ul>
            <h5>暂不可办理</h5>
            <ul class="recon-list muted">
              <li v-for="item in checklistFor(gapCase.id)['暂不可办理']" :key="item['事项']">
                <strong>{{ item['事项'] }}</strong>：{{ item['说明'] }}
              </li>
            </ul>
          </section>

          <!-- 承保证明 -->
          <section class="recon-panel">
            <h4>承保证明（按回执编号幂等核销）</h4>
            <table class="data-table recon-table">
              <thead>
                <tr>
                  <th>回执编号</th><th>保险公司</th><th>来源</th><th>承保区间</th>
                  <th>保费</th><th>记账</th><th>采用</th><th>重投</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="receipt in receiptsFor(gapCase.id)" :key="String(receipt.id)">
                  <td>{{ receipt['回执编号'] }}</td>
                  <td>{{ receipt['保险公司'] }}</td>
                  <td>{{ receipt['来源方'] }}</td>
                  <td>{{ fmtPeriod(receipt['承保区间']) }}</td>
                  <td>{{ money(receipt['保费金额']) }}</td>
                  <td>{{ receipt['记账状态'] }}</td>
                  <td :class="receipt['采用状态'] === '已采用' ? 'ok' : 'muted'">
                    {{ receipt['采用状态'] }}
                  </td>
                  <td>{{ receipt['重复投递次数'] }}</td>
                </tr>
              </tbody>
            </table>

            <form class="recon-form" @submit.prevent="submitReceipt(gapCase.id)">
              <label>
                <span>回执编号</span>
                <input v-model="drafts[gapCase.id].回执编号" :data-testid="`receipt-no-${gapCase.id}`"
                       placeholder="RCPT-NEW-0001" />
              </label>
              <label>
                <span>保险公司</span>
                <input v-model="drafts[gapCase.id].保险公司" placeholder="中国太平洋保险" />
              </label>
              <label>
                <span>来源方</span>
                <select v-model="drafts[gapCase.id].来源方">
                  <option>原承保公司</option>
                  <option>新承保公司</option>
                </select>
              </label>
              <label>
                <span>承保开始</span>
                <input v-model="drafts[gapCase.id].承保开始" type="date" />
              </label>
              <label>
                <span>承保结束</span>
                <input v-model="drafts[gapCase.id].承保结束" type="date" />
              </label>
              <label>
                <span>保险金额</span>
                <input v-model="drafts[gapCase.id].保险金额" type="number" min="0" />
              </label>
              <label>
                <span>保费金额</span>
                <input v-model="drafts[gapCase.id].保费金额" type="number" min="0" />
              </label>
              <button class="btn primary" :data-testid="`submit-receipt-${gapCase.id}`"
                      type="submit" :disabled="busy">
                {{ busy ? '提交中…' : '接收签返件' }}
              </button>
            </form>
            <p v-if="caseMessage[gapCase.id]" class="recon-note">{{ caseMessage[gapCase.id] }}</p>
          </section>

          <!-- 费用确认 -->
          <section class="recon-panel">
            <h4>费用确认（同一缺口只允许一份有效）</h4>
            <table class="data-table recon-table">
              <thead>
                <tr><th>确认单号</th><th>保险公司</th><th>保费</th><th>状态</th><th>关联回执</th></tr>
              </thead>
              <tbody>
                <tr v-for="fee in feesFor(gapCase.id)" :key="String(fee.id)">
                  <td>{{ fee['确认单号'] }}</td>
                  <td>{{ fee['保险公司'] }}</td>
                  <td>{{ money(fee['保费金额']) }}</td>
                  <td :class="fee['确认状态'] === '有效' ? 'ok' : 'muted'">{{ fee['确认状态'] }}</td>
                  <td>{{ fee['回执编号'] }}</td>
                </tr>
                <tr v-if="!feesFor(gapCase.id).length">
                  <td colspan="5" class="empty-state">暂无费用确认</td>
                </tr>
              </tbody>
            </table>
            <dl class="recon-dl">
              <dt>采用依据</dt>
              <dd>{{ (detailFor(gapCase.id)?.adopted_basis)?.['回执编号'] ?? '尚未采用' }}</dd>
              <dt>盖章险期</dt>
              <dd>{{ fmtPeriod(detailFor(gapCase.id)?.final?.['盖章险期']) || '未盖章' }}</dd>
              <dt>唯一正式费用</dt>
              <dd>{{ (detailFor(gapCase.id)?.final?.['唯一正式费用'])?.['确认单号'] ?? '未形成' }}</dd>
            </dl>
            <div class="page-actions">
              <button class="btn" type="button" :disabled="busy"
                      @click="adopt(gapCase.id)">采用有效依据</button>
              <button class="btn" type="button" :disabled="busy"
                      @click="finalizeCase(gapCase.id)">结束保险核对</button>
            </div>
          </section>

          <!-- 外借延期与交接材料 -->
          <section class="recon-panel">
            <h4>外借交接与延期</h4>
            <dl class="recon-dl">
              <dt>原借出凭据</dt>
              <dd>{{ loanFor(gapCase.id)?.['借出单号'] }}</dd>
              <dt>原始保险区间</dt>
              <dd>{{ fmtPeriod(loanFor(gapCase.id)?.['原始保险区间']) }}</dd>
              <dt>原交接时间</dt>
              <dd>
                <span v-for="item in (loanFor(gapCase.id)?.['原交接时间'] ?? [])"
                      :key="item['件别']" class="recon-chip small">
                  {{ item['件别'] }} {{ item['时间'] }}
                </span>
              </dd>
            </dl>

            <form class="recon-form" @submit.prevent="formalExtension(gapCase.id)">
              <label>
                <span>延期至</span>
                <input v-model="extensionDraft[gapCase.id]" type="date" />
              </label>
              <button class="btn primary" type="button" :disabled="busy"
                      @click="formalExtension(gapCase.id)">办理正式延期</button>
            </form>

            <form class="recon-form" @submit.prevent="addHandover(gapCase.id)">
              <label>
                <span>追加交接材料</span>
                <input v-model="handoverDraft[gapCase.id]" placeholder="补保核对说明" />
              </label>
              <button class="btn" type="button" :disabled="busy"
                      @click="addHandover(gapCase.id)">登记材料（缺保也可）</button>
            </form>

            <p class="recon-note">{{ followupFor(gapCase.id)?.['全部结束'] ? '保险核对与延期后续操作均已结束' : '后续操作未结束：' + (followupFor(gapCase.id)?.['待办事项'] ?? []).join('、') }}</p>
          </section>
        </div>
      </article>
    </template>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import { fetchJson, request } from '@/api/client'

type Dict = Record<string, any>

const state = ref<'loading' | 'ready' | 'error'>('loading')
const busy = ref(false)
const overview = ref<Dict>({})
const cases = ref<Dict[]>([])
const details = ref<Record<string, Dict>>({})
const caseMessage = ref<Record<string, string>>({})
const drafts = reactive<Record<string, Dict>>({})
const extensionDraft = reactive<Record<string, string>>({})
const handoverDraft = reactive<Record<string, string>>({})

function blankDraft(): Dict {
  return { 回执编号: '', 保险公司: '', 来源方: '新承保公司',
           承保开始: '', 承保结束: '', 保险金额: '3000000', 保费金额: '' }
}

function detailFor(id: number | string): Dict | undefined {
  return details.value[String(id)]
}
function checklistFor(id: number | string): Dict {
  return detailFor(id)?.['checklist'] ?? {}
}
function receiptsFor(id: number | string): Dict[] {
  return detailFor(id)?.['receipts'] ?? []
}
function feesFor(id: number | string): Dict[] {
  return detailFor(id)?.['fee_confirmations'] ?? []
}
function loanFor(id: number | string): Dict | undefined {
  return detailFor(id)?.['loan_receipt']
}
function followupFor(id: number | string): Dict | undefined {
  return detailFor(id)?.['followup']
}

function fmtPeriod(period: Dict | null | undefined): string {
  if (!period) return '—'
  return `${period.start ?? '?'} 至 ${period.end ?? '?'}`
}
function money(value: unknown): string {
  const n = Number(value ?? 0)
  return n ? `¥${n.toLocaleString('zh-CN')}` : '—'
}

async function post(path: string, body: Dict | undefined): Promise<Dict> {
  const response = await request(path, {
    method: 'POST',
    body: JSON.stringify(body ?? {}),
  })
  const payload = await response.json()
  if (!response.ok) {
    const detail = payload?.detail
    throw new Error(detail?.message ?? payload?.message ?? '操作被拒绝')
  }
  return payload
}

async function loadDetails() {
  const next: Record<string, Dict> = {}
  await Promise.all(cases.value.map(async (item) => {
    const detail = await fetchJson<Dict>(`/api/reconcile/cases/${item.id}`)
    next[String(item.id)] = detail
    if (!drafts[String(item.id)]) drafts[String(item.id)] = blankDraft()
    if (!extensionDraft[String(item.id)]) {
      extensionDraft[String(item.id)] = item['借出期限']?.end ?? ''
    }
    if (!handoverDraft[String(item.id)]) handoverDraft[String(item.id)] = ''
  }))
  details.value = next
}

async function reload() {
  state.value = 'loading'
  try {
    const [board, list] = await Promise.all([
      fetchJson<Dict>('/api/reconcile/overview'),
      fetchJson<Dict>('/api/reconcile/cases'),
    ])
    overview.value = board
    cases.value = list.items ?? []
    await loadDetails()
    state.value = 'ready'
  } catch {
    state.value = 'error'
  }
}

async function submitReceipt(caseId: number | string) {
  busy.value = true
  caseMessage.value[String(caseId)] = ''
  try {
    const draft = drafts[String(caseId)]
    const payload = await post(`/api/reconcile/cases/${caseId}/receipts`, {
      回执编号: draft.回执编号,
      保险公司: draft.保险公司,
      来源方: draft.来源方,
      承保区间: { start: draft.承保开始, end: draft.承保结束 },
      保险金额: Number(draft.保险金额 || 0),
      保费金额: Number(draft.保费金额 || 0),
      记账状态: '未记账',
    })
    caseMessage.value[String(caseId)] = payload.message
    await reload()
  } catch (error) {
    caseMessage.value[String(caseId)] = error instanceof Error ? error.message : '提交失败'
  } finally {
    busy.value = false
  }
}

async function adopt(caseId: number | string) {
  busy.value = true
  try {
    const payload = await post(`/api/reconcile/cases/${caseId}/adopt`, undefined)
    caseMessage.value[String(caseId)] = payload.message
    await reload()
  } catch (error) {
    caseMessage.value[String(caseId)] = error instanceof Error ? error.message : '采用失败'
  } finally {
    busy.value = false
  }
}

async function finalizeCase(caseId: number | string) {
  busy.value = true
  try {
    const payload = await post(`/api/reconcile/cases/${caseId}/finalize`, {})
    caseMessage.value[String(caseId)] = payload.message
    await reload()
  } catch (error) {
    caseMessage.value[String(caseId)] = error instanceof Error ? error.message : '结束核对失败'
  } finally {
    busy.value = false
  }
}

async function formalExtension(caseId: number | string) {
  busy.value = true
  try {
    const loan = loanFor(caseId)
    if (!loan) throw new Error('缺少原借出回执')
    const payload = await post(`/api/reconcile/loan-receipts/${loan.id}/formal-extension`, {
      延期至: extensionDraft[String(caseId)],
    })
    caseMessage.value[String(caseId)] = payload.message +
      `（采用 ${payload.extension?.['采用依据']?.['回执编号']}）`
    await reload()
  } catch (error) {
    caseMessage.value[String(caseId)] = error instanceof Error ? error.message : '延期失败'
  } finally {
    busy.value = false
  }
}

async function addHandover(caseId: number | string) {
  busy.value = true
  try {
    const loan = loanFor(caseId)
    if (!loan) throw new Error('缺少原借出回执')
    const payload = await post(`/api/reconcile/loan-receipts/${loan.id}/handover-materials`, {
      名称: handoverDraft[String(caseId)] || '交接材料',
    })
    caseMessage.value[String(caseId)] = payload.message
    await reload()
  } catch (error) {
    caseMessage.value[String(caseId)] = error instanceof Error ? error.message : '登记失败'
  } finally {
    busy.value = false
  }
}

onMounted(reload)
</script>

<style scoped>
.recon-case {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 16px;
  margin-bottom: 18px;
}
.recon-case-head {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding-bottom: 10px;
  border-bottom: 1px solid #e2e8e4;
}
.recon-case-meta {
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
  color: var(--muted);
  font-size: 13px;
}
.recon-chip {
  display: inline-block;
  margin-left: 8px;
  padding: 2px 9px;
  border-radius: 999px;
  background: #e6ede7;
  font-size: 12px;
}
.recon-chip.small { margin: 0 6px 4px 0; }
.recon-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
  gap: 16px;
  margin-top: 14px;
}
.recon-panel { border: 1px solid #e6ede7; border-radius: 10px; padding: 12px; }
.recon-panel h4 { margin: 0 0 10px; font-size: 15px; }
.recon-panel h5 { margin: 10px 0 4px; font-size: 13px; color: var(--muted); }
.recon-dl { display: grid; grid-template-columns: 110px 1fr; gap: 4px 8px; font-size: 13px; }
.recon-dl dt { color: var(--muted); }
.recon-dl dd { margin: 0; }
.recon-list { margin: 0; padding-left: 18px; font-size: 13px; line-height: 1.7; }
.recon-list.muted { color: var(--muted); }
.recon-table { margin-bottom: 10px; }
.recon-table th, .recon-table td { font-size: 12px; padding: 6px 8px; }
.recon-form {
  display: flex; flex-wrap: wrap; gap: 8px; align-items: flex-end; margin-top: 8px;
}
.recon-form label { display: flex; flex-direction: column; gap: 3px; font-size: 12px; color: var(--muted); }
.recon-form input, .recon-form select {
  padding: 5px 8px; border: 1px solid #9eafa4; border-radius: 6px; font: inherit;
}
.recon-note { font-size: 12px; color: #344e40; margin: 8px 0 0; }
.ok { color: #15803d; font-weight: 600; }
.muted { color: var(--muted); }
</style>
