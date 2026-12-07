<script setup>
import { inject, ref } from 'vue'
const mobile = inject('mobileDetailReading', ref(false))
defineProps({ component: { type: Object, required: true } })

function sentences(value) {
  const text = String(value || '').trim()
  return text.match(/[^。！？；]+[。！？；]?/g)?.map((part) => part.trim()).filter(Boolean) || []
}

</script>

<template>
  <div class="generic-contrast">
    <div v-for="(item, idx) in component.items" :key="idx" class="gc-row">
      <div><b>{{ item.left_label }}</b><span v-if="mobile" class="gc-original">{{ item.left_content }}</span><template v-else><span v-for="(sentence, si) in sentences(item.left_content)" :key="si">{{ sentence }}</span></template></div>
      <p>{{ item.relation }}</p>
      <div><b>{{ item.right_label }}</b><span v-if="mobile" class="gc-original">{{ item.right_content }}</span><template v-else><span v-for="(sentence, si) in sentences(item.right_content)" :key="si">{{ sentence }}</span></template></div>
    </div>
  </div>
</template>

<style scoped>
.generic-contrast { display:grid; gap:8px; }
.gc-row { display:grid; grid-template-columns:minmax(0,1fr) minmax(72px,112px) minmax(0,1fr); align-items:center; gap:10px; border-top:1px dashed var(--paper-line-strong, #cbd6da); padding-top:9px; }
.gc-row:first-child { border-top:0; padding-top:0; }
.gc-row div { min-width:0; font-size: 0.8125rem; line-height:1.6; word-break:break-word; overflow-wrap:anywhere; }
.gc-row b { display:block; color:var(--t1,#18191c); }
.gc-row span { display:block; color:var(--t2,#61666d); }
.gc-row span + span { margin-top:5px; }
.gc-row p { margin:0; color:var(--t3,#9499a0); font-size: 0.6875rem; font-weight:700; text-align:center; word-break:break-word; overflow-wrap:anywhere; }
@container (max-width:700px) { .gc-row { grid-template-columns:1fr; gap:8px; } .gc-row > div { border:1px solid var(--line,#e3e5e7); border-radius:8px; padding:8px 10px; background:var(--surface,#fff); } .gc-row p { justify-self:start; padding:3px 8px; border-radius:999px; background:var(--surface-2,#f6f7f8); text-align:left; } }
</style>
