import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { safeAccountDestination, accountDestination, accountPageDestination, verifiedAccountNotice } from '../../web/src/auth/navigation.js'
import { zh } from '../../web/src/auth/zh.js'
const storage = new Map()
globalThis.sessionStorage = {getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value)}
const target = '/video/qa-article?tab=analysis#part-2'
assert.equal(accountDestination(target),target)
assert.equal(accountDestination('/auth/change-email'),'/auth/change-email')
assert.equal(accountDestination(undefined),target,'直接打开验证邮件后仍能恢复原文')
assert.equal(accountPageDestination(undefined),'/me?returnTo='+encodeURIComponent(target))
assert.equal(verifiedAccountNotice({email_verified:true},'账号已创建，邮箱尚未验证。'),'邮箱已验证，账号状态已更新。')
assert.equal(verifiedAccountNotice({email_verified:false},'账号已创建，邮箱尚未验证。'),'账号已创建，邮箱尚未验证。')
for(const bad of ['https://evil.example','//evil.example','/\\evil.example','/%2f%2fevil.example','/%5cevil.example','/video/a\n','/auth/verify-email?token=sensitive','/video/a?token=sensitive','/video/a?%74oken=sensitive']) assert.equal(safeAccountDestination(bad),null,bad)
assert.equal([...storage.values()].some(v=>/token|sensitive/.test(v)),false)
const require=createRequire(new URL('../../web/package.json',import.meta.url))
const E=require('supertokens-auth-react/recipe/emailpassword/prebuiltui').EmailPasswordPreBuiltUI,V=require('supertokens-auth-react/recipe/emailverification/prebuiltui').EmailVerificationPreBuiltUI
const keys=new Set([...Object.keys(E.languageTranslations.en),...Object.keys(V.languageTranslations.en)])
assert.deepEqual([...keys].filter(key=>!(key in zh)),[],'已用官方UI全部静态词条包含安全错误均有翻译')
console.log(JSON.stringify({returnAfterVerification:'通过',safeDestinationRejected:9,verifiedNotice:'通过',officialTranslationKeys:keys.size,untranslated:0}))
