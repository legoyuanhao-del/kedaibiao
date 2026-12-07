import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
const read=p=>readFileSync(new URL('../../'+p,import.meta.url),'utf8')
test('运营状态轮询、独立限额、暂停提示由同一公开状态驱动',()=>{
 assert.match(read('web/src/composables/useOpsStatus.js'),/get\('\/ops-status'\)/)
 const motion=read('web/src/components/MotionRequest.vue');assert.match(motion,/ops.value\?\.motion_requests_enabled === true/);assert.match(motion,/OpsQueueStatus/)
 const status=read('web/src/components/OpsQueueStatus.vue');assert.match(status,/daily_limits_enabled/);assert.match(status,/queues\[kind\].queued/)
 assert.match(read('web/src/components/OfficialAnalysisRequest.vue'),/OpsQueueStatus/)
 assert.match(read('web/src/components/admin/OpsSettings.vue'),/\/api\/admin\/ops-settings/)
})

test('周期预算只在后台预警，与日限额分开且可开启新周期',()=>{
 const panel=read('web/src/components/admin/OpsSettings.vue')
 for(const word of ['cycle_budget_articles','cycle_alert_ratio','cycle_usage','restart_cycle','03:20','role="alert"'])assert.ok(panel.includes(word))
 assert.match(panel,/save\(true\)/);assert.match(panel,/refreshUsage/)
 assert.doesNotMatch(read('web/src/components/MotionRequest.vue'),/cycle_budget_articles|cycle_alert_ratio/)
 assert.doesNotMatch(read('web/src/components/OfficialAnalysisRequest.vue'),/cycle_budget_articles|cycle_alert_ratio/)
})
