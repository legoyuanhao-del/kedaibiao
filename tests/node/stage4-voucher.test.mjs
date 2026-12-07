import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
const read=p=>readFileSync(new URL('../../'+p,import.meta.url),'utf8')
test('卡密只在生成响应内下载，兑换后刷新账本与余额',()=>{
 const admin=read('web/src/components/admin/VoucherAdmin.vue');assert.match(admin,/plain.value.codes.join/);assert.match(admin,/plain.value.csv/);assert.match(admin,/onBeforeUnmount/);assert.doesNotMatch(admin,/localStorage|v-html/)
 const user=read('web/src/components/VoucherRedeem.vue');assert.match(user,/await auth.restore\(\)/);assert.match(user,/emit\('redeemed'\)/);assert.match(user,/v-if="purchase"/);assert.match(user,/AI 处理费/)
 assert.match(read('web/src/views/AccountView.vue'),/<VoucherRedeem @redeemed="load"/)
})
