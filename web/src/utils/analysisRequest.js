const steps = [
  { key: 'formal_summary', label: '全文梳理', stage: 'chain_formal_summary' },
  { key: 'classification', label: '内容分类', stage: 'chain_classification' },
  { key: 'typed_analysis', label: '专题解读', stage: 'chain_typed_analysis' },
  { key: 'components', label: '结构整理', stage: 'chain_components' },
]

const stepLabels = new Map([
  ['unknown', '未确认'],
  ['not_started', '未开始'],
  ['queued', '排队中'],
  ['running', '进行中'],
  ['partial', '部分完成'],
  ['pending', '待细分'],
  ['invalid', '待重新分类'],
  ['failed', '未完成'],
  ['existing', '已有'],
  ['completed', '已完成'],
  ['not_applicable', '不适用'],
])

export function analysisProgress(state, signedIn) {
  const job = state?.job
  if (!job?.id) return null
  // 页面展示的是本次申请。单补全文成功时，专题仍可能尚未生成。
  if (job.status === 'succeeded' || job.status === 'completed') return null
  const relevant = job.kind === 'analysis_chain_standardize' ? steps.slice(0, 2) : steps
  const active = job.status === 'queued' || job.status === 'running'
  const cancelled = job.status === 'cancelled'
  const incomplete = ['failed', 'partial', 'cancelled'].includes(job.status)
    || (!active && ['failed', 'partial', 'pending'].includes(state.overall_status))
  const failedStep = !cancelled && (job.status === 'failed' || job.status === 'partial' || state.overall_status === 'failed')
    ? relevant.find(step => Object.hasOwn(job, 'failed_step')
      ? step.key === job.failed_step : state.steps?.[step.key]?.status === 'failed')
    : null
  const isMine = signedIn && job.is_mine === true
  const nodes = relevant.map(step => {
    const reported = state.steps?.[step.key]?.status
    let status = stepLabels.has(reported) ? reported : 'unknown'
    if (failedStep?.key === step.key) status = 'failed'
    else if (status === 'failed' && incomplete) status = 'unknown'
    // 没有记录具体阶段时，不能从未发布的结果倒推任务停在哪里。
    if (incomplete && !failedStep && ['not_started', 'queued', 'running'].includes(status)) status = 'unknown'
    if (['running', 'queued'].includes(status) && job.stage !== step.stage) status = active ? 'not_started' : 'unknown'
    if (job.reused_summary === true && status === 'completed' && ['formal_summary', 'classification'].includes(step.key)) status = 'existing'
    return { key: step.key, label: step.label, status, statusLabel: stepLabels.get(status) }
  })
  let title = '处理状态未确认'
  if (active) title = job.status === 'queued' ? '排队中' : '处理中'
  else if (cancelled) title = '处理已停止'
  else if (incomplete) title = failedStep ? `${failedStep.label}未完成` : '处理未完成'
  else if (state.overall_status === 'completed' || nodes.every(node => node.status === 'completed' || node.status === 'existing')) return null
  // 只接收后台为读者准备的短句，旧接口的 error、日志、步骤详情均不用于展示。
  const reason = typeof job.failure_reason === 'string' ? job.failure_reason.trim() : ''
  const readable = /^[\p{Script=Han}，。、；：“”「」《》（）！？… AI]{2,90}$/u.test(reason)
  const message = !incomplete ? '' : readable ? reason
    : cancelled ? '这次申请已取消，未完成的项目可以重新申请。'
      : state.overall_status === 'pending' ? '分类尚未确定，暂时无法继续生成。'
        : '暂时无法确认具体原因。请稍后再试，已有内容仍可阅读。'
  const released = isMine && Number.isSafeInteger(job.released_credits) && job.released_credits > 0 ? job.released_credits : 0
  return { isMine, active, incomplete, title, message, released, nodes }
}

export function analysisSelection({ summaryReady, topicReady, topicChoice, blockedScopes = [] }) {
  const summaryBlocked = !summaryReady && blockedScopes.includes('standardize')
  const topicScope = summaryReady ? 'typed' : 'both'
  const topicBlocked = !topicReady && (summaryBlocked || blockedScopes.includes(topicScope))
  const topicSelected = !topicReady && !topicBlocked && (topicChoice ?? summaryReady)
  const scope = topicSelected ? topicScope : !summaryReady && !summaryBlocked ? 'standardize' : null
  return { summaryBlocked, topicBlocked, topicSelected, scope }
}
