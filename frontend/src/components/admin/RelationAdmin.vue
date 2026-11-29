<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, reactive, ref } from 'vue'

import { createPolicyRelation } from '@/api/admin'
import type { PolicyRelationResponse } from '@/api/admin'
import { listPolicies } from '@/api/policies'
import type { PolicyListItem, RelationType } from '@/api/policies'
import { RELATION_TYPE_LABELS, errorMessage } from '@/utils/display'

const emit = defineEmits<{
  changed: []
}>()

interface RelationOption {
  value: RelationType
  label: string
  hint: string
}

const relationOptions: RelationOption[] = [
  { value: 'repeals', label: RELATION_TYPE_LABELS.repeals, hint: '新版废止旧版，旧版自动标记为已废止' },
  { value: 'amends', label: RELATION_TYPE_LABELS.amends, hint: '新版对旧版作出修订，保留旧版状态' },
  { value: 'supersedes', label: RELATION_TYPE_LABELS.supersedes, hint: '新版替代旧版，人工确认效力状态' },
]

const policies = ref<PolicyListItem[]>([])
const loading = ref(false)
const loadError = ref('')

const form = reactive<{
  new_doc_id: number | null
  old_doc_id: number | null
  relation_type: RelationType
  evidence_clause: string
}>({
  new_doc_id: null,
  old_doc_id: null,
  relation_type: 'repeals',
  evidence_clause: '',
})

const submitting = ref(false)
const submitError = ref('')
const result = ref<PolicyRelationResponse | null>(null)

onMounted(() => {
  void loadPolicies()
})

async function loadPolicies(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const response = await listPolicies({ page: 1, page_size: 100 })
    policies.value = response.items
  } catch (error) {
    loadError.value = errorMessage(error, '政策列表加载失败')
  } finally {
    loading.value = false
  }
}

function policyLabel(policy: PolicyListItem): string {
  const number = policy.doc_number ? ` · ${policy.doc_number}` : ''
  return `${policy.title}${number}`
}

function swapDocuments(): void {
  const oldValue = form.old_doc_id
  form.old_doc_id = form.new_doc_id
  form.new_doc_id = oldValue
}

async function submit(): Promise<void> {
  submitError.value = ''
  result.value = null
  if (!form.new_doc_id || !form.old_doc_id) {
    submitError.value = '请选择新版与旧版政策'
    return
  }
  if (form.new_doc_id === form.old_doc_id) {
    submitError.value = '新版与旧版不能是同一份政策'
    return
  }
  submitting.value = true
  try {
    result.value = await createPolicyRelation({
      new_doc_id: form.new_doc_id,
      old_doc_id: form.old_doc_id,
      relation_type: form.relation_type,
      evidence_clause: form.evidence_clause.trim() || null,
    })
    ElMessage.success(result.value.message)
    emit('changed')
  } catch (error) {
    submitError.value = errorMessage(error, '版本关系登记失败')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="relation-admin">
    <section class="relation-panel surface">
      <div class="panel-heading">
        <h2>版本关系登记</h2>
        <span class="panel-kicker">repeals / amends / supersedes</span>
      </div>

      <div class="relation-body">
        <div class="rule-strip">
          <span class="rule-mark" aria-hidden="true">链</span>
          <p>
            关系只用于版本治理与对比，不改变原文内容。登记
            <strong>repeals</strong> 时，旧版会自动标记为已废止，并同步条款片段效力元数据。
          </p>
        </div>

        <p v-if="loadError" class="form-error">{{ loadError }}</p>

        <div class="relation-types">
          <button
            v-for="option in relationOptions"
            :key="option.value"
            type="button"
            class="relation-type"
            :class="{ active: form.relation_type === option.value }"
            @click="form.relation_type = option.value"
          >
            <strong>{{ option.label }}</strong>
            <span>{{ option.value }}</span>
            <small>{{ option.hint }}</small>
          </button>
        </div>

        <div class="document-pair">
          <label class="form-field">
            <span>新版政策</span>
            <el-select
              v-model="form.new_doc_id"
              filterable
              clearable
              :loading="loading"
              placeholder="选择新版政策"
            >
              <el-option
                v-for="policy in policies"
                :key="policy.id"
                :label="policyLabel(policy)"
                :value="policy.id"
              />
            </el-select>
          </label>

          <button type="button" class="swap-button" title="交换新旧版本" @click="swapDocuments">
            ⇄
          </button>

          <label class="form-field">
            <span>旧版政策</span>
            <el-select
              v-model="form.old_doc_id"
              filterable
              clearable
              :loading="loading"
              placeholder="选择旧版政策"
            >
              <el-option
                v-for="policy in policies"
                :key="policy.id"
                :label="policyLabel(policy)"
                :value="policy.id"
              />
            </el-select>
          </label>
        </div>

        <label class="form-field is-wide">
          <span>废止 / 修订依据条款</span>
          <el-input
            v-model="form.evidence_clause"
            type="textarea"
            :rows="4"
            maxlength="5000"
            resize="none"
            placeholder="粘贴附则原文，例如：自本办法施行之日起，原《……》同时废止。"
          />
        </label>

        <p v-if="submitError" class="form-error">{{ submitError }}</p>

        <div class="form-actions">
          <el-button type="primary" :loading="submitting" @click="submit">
            保存版本关系
          </el-button>
        </div>

        <div v-if="result" class="relation-result">
          <div class="result-head">
            <span class="status-tag is-active">已保存</span>
            <strong>{{ result.message }}</strong>
          </div>
          <div class="result-track">
            <div class="result-node">
              <span>旧版 · {{ result.old_status }}</span>
              <strong>{{ result.relation.old_title }}</strong>
              <small>{{ result.relation.old_doc_number ?? '未标注文号' }}</small>
            </div>
            <div class="result-arrow">
              {{ RELATION_TYPE_LABELS[result.relation.relation_type] }} →
            </div>
            <div class="result-node is-new">
              <span>新版 · {{ result.new_status }}</span>
              <strong>{{ result.relation.new_title }}</strong>
              <small>{{ result.relation.new_doc_number ?? '未标注文号' }}</small>
            </div>
          </div>
          <p v-if="result.relation.evidence_clause" class="result-evidence">
            依据：{{ result.relation.evidence_clause }}
          </p>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.relation-panel {
  overflow: hidden;
}

.panel-heading > h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 17px;
  font-weight: 600;
}

.relation-body {
  padding: 16px;
}

.rule-strip {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 12px;
  background: rgba(25, 36, 31, 0.035);
  border-left: 2px solid var(--gold);
}

.rule-mark {
  display: grid;
  flex: 0 0 auto;
  width: 23px;
  height: 23px;
  color: var(--surface-strong);
  background: var(--gold);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 10px;
  place-items: center;
}

.rule-strip p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 9px;
  line-height: 1.8;
}

