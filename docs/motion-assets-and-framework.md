# M4 动画作品资产与公共框架

作品属于数据，不随网站构建打包。网站升级前须先搬资产，搬完再上线；本轮仅本机采用，未部署 VPS。

## 旧作品迁移与服务

在旧版本仍有 `web/public/component-motion/` 时，由主开发执行：

```sh
python3 scripts/migrate_static_motions.py --source OLD/web/public/component-motion --data DATA/motion/static --archive COLD/m4-static-motions
```

工具不删除源文件，不覆盖不同字节，逐文件 SHA/bytes 校验两个目的地后才算保全。旧站代码在 `M3-v1.0` 永久可追溯。配置 `BLIH_STATIC_MOTION_DIR`（缺省 `BLIH_DATA_DIR/motion/static`）。设置到外置目录时，必须将它一并纳入备份的 `data/motion/static`，同步导出不会追目录软链。

`/component-motion/*` 保持旧 URL：作品路径只从数据目录的 `asset-inventory.json` 白名单读取，核对 SHA/bytes，拒绝点段、软链和未登记文件；公共播放器从当前 `web/dist/component-motion` 读取。缺件 404，不回 SPA。`/api/videos/{id}/static-motions` 按 M3 当前公开来源重新绑定并检查所有依赖，仅返回就绪作品。前端不再把作品绑定或文字 JSON 编进 JS。旧本机 `motionSample=69` 特例已退役，实际作品仍走正常来源校验。

迁移同时保存当时的公共依赖快照，供旧清单验证和恢复。旧 `runtime/dynamic-player-bridge.js` 是不同协议的历史依赖，仅在数据目录按原 SHA 提供；不拿它覆盖 J28 桥，也不再留一个同名可编辑源码副本。旧作品内自带执行件仍是锁定数据，不自动重封。

## 唯一源码与派生件

| 权威源 | 消费者 |
|---|---|
| `.agents/skills/component-motion/assets/runtime/dynamic-player-bridge.js` | `scripts/motion_transceiver/dynamic-player-bridge.js` |
| `.agents/skills/component-motion/assets/j28-template/` | `scripts/motion_transceiver/j28_template/`，其中 runtime 同步至 `web/public/component-motion/runtime/j28-standard.js` |
| `server/app/services/motion_player.html` | `scripts/sync/motion_player.html` 与 `motion_player_pin.py` |
| `web/public/component-motion/runtime/form-content-layer.js`、`picture-form-v2.js`、`palette-rules.js` | v2 收件包的文字层、场景包装及调色模块；Skill picture-form 镜像；派生 v2 服务合同与前端版本表 |
| `form-content-layer-v1.js` + 原 `motion_content_framework.json` | 冻结 v1 兼容层/精确 SHA，不跟随 v2 改写 |

只编辑权威源；`python3 scripts/sync_motion_framework.py --write` 生成派生件，省略 `--write` 检查漂移。`tests/test_m4_contract.py` 强制校验；修改版本化公共协议仍须同步版本声明/锁和服务器，不允许只改白名单来接受新字节。Skill 旧同步工具的相同映射与本表同源。

## 外围接入

制作方只拿合法任务冻结的 source/job/空表，交 `scene.js + content-form.json + assets/`。主开发以 `motion_local_delivery` 的 request → submit → receive → 真实 QA → publish → receipt 完成受限上传；保留原身份/租约/来源/包指纹。仅 `integrated + selected` 是当前作品，重复投递不重复扣款；失败或确认终止释放预占，专题换版后旧作品不匹配。详见 `motion-maker-interface.md`。

自动契约用最小合成场景跑真实 HTTP、SQLite、收件、装配、ZIP、受限 Token、公开播放器和结算退款。合成测试不是动画美术或真实画面语义验收。历史美术样板已归数据目录，测试不依赖私人数据库或历史作品。

## 同步备份

`datalib.expected_restore_refs` 收取 `motion/static/asset-inventory.json` 及其所有声明资源，缺件、坏 SHA、软链产生缺口；小时镜像拒绝静态资产缺口并保留前代，完整周备同样拒绝。数据目录没有历史作品登记时不凭空造作品。原调度频率、五周保留和 VPS 发布规则不变，本轮未启动或修改调度。
