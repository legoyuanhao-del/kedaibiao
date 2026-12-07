// 只保存当前视频；跳转章节/字幕可取消尚未完成的页签恢复。
export function createDetailScrollMemory() {
  let owner, current, epoch = 0, entered = false
  const positions = new Map()
  return {
    begin(video, tab, position) {
      if (owner !== video) { positions.clear(); owner = video }
      else if (current && entered) positions.set(current, { ...position })
      current = tab
      entered = false
      return { epoch: ++epoch, video, tab }
    },
    target(ticket) {
      if (ticket.epoch !== epoch || ticket.video !== owner || ticket.tab !== current) return null
      return positions.get(ticket.tab) || { y: 0, transcript: 0 }
    },
    settled(ticket) { if (ticket.epoch === epoch && ticket.video === owner && ticket.tab === current) entered = true },
    cancel() { ++epoch; entered = true },
  }
}
