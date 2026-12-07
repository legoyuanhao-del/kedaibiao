export function mapNodeDetails(node, nodes) {
  const byId = new Map(nodes.map(n => [n.node_id, n]))
  const chain = [], seen = new Set()
  let current = node
  while (current && !seen.has(current.node_id)) {
    seen.add(current.node_id); chain.unshift(current.name); current = byId.get(current.parent_id)
  }
  const children = nodes.filter(n => n.parent_id === node.node_id)
  return { path: chain.join(' > '), description: node.desc?.trim() ||
    (children.length ? `下级细分：${children.slice(0, 6).map(n => n.name).join('、')}${children.length > 6 ? `等 ${children.length} 项` : ''}` : '当前分类暂无补充说明，可点击查看所属文章。') }
}

// Desktop floating map: one of two fixed docks; never depends on cursor X/Y.
export function mapTooltipDock(nodeY) { return nodeY >= 0 ? 'bottom' : 'top' }
