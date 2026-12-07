<script setup>
import { useRouter } from 'vue-router'
const router = useRouter()
</script>

<template>
  <section class="view">
    <h2>404</h2>
    <p>页面不存在</p>
    <button @click="router.replace('/library')">返回视频库</button>
  </section>
</template>

<style scoped>
.view {
  padding: 24px;
  text-align: center;
}
button {
  margin-top: 16px;
  padding: 8px 16px;
  border-radius: 8px;
  background: #fb7299;
  color: #fff;
}
</style>
