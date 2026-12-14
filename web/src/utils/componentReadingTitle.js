export const MATRIX_READING_TITLE = '要点对比'

export function componentReadingTitle(component, currentTitle) {
  if (component?.type === 'role_relation' && !component.coverage && currentTitle === '角色职责') {
    return '人物与立场'
  }
  if (component?.type === 'attribute_matrix' && typeof currentTitle === 'string'
      && /^【?(?:属性矩阵|要点对比)】?$/.test(currentTitle.trim())) {
    return MATRIX_READING_TITLE
  }
  return currentTitle
}
