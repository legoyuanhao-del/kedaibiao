// 只在本文件填入Three.js场景。Three及全部依赖须复制进本包并用相对路径import。
// 此空模板不渲染示范动画，不得把它作为已完成作品提交。
export default {
  prepareFrame(localSeconds, stepIndex) {
    // 按当前观察角绘精确帧，不隐式reset；runtime在重播/换步/seek前调用reset。
    throw new Error('请实现实际画面：局部秒 ' + localSeconds + '，步骤 ' + stepIndex);
  },
  resize(width, height) { /* 更新renderer/camera，保留步骤和当前查看视角。 */ },
  rotate(dx, dy) { /* 只改变末态相机并渲染，不推进时间。 */ },
  zoom(factor) { /* 限制合理距离，只改变末态相机并渲染。 */ },
  reset() { /* 恢复导演视角，不改时间；随后prepareFrame用当前时间重绘。 */ }
};
