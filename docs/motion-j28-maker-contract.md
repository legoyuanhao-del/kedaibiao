# J28 制作工程入口

当前只填场景的直接入口是 [motion-scene-interface.md](motion-scene-interface.md) 与 `motion_deliver.py assemble`；公共文件自动装配，运行配置从步骤数据生成。下文保留作内部合同索引，不再让制作方复制公共模板或维护运行配置。

唯一可编辑制作合同为 [.agents/skills/component-motion/references/j28-maker-contract.md](../.agents/skills/component-motion/references/j28-maker-contract.md)。制作Skill与其镜像由sync_skill.py同步，不从旧main或历史portable推断行为。

适配器 `j28-standard-v1`，内容合同 `motion-presentation/v1`。小模板入口为 `scripts/motion_transceiver/j28_template/`，主源为 `.agents/skills/component-motion/assets/j28-template/`；只填场景与结构化内容，产品文字和控件由网站提供。模板本身为空且明确失败，不能作为成品。

离线行为验证：`node --test tests/node/test_j28_maker_contract.mjs`。该脚本不替代真实网站/opaque wrapper验收。
