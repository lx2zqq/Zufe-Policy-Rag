<script setup lang="ts">
withDefaults(
  defineProps<{
    message: string
    compact?: boolean
  }>(),
  {
    compact: false,
  },
)
</script>

<template>
  <div class="error-banner" :class="{ 'is-compact': compact }" role="alert">
    <svg class="error-banner-icon" viewBox="0 0 20 20" aria-hidden="true">
      <circle cx="10" cy="10" r="7.5" fill="none" stroke="currentColor" stroke-width="1.5" />
      <path d="M10 6.2v4.6M10 13.4v.4" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.6" />
    </svg>
    <span class="error-banner-text">{{ message }}</span>
  </div>
</template>

<style scoped>
.error-banner {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  padding: 10px 12px;
  color: var(--cinnabar-deep);
  background: var(--cinnabar-faint);
  border: 1px solid rgba(178, 58, 43, 0.22);
  border-radius: 10px;
  font-size: 13px;
  line-height: 1.55;
}

.error-banner.is-compact {
  padding: 8px 11px;
  font-size: 12.5px;
}

.error-banner-icon {
  flex: 0 0 auto;
  width: 16px;
  height: 16px;
  margin-top: 2px;
  color: var(--cinnabar);
}

.error-banner-text {
  min-width: 0;
  overflow-wrap: anywhere;
}
</style>
