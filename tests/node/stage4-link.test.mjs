import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
const source = p => readFileSync(new URL('../../'+p, import.meta.url),'utf8')
test('粘贴入口复用服务端BV/P路径，手机与桌面入口独立',()=>{
 const component=source('web/src/components/library/ResolveVideoLink.vue')
 assert.match(component,/post\('\/videos\/resolve-link'/)
 assert.match(component,/router.push\(part.path\)/)
 assert.match(component,/choose_part/);assert.match(component,/not_found/)
 assert.doesNotMatch(component,/v-html/)
 const page=source('web/src/views/LibraryView.vue');assert.match(page,/<ResolveVideoLink \/>/);assert.match(page,/<ResolveVideoLink compact \/>/)
})
