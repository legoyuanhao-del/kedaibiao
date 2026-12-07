import assert from 'node:assert/strict'
import { boundedRecipes, observeAuthRequests } from '../../web/src/auth/officialRequest.js'
import { usernameError } from '../../web/src/auth/username.js'
const states = []; const stop = observeAuthRequests(s => states.push(s))
assert.equal(usernameError('User_01'), undefined)
assert.ok(usernameError('a'))
assert.ok(usernameError('ADMIN'))
assert.ok(usernameError('中文名'))
let release, signal
const sdk = boundedRecipes({ signUp: async input => {
  signal = (await input.options.preAPIHook({ url:'/api/auth/signup', requestInit:{ method:'POST' } })).requestInit.signal
  await new Promise(resolve => { release = resolve })
  return { status:'OK', id:'preserved' }
}}, { signUp:'注册' })
const first = sdk.signUp({ formFields:[{id:'username',value:'test'}] })
await new Promise(resolve => setTimeout(resolve, 0))
assert.ok(signal instanceof AbortSignal)
await assert.rejects(sdk.signUp(), /仍在处理中/)
release()
assert.equal((await first).id, 'preserved')
assert.equal(states.at(-1).busy, false)
const broken = boundedRecipes({ signIn: async () => { throw new TypeError('Failed to fetch') } }, { signIn:'登录' })
await assert.rejects(broken.signIn(), /无法连接账号服务/)
assert.match(states.at(-1).message, /无法连接/)
stop()
console.log(JSON.stringify({ username:'通过', officialRecipeOverride:'底层取消信号、并发抑制、成功结果保留、中文网络失败通过', count:9 }))
