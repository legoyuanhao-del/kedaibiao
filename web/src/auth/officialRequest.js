import { withAuthTimeout } from './request.js'

const listeners = new Set()
let state = { busy: false, message: '' }
export function observeAuthRequests(fn) { listeners.add(fn); fn(state); return () => listeners.delete(fn) }
export function reportAuthRequest(next) { emit(next) }
function emit(next) { state = next; for (const fn of listeners) fn(state) }
let active = null
// 覆盖SDK recipe本身，官方预制组件和站内调用都走此处；底层fetch收到同一个取消信号。
export function boundedRecipes(original, labels) {
  const result = { ...original }
  for (const [name, label] of Object.entries(labels)) {
    if (typeof original[name] !== 'function') continue
    result[name] = async (input = {}) => {
      if (active) throw new Error('上一项账号操作仍在处理中，请稍后再试。')
      const owner = Symbol(name)
      active = owner
      emit({ busy: true, message: `正在${label}…` })
      try {
        const output = await withAuthTimeout(({ options }) => original[name]({ ...input, options: {
          ...input.options,
          preAPIHook: async (ctx) => {
            const prepared = input.options?.preAPIHook ? await input.options.preAPIHook(ctx) : ctx
            return options.preAPIHook(prepared)
          },
        } }), label)
        emit({ busy: false, message: output.status === 'OK' || typeof output.isVerified === 'boolean' ? `${label}请求已完成。` : '请求未完成，请检查下方提示。' })
        return output
      } catch (error) {
        emit({ busy: false, message: error.message })
        throw error
      } finally { if (active === owner) active = null }
    }
  }
  return result
}
