<script setup>
defineProps({ entries: { type: Array, default: () => [] }, currentId: String })
const emit = defineEmits(['navigate'])
</script>
<template>
  <div class="directory-rows">
    <div v-for="(item,index) in entries" :key="item.id || item.index || `group-${index}`" class="directory-row" :style="{ paddingInlineStart: `${Math.min(item.depth || 0,4) * 9}px` }">
      <a v-if="item.id || item.index !== undefined" class="directory-chapter" :href="item.id ? `#${item.id}` : '#'" :aria-current="currentId === item.id ? 'location' : undefined" @click.prevent="emit('navigate',item)">{{ item.title || item.label }}</a>
      <span v-else class="directory-group">{{ item.title }}</span>
      <button v-for="child in item.children || []" :key="child.id" type="button" class="directory-tag" :title="child.title" :aria-label="`跳到${child.title}`" :aria-current="currentId === child.id ? 'location' : undefined" @click="emit('navigate',child)">{{ child.label }}</button>
    </div>
  </div>
</template>
<style scoped>
.directory-rows{min-width:0;display:grid;gap:3px}.directory-row{display:block;min-width:0;padding-block:3px;font-size:.75rem;line-height:1.5;border-bottom:1px solid var(--ui-line)}
button,.directory-chapter{font:inherit;text-decoration:none;cursor:pointer;text-align:left;border:0;line-height:1.5;color:var(--ui-secondary);background:transparent;border-radius:4px}
.directory-chapter,.directory-group{display:inline;font-size:.75rem;padding:3px 4px;overflow-wrap:anywhere;box-decoration-break:clone;-webkit-box-decoration-break:clone}.directory-tag{display:inline-block;vertical-align:baseline;margin:1px 0 1px 4px;font-size:.65rem;padding:1px 5px;white-space:nowrap;background:var(--ui-soft);color:var(--paper-contrast-ink,var(--ui-second));border:1px solid var(--ui-line)}
button:hover,button[aria-current],.directory-chapter:hover,.directory-chapter[aria-current]{color:var(--ui-accent-hover);background:var(--ui-accent-soft)}button:focus-visible,.directory-chapter:focus-visible{outline:2px solid var(--ui-focus);outline-offset:2px}.directory-group{color:var(--ui-muted)}
@media(max-width:767px){.directory-row{min-height:34px}.directory-chapter{font-size:.78rem;padding:5px 4px}.directory-tag{font-size:.68rem;padding:4px 7px;min-height:32px;min-width:34px;box-sizing:border-box;text-align:center}}
</style>
