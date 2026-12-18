import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {ledgerEntryText} from '../../web/src/auth/accountPresentation.js'
const read=p=>readFileSync(new URL('../../'+p,import.meta.url),'utf8')
test('积分流水按核销键标记兑换，不能从备注推断', () => {
  const entry = { entry_type: 'admin_adjust', billing_key: 'voucher:52325161-3a70-43c7-b359-42677ef410a5' }
  assert.equal(ledgerEntryText(entry, 7), '卡密兑换')
  assert.equal(ledgerEntryText({ ...entry, billing_key: 'other', note: '卡密兑换' }, 7), '管理员调整')
})
test('淘宝库存从生成响应导出单列明文，批次历史只显示掩码', () => {
  const admin = read('web/src/components/admin/VoucherAdmin.vue')
  assert.match(admin, /const data = plain\.value/)
  assert.match(admin, /data\.codes\.join\('\\n'\)/)
  assert.match(admin, /data\.csv/)
  assert.match(admin, /阿奇索对应淘宝规格的「卡号」栏/)
  assert.match(admin, /本批只导入一次/)
  assert.match(admin, /onBeforeUnmount/)
  assert.match(admin, /row\.code_mask/)
  assert.doesNotMatch(admin, /localStorage|sessionStorage|v-html/)
})

test('兑换立即确认到账，再刷新账本，购买入口来自站内配置', () => {
  const redemption = read('web/src/components/VoucherRedeem.vue')
  assert.match(redemption, /id="voucher-redeem"/)
  assert.match(redemption, /identity_verified \?\? auth\.user\?\.email_verified/)
  assert.match(redemption, /receipt\.value = result[\s\S]*auth\.user = .*result\.available_credits[\s\S]*if \(receipt\.value\) await refreshAccount\(\)/)
  assert.match(redemption, /积分已到账，账户流水暂未刷新/)
  assert.doesNotMatch(redemption, /auth\.restore\(|localStorage|sessionStorage/)
  assert.match(redemption, /get\('\/ops-status'\)/)
  assert.match(redemption, /v-if="purchase"/)
  assert.match(redemption, /当前暂无购买入口/)
  assert.match(redemption, /AI 处理费/)
  assert.match(read('web/src/views/AccountView.vue'), /<VoucherRedeem[^>]+:refresh-account="refreshVoucherAccount"/)
})
