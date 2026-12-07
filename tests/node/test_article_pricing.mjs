import assert from 'node:assert/strict'
import { test } from 'node:test'
import { subtitleTierLabel, signupBonusCopy } from '../../web/src/utils/articlePricing.js'

test('使用后端档位和倍率显示字幕长度，赠分金额随服务端配置更新', () => {
  assert.equal(subtitleTierLabel({ tier: 'standard', subtitle_chars: 15000, multiplier: 1 }), '')
  assert.equal(subtitleTierLabel({ tier: 'long', subtitle_chars: 15001, multiplier: 2 }), '字幕 15,001 字 · 长视频 2×')
  assert.equal(subtitleTierLabel({ tier: 'extra_long', subtitle_chars: 40001, multiplier: 6 }), '字幕 40,001 字 · 超长视频 6×')
  assert.equal(subtitleTierLabel({ tier: 'long', subtitle_chars: '15001', multiplier: 2 }), '')
  assert.equal(signupBonusCopy(300), '300 积分')
  assert.equal(signupBonusCopy(320), '320 积分')
  assert.equal(signupBonusCopy(null), '站内积分')
})
