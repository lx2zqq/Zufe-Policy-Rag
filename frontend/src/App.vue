<script setup lang="ts">
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { RouterView } from 'vue-router'
</script>

<template>
  <el-config-provider :locale="zhCn" :message="{ offset: 72 }">
    <RouterView />
  </el-config-provider>
</template>
