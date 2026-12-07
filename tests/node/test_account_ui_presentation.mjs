import assert from 'node:assert/strict'
import { ledgerEntryText, requestStatusText, ledgerTypes, analysisStates, motionStates } from '../../web/src/auth/accountPresentation.js'
// 正样本采用/me/account真实合同字段；不是只有空新号或把amount猜成赠分。
const userId = 29
const entries = [
  [{entry_type:'admin_adjust',amount:500,balance_after:500,billing_key:'signup_bonus:29',segment:'manual',note:'邮箱验证赠送'},'邮箱验证赠分'],
  [{entry_type:'admin_adjust',amount:500,balance_after:1000,billing_key:'operator:29:1',note:'邮箱验证赠送'},'管理员调整'],
  [{entry_type:'admin_adjust',amount:500,balance_after:500,billing_key:'signup_bonus:30'},'管理员调整'],
  [{entry_type:'admin_adjust',amount:500,balance_after:500},'管理员调整'],
  [{entry_type:'reserve',amount:-80,balance_after:420,billing_key:'analysis:one',segment:'A'},'预占'],
  [{entry_type:'settle',amount:0,balance_after:420,billing_key:'analysis:one',segment:'A'},'结算'],
  [{entry_type:'release',amount:30,balance_after:450,billing_key:'analysis:two',segment:'B'},'退款（退回预占）'],
  [{entry_type:'opening',amount:100,balance_after:100},'期初余额'],
  [{entry_type:'refund_reversal',amount:-30,balance_after:420},'退款冲正'],
  [{entry_type:'future_type',amount:1},'未知积分类型（future_type）'],
]
for (const [entry,label] of entries) assert.equal(ledgerEntryText(entry,userId),label)
assert.equal(ledgerEntryText(entries[0][0],null),'管理员调整')
assert.equal(ledgerEntryText(entries[0][0],'29x'),'管理员调整')
assert.equal(ledgerEntryText(null,userId),'未知积分类型')
const records = [
  ...Object.entries(analysisStates).map(([status,label])=>[{id:'analysis_'+status,video_id:1,kind:'ANALYSIS_A',status,created_at:'2026-11-19 00:00:00'},label]),
  ...Object.entries(motionStates).map(([status,label])=>[{id:'motion_'+status,video_id:1,kind:'motion',status,created_at:'2026-11-19 00:00:00'},label]),
]
for (const [record,label] of records) assert.equal(requestStatusText(record),label)
assert.equal(requestStatusText({kind:'motion',status:'integrated'}),'动画已交付')
assert.equal(requestStatusText({kind:'ANALYSIS_A',status:'integrated'}),'状态待确认（integrated）')
assert.equal(requestStatusText({kind:'motion',status:'succeeded'}),'状态待确认（succeeded）')
assert.equal(requestStatusText({kind:'motion',status:'future_status'}),'状态待确认（future_status）')
assert.equal(requestStatusText(null),'状态待确认')
assert.deepEqual(Object.keys(ledgerTypes).sort(),['opening','reserve','settle','release','admin_adjust','refund_reversal'].sort())
console.log(JSON.stringify({ledgerSamples:entries.length+3,analysisStates:Object.keys(analysisStates).length,motionStates:Object.keys(motionStates).length,unknownStatusCases:5,result:'通过'}))
