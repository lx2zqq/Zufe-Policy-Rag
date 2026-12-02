<script setup lang="ts">
withDefaults(
  defineProps<{
    modelValue: string
    placeholder?: string
    width?: string
  }>(),
  {
    placeholder: '搜索',
    width: '300px',
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
  input: []
  search: []
  clear: []
}>()

function handleInput(event: Event): void {
  emit('update:modelValue', (event.target as HTMLInputElement).value)
  emit('input')
}

function handleClear(): void {
  emit('update:modelValue', '')
  emit('clear')
}
</script>

<template>
  <div class="search-box" :style="{ '--search-width': width }">
    <svg viewBox="0 0 18 18" aria-hidden="true">
      <circle cx="8" cy="8" r="4.6" fill="none" stroke="currentColor" stroke-width="1.4" />
      <path
        d="m11.6 11.6 3 3"
        fill="none"
        stroke="currentColor"
        stroke-linecap="round"
        stroke-width="1.4"
      />
    </svg>
    <input
      :value="modelValue"
      type="search"
      :placeholder="placeholder"
      @input="handleInput"
      @keydown.enter="emit('search')"
    />
    <button
      v-if="modelValue"
      type="button"
      class="search-clear"
      aria-label="清除搜索"
      @click="handleClear"
    >
      ×
    </button>
    <button type="button" class="search-submit" @click="emit('search')">搜索</button>
  </div>
</template>

<style scoped>
.search-box {
  display: flex;
  flex: 0 1 auto;
  gap: 7px;
  align-items: center;
  width: var(--search-width, 300px);
  height: 36px;
  padding: 0 6px 0 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 11px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
  transition:
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.search-box:focus-within {
  border-color: rgba(30, 58, 95, 0.3);
  box-shadow:
    0 0 0 3px rgba(30, 58, 95, 0.07),
    0 1px 2px rgba(15, 23, 42, 0.03);
}

.search-box svg {
  flex: 0 0 auto;
  width: 14px;
  height: 14px;
  color: var(--ink-muted);
}

.search-box input {
  width: 100%;
  padding: 0;
  color: var(--ink);
  background: transparent;
  border: 0;
  outline: none;
  font-size: 13px;
}

.search-box input::placeholder {
  color: var(--ink-muted);
}

.search-clear {
  display: grid;
  flex: 0 0 auto;
  width: 20px;
  height: 20px;
  padding: 0;
  color: var(--ink-muted);
  background: transparent;
  border: 0;
  border-radius: 50%;
  font-size: 15px;
  line-height: 1;
  cursor: pointer;
  place-items: center;
}

.search-clear:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.search-submit {
  flex: 0 0 auto;
  height: 26px;
  padding: 0 10px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.08);
  border-radius: 8px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.search-submit:hover {
  color: #fff;
  background: var(--indigo);
}

@media (max-width: 760px) {
  .search-box {
    flex: 1 1 100%;
    width: 100%;
  }
}
</style>