.rule-strip strong {
  color: var(--ink);
  font-family: Consolas, monospace;
  font-size: 9px;
}

.relation-types {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  margin-top: 14px;
}

.relation-type {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 11px 12px;
  text-align: left;
  background: rgba(255, 253, 248, 0.6);
  border: 1px solid var(--line);
  border-left: 2px solid var(--line-strong);
  cursor: pointer;
  transition:
    border-color 0.18s ease,
    background-color 0.18s ease;
}

.relation-type:hover {
  border-color: var(--line-strong);
}

.relation-type.active {
  background: rgba(159, 49, 40, 0.045);
  border-color: rgba(159, 49, 40, 0.3);
  border-left-color: var(--cinnabar);
}

.relation-type strong {
  font-family: var(--font-display);
  font-size: 13px;
  font-weight: 600;
}

.relation-type span {
  color: var(--cinnabar);
  font-family: Consolas, monospace;
  font-size: 8px;
}

.relation-type small {
  color: var(--ink-faint);
  font-size: 8px;
  line-height: 1.6;
}

.document-pair {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 34px minmax(0, 1fr);
  gap: 8px;
  align-items: end;
  margin-top: 16px;
}

.swap-button {
  height: 33px;
  color: var(--cinnabar);
  background: transparent;
  border: 1px solid var(--line);
  border-radius: 2px;
  font-size: 16px;
  cursor: pointer;
}

.swap-button:hover {
  background: rgba(159, 49, 40, 0.04);
  border-color: var(--cinnabar-soft);
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: 12px;
}

.document-pair .form-field {
  margin-top: 0;
}

.form-field > span {
  color: var(--ink-faint);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.07em;
}

.form-field.is-wide {
  margin-top: 14px;
}

.form-error {
  padding: 8px 10px;
  margin: 12px 0 0;
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.04);
  border-left: 2px solid var(--cinnabar);
  font-size: 9px;
}

.form-actions {
  display: flex;
  justify-content: flex-end;
  padding-top: 13px;
  margin-top: 13px;
  border-top: 1px solid var(--line);
}

.relation-result {
  padding: 13px;
  margin-top: 15px;
  background: rgba(81, 107, 89, 0.045);
  border: 1px solid rgba(81, 107, 89, 0.22);
}

.result-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.result-head strong {
  font-family: var(--font-display);
  font-size: 13px;
  font-weight: 600;
}

.result-track {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 70px minmax(0, 1fr);
  gap: 8px;
  align-items: center;
}

.result-node {
  padding: 8px 9px;
  background: rgba(255, 253, 248, 0.7);
  border: 1px solid var(--line);
  border-left: 2px solid var(--line-strong);
}

.result-node.is-new {
  border-left-color: var(--cinnabar);
}

.result-node span {
  display: block;
  margin-bottom: 2px;
  color: var(--ink-faint);
  font-size: 8px;
}

.result-node strong {
  display: block;
  font-family: var(--font-display);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.5;
}

.result-node small {
  color: var(--ink-faint);
  font-size: 8px;
}

.result-arrow {
  color: var(--cinnabar);
  font-size: 9px;
  text-align: center;
}

.result-evidence {
  padding-top: 8px;
  margin: 9px 0 0;
  color: var(--ink-faint);
  border-top: 1px dashed var(--line);
  font-size: 9px;
  line-height: 1.7;
}

@media (max-width: 760px) {
  .relation-types {
    grid-template-columns: 1fr;
  }

  .document-pair {
    grid-template-columns: 1fr;
  }

  .swap-button {
    justify-self: end;
    width: 36px;
  }

  .result-track {
    grid-template-columns: 1fr;
  }

  .result-arrow {
    text-align: left;
  }
}
</style>
