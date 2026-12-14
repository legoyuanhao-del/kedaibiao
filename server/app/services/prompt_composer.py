"""知识体系重构 阶段3 阶段A：类型化分析 Prompt 组合器。

组合顺序固定（composer-v3 起，写作和结构化各取所需的信息）：
  ① 写作时必守质量原则（压缩版；详细事实核查交给第二轮机械扫描）
  ② 分析类型写作心法 + 领域提醒（从已发布骨架/镜头派生，但不把 JSON/section_id 给写作模型）
  ③ 结构组件协议（published, global）
  ④ 输出协议说明段（analysis-protocol-v1）
  ⑤ 视频输入段（四个来源块：视频标题/视频简介/正式标准化总结/字幕——正式总结仅作防漏索引，
     「视频讲了什么」以字幕为准；正式总结只作防漏索引）

每次组合把模块版本与最终文本写入 prompt_compositions（含分类快照），
保证任何一份历史分析都能重现当时使用了哪些模块（get_composition）。

只读写新表（prompt_compositions），不触碰任何旧表。
约定：传入的 conn 需带 dict row_factory（即 get_db() 的连接）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.services import analysis_protocol, prompt_modules, taxonomy
from . import subject_writing

logger = logging.getLogger(__name__)

COMPOSER_VERSION = "composer-v3"
PROTOCOL_VERSION = "analysis-protocol-v1"
WRITING_PROTOCOL_VERSION = "writing-markdown-v5"
STRUCTURING_PROTOCOL_VERSION = "article-components-v12-staged"
STRUCTURING_PROMPT_SPEC = Path(__file__).resolve().parents[3] / "docs" / "spec-structuring-pass-prompt.md"

# 组合结果落库时的必填字段（缺任一向调用方抛 ValueError，而不是写一条残废快照）
TYPED_COMPOSITION_REQUIRED = (
    "video_id",
    "purpose",
    "classification_id",
    "classification_snapshot_json",
    "protocol_version",
    "composer_version",
    "modules_json",
    "final_prompt",
    "final_hash",
)

CLASSIFIER_COMPOSITION_REQUIRED = (
    "video_id",
    "purpose",
    "taxonomy_version_id",
    "analysis_types_version",
    "candidate_tree_hash",
    "classifier_policy_version",
    "composer_version",
    "modules_json",
    "final_prompt",
    "final_hash",
)

_OUTPUT_PROTOCOL_TEXT = """输出协议（analysis-protocol-v1）

你的输出必须是单个 JSON 对象（不要输出 JSON 以外的任何文字），字段如下：
- schema_version：固定 "1.0"。
- sections：数组，按骨架章节逐节输出，每节字段为 section_id（必须原样使用上面骨架给出的
  section_id，不得自造）、title、order、markdown（该节正文）。
- 每节 markdown 只写该节正文；章节主标题由系统统一加数字编号 `## {order}. {title}`，你不必自己写章节主标题。
  该节内部若再分点，自行用 `### {order}.{子序号} 小标题`（如 `### 2.1 …`）。
- 主干章节（承担“核心逻辑拆解 / 主题逐块拆解”职责的那一节）必须按作者真实顺序逐点还原信息脉络、
  不得漏点也不得压平；其中构成逻辑演绎/思辨推演的节点，正文用有序环表述并同时输出对应的因果链组件，
  不要把该拆环的推演压成并列客观知识罗列。
- analysis_markdown：完整分析正文 Markdown，必须与 sections 各节按 order 拼接后的内容一致。
- components：结构组件数组，没有真实结构时输出空数组 []（这是正常结果，不得硬凑）。
  每个组件的 placement.section_id 只能引用骨架中定义的 section_id，position 只能取
  after 或 before；组件外壳与必填字段以「结构组件协议」一节为准。"""

# 此段源自 2026-07-22 已验收的 writing_pass_proto.py；内容由汇总线程维护。
# 2026-07-24 三修（产品方授权，交接书 handoff-2026-07-24 §3.1）：
# ① 第 5 条去掉可见轻标记与条目清单要求（标记外露给读者、正文与卡片重复两根因）；
# ② 新增第 8 条「存疑与需核验」（找回旧版被丢掉的严谨性标注）。
WRITING_INSTRUCTION = """写作要求（本次只写文章，不要输出任何 JSON、不要输出组件数据）：

1. 输出一篇自然、好读的 Markdown 学习笔记，像人写的、详略得当——重要的展开讲透，次要的简写或略过。
2. 章节由内容自然划分：以上“分析类型心法”给的是**建议结构与关注点**，不是必须逐条照抄的固定章节；可按这条视频的实际内容增删、合并、调整顺序。章节标题用**内容性名称**（如“受访者背景”“树维网机制”），不要用“引入段/主干段”这类结构术语，也不要为凑齐环节硬造空章节。
3. 正文直接从 `##` 二级章节开始，`###` 写子节。视频原题由页面展示，禁止复写或改写成 `#` 一级总标题；**章节标题一律带层级编号**：章节按 `## 1. 标题`、`## 2. 标题` 顺次编号，子节用 `### 1.1 标题`、`### 1.2 标题` 对应所属章节；作者内容自身的分层展开（如"第一层/第二层/第三层"）也要落成对应编号的章节或子节，不要只在正文里口头说"第几层"。不得把“第N环”“第一层”“系统提示词组装顺序”这类承担层级或结构职责的文字写成普通段落或粗体行；它们必须成为合适的编号标题，或由后续组件承载。小节内可用粗体小标题 + 要点。
4. **主线优先**：这条视频最核心的逻辑/推演/论证是精华，要完整还原作者的思路脉络、逐点讲清，不要压平成客观知识罗列。
5. **结构内容照常写清，重复由后续环节消除**：遇到有先后/因果的推演、成组的步骤、可分级的证据、成对的对照等结构化内容时，正文要照常把它讲清楚——成组步骤、对比、枚举可以自然地列出来，这些连续块正是后续结构化环节的原料。**特别是同一对象下存在 3 个及以上同级的条件、理由、机制、立场或特征时，必须保留为清晰、连续的编号或项目式结构块（可配自然的小标题）；每项的说明不得揉散进叙述段落。** **同样地，任何围绕一个问题连续推进 3 环及以上的局部推演，都要在所属主题下完整保留为连续块：每一环写清判断、它依赖的条件或机制、以及必要的事实支撑；不得为了按话题分节而把它们拆散或压成结论摘要。** 若视频确有一条贯穿全文的机制链（起因 → 条件/作用机制 → 结果/影响），必须把这条链单列为一个连续、可独立阅读的结构块；可以在前后补背景和评价，但不得把链条拆散成互不相连的并列小节。**同一材料若同时含有清楚的历史演进和另一种关系（如概念对照），只有在演进本身对理解结论有意义、且有至少两个明确的时间/阶段节点时，才把演进单列为连续块，再分别解释另一种关系；单个日期或只作背景的时间词不必拆出。**没有这条真实链时不要为了组件硬造。后续环节会把它抽成组件，并在展示时用卡片**替换**这段原文，读者不会看两遍；你不需要为了避免重复而省略或打散结构本身。普通正文段落不需要为了组件化而硬造列表或层级，只有原内容确有这种同级事实结构时才这样写。结构用自然语言和普通列表表达即可。
**事件分析的总机制链**：若输入材料确实支持同一主事件的一条贯穿总机制（例如“共同驱动 → 作用条件或放大机制 → 多领域政策表现 → 结论或代价”），先用一个连续、可独立阅读的总机制链块完整写出；可用连续编号或箭头式自然语言，至少写清三环，之后才可按领域分小节详述。不要只把链条各环拆成互不相连的并列标题。材料只支持局部关系时保留局部，不强造总链，也不要求固定章节。

6. **段落金句不是卡片**：正文自然写清即可，不要输出 `==...==` 或任何展示标记。第二遍会在读完整篇文章后，语义挑选少量真正的局部重点，并只在原句位置做轻量强调；它不会改变文章结构。
7. 广告、商单、作者生平等与主题无关的额外信息，统一后置到文末单列并注明，不混进正文主干。
8. 严守质量规则：只整理视频讲到的，不补算不外推；区分事实/作者观点/被引述观点/模型推断；保留关键数字与条件；不确定的标出。
9. **文末单列「存疑与需核验」**：它必须是全文最后一个带编号的 `##` 章节（如 `## 7. 存疑与需核验`），不得只用分隔线或粗体行代替。口误或转录疑似有误的数字、只有单一来源或作者／广告宣称而未经证实的数据、以及你基于视频现象所做的合理推断，逐条列出并说明为什么存疑。宁可标出，也不要默默当作事实写进正文。"""

# 写作模型真正需要背下来的共同质量底线。完整的 v5 规则仍作为可审计政策保留在
# prompt_modules；其中数字/术语/引号/外部出处等逐字核验，由第二轮的 analysis_protocol
# 直接对成品做机械扫描，避免把金融等少数领域才会用到的细则塞进每一次写作 Prompt。
WRITING_QUALITY_CORE = """写作时必守的质量原则：

1. 只整理本次输入材料中实际讲到的内容；材料外的知识不补写、不补算、不当作视频事实。
2. 分清事实、作者观点、被引述观点和你的推断；推断或证据不足处要明确说明。
3. 会改变理解的数字、时间、条件和专业术语要保留原意；没有输入依据时，不自行纠正、替换或升级表述。
4. 删掉口癖和无关重复，但不能删掉关键论证、关键案例或必要限定条件。
5. 字幕是“视频讲了什么、作者如何解释”的优先依据；视频简介中的资料只能称为“视频简介列出”，不能当作已核实事实。
6. 正式标准化总结只是一份防漏索引：用它核对有没有漏掉重点；与字幕或发布时间冲突时，以字幕和发布时间为准。"""

# 已精修类型的写作心法。线上已发布 v4 骨架尚未带 writing_mindset 字段，故在这里提供
# 兼容回退；同一份文本也写入种子，后续模块发布后会自然改由数据库中的版本接管。
BUILTIN_WRITING_MINDSETS: dict[str, tuple[str, ...]] = {
    "event_analysis": (
        "先确定视频真正要分析的事件或一组相关事件：开头交代发生了什么、为何值得分析；背景只保留理解后文所必需的部分。",
        "事实、数据、公开说法与作者的解释或判断分别写清；已发生结果、作者预测和模型推断不可混在一起。",
        "同一时期围绕同一核心矛盾的一组政策或表现属于一个主事件：可以按领域拆成子角度，但必须保留共同驱动或共性机制的连续并列结构。只有真正彼此独立的主题才按事件逐个讲完，不要跨事件拼接人物、原因或结论。",
        "若输入材料确实支持一条贯穿主事件的总机制（例如“共同驱动 → 作用条件或放大机制 → 多领域政策表现 → 结论或代价”），必须先用一个连续、可独立阅读的总机制链块完整写出：可用连续编号或箭头式自然语言，至少写清三环；之后才可按领域分小节详述各环。不要只把链条的每一环拆成互不相连的并列标题。材料只支持局部关系时保留局部，不强造总链，也不要求固定章节。",
        "若作者围绕同一事件给出至少三段边界清楚的独特拆解（每段含判断，以及为什么、靠什么或依据/条件），必须在按议题展开前保留一段“关键论证展开”：按作者原顺序逐环写出，不压成核心观点速览，也不拆散到不相连章节。若各环前后依赖，连续呈现；若只是同一问题的不同解释维度，也作为同一组展开保留。材料不足三环或只是普通评论时不用。",
        "写作前先盘点：视频是否已给出一条跨多个议题、但前后互相传导的完整推演。若能顺着“事件触发或原有前提 → 关系/条件被打破 → 成本、信心或能力变化 → 扩散后果与各方反应”读出三环及以上，就必须在分节前先写一段连续、可独立阅读的“关键机制链”或“关键论证展开”：按原顺序列出 3–6 环，每环先写结论，再写该环的机制、依据或条件；随后各章节只展开细节，不得把整条链拆散到背景、安全、全球影响、内部反应等章节。只是相邻的相关话题、没有明确前后依赖时不用强行串链。",
        "解释主线跟随视频实际的论证：它可以是一条因果链，也可以是多个并列维度；关键因果推演要保留连续、可辨的自然结构块，供后续识别。没有材料支撑的原因、动机、影响或连接环节，宁可略过，不为凑结构补齐。",
        "当作者明确提出至少两条未来判断时，在相关分析之后单列简短“后续推演与条件”：每条写预测、依赖前提和时间或触发条件（材料未说则明确未交代）。不要把预测混进已发生事实；不足两条则不设这节。事件中存在争议、口径缺口、尚未发生的后续或依赖前提的推断时，在相关位置说明边界；具体待核验项由全文末尾的统一“存疑与需核验”集中收束。",
    ),
    "science_explanation": (
        "先说明本期真正要解释的对象和核心问题；猎奇、拟人、历史故事或反常识钩子只作进入方式，不能喧宾夺主。",
        "沿作者真实讲述顺序，把关键概念、机制、阶段、案例或推导逐点讲清；解释链条不能压成一段泛泛的客观知识。",
        "生动案例、场景细节和能改变理解的原话本身也是解释材料：保留其情境、关键细节和必要原话（只能逐字复用输入中明确出现的短引语），可放在相应概念/机制之后作为叙事例证。多个案例只有在作者明确用同一维度横向比较时才归并；不能为了方便后续组件把它们压成无场景的项目清单。",
        "作者的思想实验、类比、价值判断或延伸推论要与已证实机制分开写；视频没有这类内容时不硬凑“升华”。",
        "把会影响结论可信度的实验、观察、数据、适用条件、例外和常见误解补在相关位置或文末；术语只在理解需要时解释，不堆成百科。",
    ),
    "in_depth_interview": (
        "开头先用两个很短的非章节提示交代：①“受访者信息/发言位置”（是谁、角色/经历、为何此时值得听）；②“受访者位置与利益边界”（其所在机构、产品/行业关系，哪些表达可能带有立场或盲区）。只写输入明确提供的事实；信息不足时如实写“材料未交代”，不得猜测。这两条是读者理解观点来源的提示，不要扩写成沉重的大章节。",
        "背景之后，先用一小节直给受访者最重要的 3—5 个判断，作为“核心观点速览”；再按访谈实际主题逐块展开，不能让速览替代展开：每块讲清判断、支撑它的经验/案例/数据，以及哪些只是个人推断。",
        "若受访者围绕同一问题连续完成三环及以上推演，必须在主题拆解前保留一段“关键论证展开”：按原有顺序逐环写出判断、条件或机制、必要支撑；不能压成速览，也不能拆散到互不相连的小节。没有连续推演时不硬造。",
        "受访者的个人经历、转型路径和方法论单独收束，不与对外议题的论证混在一起；有具体数字或案例时保留口径和上下文。",
        "把受访者为自身产品、机构或立场背书的表达明确区分出来；自报数据、竞争评价和未来判断统一进入“存疑与需核验”。",
    ),
    "data_interpretation": (
        "先固定这期真正要解读的指标和口径：每个指标指什么、由谁统计、覆盖哪段时间和哪些样本。视频没交代口径的，写明“视频未交代口径”，不用常识替它补齐；“今年、上个月、去年同期”等相对时间一律按视频发布时间换算。",
        "数字是这类内容的主体，不是叙述的点缀。同一组对象在同一维度上出现三个及以上带数字的条目时（各行业涨跌幅、各分项贡献、各时点或各口径对照），必须保留成清晰、连续的同级结构块，每条写清“对象＋数值＋口径”，不得揉进叙述段落被稀释，也不得只挑几个举例、其余用“等等”带过。宁可完整列出，也不要为了行文流畅把一组数字并成一句概括。",
        "趋势按时间顺序保留节点：起点、拐点、当前值和变化幅度都写出实数，不用“大幅、明显、显著、有所回落”替代数字。作者做横向或纵向对照时，写明比较的双方和比较基准；基准不一致、口径中途调整过或时间窗口被特意选取的，就地标出。",
        "数据本身、作者的归因、你的推断三者分开写。作者明确说“因为A所以B”的，写成作者判断并保留其依据；材料只显示两者同向变化的，写成同时出现，不得升级为因果。视频没有解释的异常值或反常数据点，标为“视频未解释”，不自行找理由、不补算、不外推。",
        "局限跟着结论走：样本范围、统计时滞、口径变更、单一来源、以及只取有利区间的情况，写在相关结论旁边并说明它如何影响可靠性。没有可说的局限时不硬凑一节。",
        "作者由数据得出的结论、判断和操作建议单列收束：写清结论本身、它依赖的前提条件、以及作者给出的时间窗口或触发条件（材料未交代则写明未交代）。预测与已发生的数据严格分开，不把预测写成既成事实。",
    ),
    "practical_demo": (
        "先交代这次要做成什么、在什么条件下做：目标产物、用到的工具与版本、需要的账号权限或前置安装、以及作者本人的起点（例如是否需要编程基础）。视频没交代的前置条件写明“视频未交代”，不要按常识补一套环境要求。",
        "按作者实际操作的顺序逐步还原，顺序本身就是这类内容的价值：不得重排、不得把连续几步压成“进行了相应配置”。每一步写清做什么、在哪里做（哪个界面、命令或入口）、给了什么指令或参数、得到什么结果——读者照着能复现是唯一标准。",
        "可复现要素必须逐字保留：工具名与版本、模型名、设置项与档位（如思考强度“超高”）、参数取值（如速度调到 15）、快捷键、文件与目录名、命令与提示词要点。这些是实操演示区别于产品介绍的核心，绝不能概括成“做了相应设置”。视频未给出具体值时写明未交代，不猜测、不补默认值。",
        "耗时与产出是这类内容的硬数据：作者报出的每一步用时（如“34 分钟”）、产出规模（如“2000 行代码”“82 兆”）、费用或额度消耗，都要留在对应步骤里——读者靠它判断这套做法值不值得学、自己做要花多久。",
        "失败、瑕疵和踩坑与成功步骤同等重要，必须如实保留：哪一步没达到预期、报了什么错、结果有什么缺陷、作者怎么绕过或是否遗留未解决。只写顺利路径的教程不可信。作者明确提到的替代做法、更省钱或更快的路径，单独交代清楚。",
        "作者顺带给出的概念澄清、工具之间的关系与选型理由（例如“A 可以调用 B，但 B 不能反过来调用 A”），以及结尾的方法论总结，要与操作步骤分开写：这一层是可迁移的经验，常比具体步骤更有长期价值。视频没有这一层时不硬凑。",
    ),
    "battle_narrative": (
        # v21（2026-08-13）：v20 的百分比配比条款完全没生效（过程占比 47.5%→47.4%）。
        # 根因：要求模型边写边估算全文占比，它做不到——违反总纲第 7 条。
        # 改成可数约束：过程最多两节、不切逐幕子节、分析篇幅必须超过过程。
        "这是一套还原具体历史事件、历史故事或叙事性事实的通用框架；战役只是其中一种。先确定视频真正要讲的事件、人物故事或历史过程，以及它要回答的核心问题，不把背景材料误写成主线。",
        "时间线是**载体，不是目的**。只保留支撑判断所必需的节点——起点、改变走向的关键行动、阶段转折、结果；其余过程压成一句带过，不要按视频的讲述顺序逐段还原。参与者可以是多方人物、机构、社会群体或国家，不预设必须只有‘双方’。**检验方式：把某一段过程删掉，如果全文的判断不受影响，那它本来就不该占篇幅。**",
        "**每一个叙事章节都必须以判断收口**：交代完这一段发生了什么之后，接着写这一段**说明了什么**——它暴露了什么机制、改变了什么条件、支撑了作者的哪个结论。**收口是一两句话，不是再展开一段**；只有过程没有判断的章节不合格。分析不能全部堆到文末那一节，要**分布在每一节里**。",
        "当叙事中存在改变走向的关键抉择、条件变化或连续因果时，完整保留‘前提/行动或机制/后果’；有三环以上的连续推演时集中写成一段完整链，不能拆成散落的故事片段。没有清楚因果时只如实叙述，不补动机。",
        "许多作者会先还原历史事实，再用一段篇幅跳出这件具体的事，提出史观、体系性归因、可迁移的规律或方法论、现实类比与当代关联——**这一层才是全片真正的核心观点，也应当是正文里篇幅最重的一块之一，不是收尾时补的一小节**。两层必须分开：事实交代到够用为止，再单列作者的延伸解读并把它写足。只要作者开始从这件事讲通则（例如“这套体系为什么能赢”“这类事为何反复发生”“它对今天意味着什么”），就必须单独成节完整展开，不许当成事实总结顺手并进过程叙述里；并写明哪些是史实、哪些是作者判断或类比，不能把现代结论倒灌成历史事实。",
        "这是一篇**分析**，不是把视频重讲一遍。合格的判据：读者读完得到的是“这件事为什么这样发展、作者怎么看”，而不是“视频里依次发生了什么”。四条硬约束：\n（1）**过程叙述最多两节。** 把全片的事件经过合并成**不超过两个章节**，每节内部**不再按视频片段切子节**（不要出现 3.1/3.2/3.3 这样逐幕排列的小节）。这是可数的硬约束——**不要去估算百分比，你算不准**；数章节你数得清。\n（2）**分析必须多于过程。** 机制、判断、归因、作者观点这几块加起来的篇幅，应当**超过**事件经过那两节。实测反例：一篇 6200 字的台儿庄分析，两个过程章节占了 47.5%，唯一的分析章节只占 12.5%——这就是不合格的配比。\n（3）**原话引用要克制**——只引真正有分量的原话（决断、宣言、可作为证据的判断），不要把叙述内容改写成引语、更不要整段转录。\n（4）正文长度与视频的**信息密度**相称，不与视频时长相称：四小时的战役纪录片如果核心只有三个转折，就写三个转折。",
        "按需模块①关键人物与角色：只要视频里出现两个及以上具名的人物、机构或群体，且各自做了不同的事、承担不同角色，就必须单列一节把他们逐个交代清楚——谁是谁、做了什么、起了什么作用、彼此之间是什么关系（上下级、盟友、对手、前后继承、竞争）。**写成条目、一人一条**，不展开成小传、不复述其事迹全过程。判据是“读者读完这一节能不能说出每个人各自干了什么”，不是“作者有没有专门开一节讲人物”：作者把人物分散在时间线里讲的，同样要在这里收拢成一节。只有当全片自始至终只有一个主体、没有第二个承担实质角色的对象时，才整段跳过。",
        "按需模块②关键数字与成果：视频给出的规模、兵力、伤亡、时间跨度、代价、产出等硬数字，只要有三个及以上，就必须集中成一节，**一行一条**，每条写清“对象＋数值＋口径”，按视频原口径保留，不配叙述；不散落在叙述里被稀释，也不许用“大量”“惨重”“显著”替代具体数字。不足三个数字时留在原叙述位置，不单列。",
        "上面三个按需模块是**文末索引，不是扩写正文的许可**。人物与数字被单列出来，恰恰是为了把它们从叙述里**取出来**，不是在叙述里再讲一遍。因此加了这三块之后，正文应当更紧、更短，而不是更长——如果你发现正文因为要“交代清楚”而膨胀，说明方向错了。",
        "按需模块③意义与主题：作者明确点出的历史意义、精神主题或长期影响，单列一节。本块只写作者针对这件事本身给出的评价；作者跳出这件事讲通则的部分仍归延伸解读（见上一条），两者不要混。作者没有给出这类评价时整段跳过，不自行升华。",
        "对时间、地点、人物关系、数字、史料争议和影响范围保留来源边界；视频没有交代的细节不补写。",
    ),
    "portfolio_review": (
        "先抓住作者对本期市场、行业或宏观环境的总判断：只在材料确实谈到时交代发生了什么、作者如何理解，以及支撑判断的关键事实、数据或条件；不要为了凑背景把泛泛行情另立大节。",
        "个股逐一点评是主体。先在心中核对作者明确持有、操作、明确单股建议或持续评价的每个标的；即使本期只交代了一句持仓事实、分红/盈亏、建议或风险，也要在本节留下相应的简短原意，不能因为信息少而遗漏。再按视频真实提及顺序或作者的比较逻辑，写清已有的判断、持有/交易动作、建议、估值或经营依据、预期和风险；视频未披露仓位、比例、代码、价格或交易细节时如实不写，不猜测补全。市场权重股、比较对象、他人持仓或只作背景的点名，必须明确为背景，不要伪装成作者持仓或建议。",
        "当作者对某个公司、行业事件、政策变化或市场机制进行了三环及以上的连续拆解时，保留为独立的“本期特殊议题/逻辑展开”，可有零至两项；不能把这类长推演压回零散的个股点评，也不能在没有完整展开时硬设专题。",
        "作者确实讲解自己的投资框架、估值方法、仓位纪律或风险控制时，再单列“金融方法论/逻辑拆解”，并把它与本期具体交易和事后结果区分开；没有系统展开时不把零散口号拔高成方法论。",
        "把对后续市场、行业或个股的预测单独说明其依赖前提、触发条件和风险边界；已发生事实、作者判断与未来推演不可混写。材料没有未来判断时，不强设结论章节。",
        "逐股正文分析完成后，不再另写“股票信息汇总”章节、表格或名单：系统会在文末以专属组件生成索引。前文必须保留每个标的独有的判断、条件、逻辑和风险，使专属组件缺失时文章仍可独立阅读；即使只是明确的持仓、分红/盈亏、单股建议或风险提及，也要在相应正文位置留下简短原意。不要在文末再次逐项复述名称、持仓/操作、价格、逻辑或风险。专属组件只记录材料明确出现的字段，未知不猜、不搜索、不按常识补齐。",
    ),
}

STRUCTURING_RELATION_EXTENSION = """\n\n# 三类轻量关系结构（本次规则优先于九类旧白名单）

除九种正式组件外，允许以下三个轻量 type；它们只用于：①文章中关系真实存在、但不满足正式组件的字段门槛；②正式组件某一项内部再出现递进、并列或对照关系。不得把普通叙述强行变成它们。

10. generic_progression（轻量递进）：items 每项必填 title、content，按发生/推理顺序排列。节点短时横向展示，长时由页面纵向展示。
11. generic_parallel（轻量并列）：至少两个 items；每项必填 object_name、fields，fields 为 [{label, content}]。label 必须直接取文章已有的小标题/字段名；每个 item 至少要有一条非空 content；没有说明文字的纯标签列表保留正文，不得做成空卡。字段短、对象少时可快速横向比较；说明长时由页面按对象纵向展开。
12. generic_contrast（轻量对照）：items 每项必填 left_label、left_content、right_label、right_content、relation。只用于明确对照、却不需要正式对照卡完整展开的情况。

嵌套规则：第二层若本身是递进、并列、对照关系，只能用以上对应 generic_*，不得再套因果链/时间线/步骤流程/矩阵/角色关系/正式对照卡。证据核验不属于三类关系，嵌套时仍保持 evidence_check；concept_collection 不得嵌套。组件内容优先复用文章已经压缩的表述，只可截短和排版，不得二次解释或新增事实。

概念集并存规则：当文章出现作者命名的术语、缩写或概念，且原文中已有解释其含义、用途或在这套机制中的作用时（同句、相邻段、或后文有定义均可，不必强制“紧邻”），必须收进顶层 concept_collection；不需要再等一段独立的“重要性”评价。**概念集只收读者需要额外理解的术语，不收人物、机构、事件、章节标题、推演步骤名、普通形容语或一读即懂的事实描述。** importance_reason 只能概括原文已说明的用途/作用，不得补充外部知识。即使同一连续块也被因果、对照或 generic_parallel 承载，概念集仍必须保留。概念集是文末知识索引，不替换正文，不属于正文逻辑重复；不得以“同一段已归入关系组件”为由跳过。

优先级与核心洞见硬规则：
1. **同级并列优先于洞见**。同一对象下有两个及以上同级理由、条件、机制、立场或特征时，先用 generic_parallel；即使它位于某张正式关系卡（如 paired_cards）的一侧，也必须作为该 item 的 children 输出轻量 generic_parallel，不能省掉，也不能改做 insight_card。
2. `insight_card` 默认不出。只有一个判断同时串起全文至少两个主章节的核心问题、核心论证与最终判断，且脱离任何单一章节仍完整成立时，才可输出；通常全文至多一张。**不得把单一 ##/### 章节、章节级摘录或某段结论概括成 insight_card。**章节级情绪信号、阶段结论、修辞性表达，以及致敬、情绪收束、价值升华、氛围渲染等，即使句子有力度，也不得生成 insight_card。段落中的局部重点由顶层 `inline_quotes` 承担，不得再生成 insight_card。"""


# 运行时只保留第二遍真正需要的语义规则；完整的产品说明仍在
# docs/spec-structuring-pass-prompt.md，避免把历史解释和机械细节反复塞给模型。
STRUCTURING_SEMANTIC_CORE = """你是文章结构识别器。输入是一篇已经完成的 Markdown 分析文章；只读文章，不得重写、删改、补充或重排任何文字。只输出 JSON，不要解释。

你负责逐节、逐段判断真实关系，而不是分析视频本身：因果用 causal_chain，时间/阶段演进用 timeline，明确先后步骤用 process_steps，多个对象在相同维度比较用 attribute_matrix，角色及关系用 role_relation，成对关系用 paired_cards；不满足正式字段但真实递进、并列、对照时才用 generic_progression、generic_parallel、generic_contrast。普通叙述不硬转组件。

不要只认列表：每节也检查普通段落中的因果推理、概念辨析、阶段演进、角色互动、证据状态。作者命名术语、缩写或概念，且同句/紧邻句解释其含义、用途或机制作用时，必须收进 concept_collection；importance_reason 只概括原文已有作用，它可与该段关系组件并存。段落金句只选独立成立、能给读者带来理解增量的原文判断短句；问题、导语、连续铺垫、标题、列表、普通事实和情绪口号都不选。作者观点本身不自动成为 evidence_check，只有它被当作事实、含无来源关键数字/关键推断，或原文明确标为争议、待核验时才可入卡。

insight_card 默认不出。仅当一个判断同时串起全文至少两个主章节、核心论证和最终判断，且脱离单一章节仍完整成立时才可出一张；优先复用文章明确写出的总判断，保留其关键因果、代价或边界，不能把它稀释成泛泛的行动呼吁。章节结论、情绪收束和价值升华都不是核心洞见。证据组件只能表达文章已有的证据状态，不能假装外部核验。

组件内容应优先复用文章已压缩的表述，只能截短、分栏和排版，不得二次解释或新增事实。第二层递进、并列、对照只能用 generic_*；证据组件可保留专用形式，概念集不得嵌套。每个组件外壳必须有 component_id、type、schema_version="1.0"、items、source_refs、fallback_markdown；没有可靠出处时 source_refs 必须严格写 []，不要写字符串、分析章节名或自造来源。

每个非 concept_collection 组件必须带 anchor={quote, nearby_heading}；quote 必须逐字复制文章原文，nearby_heading 为最近标题。不得输出 placement、section_id、coverage、offset 或指纹：位置、去重和正文替换由代码完成。

输出固定为 {\"components\": [...], \"inline_quotes\": [...], \"candidate_decisions\": [...]}。候选清单中的每个 candidate_id 必须恰好给出 top_level_component、nested_generic 或 keep_text 之一，并写简短原因；前两者必须指向真实 component_id。每个顶层 component_id 只能承载一个连续 candidate；不同候选即使同类型也必须各自生成组件，不能合并到同一张卡。"""


_CROSS_SECTION_CHAIN_PROBE_INSTRUCTION = """你是跨章节长逻辑链判定器。输入是一篇已完成的事件分析 Markdown 文章。

任务：判断文章中是否存在一条**跨章节**的连续传导链（至少三环），即各环分布在不同小节，但彼此构成“前一环导致/放大/改变下一环”的关系。只输出 JSON，不要解释。

输出 JSON 格式：
{
  "has_cross_section_chain": true,
  "reason": "为什么它是连续传导而非多个并列话题",
  "rings": [
    {
      "order": 1,
      "title": "短标题",
      "claim": "该环结论",
      "mechanism": "如何传导到下一环",
      "source_heading": "原文小节标题",
      "source_excerpt": "原文逐字短摘录"
    }
  ]
}

规则：
- 只有能读出至少三环跨章节传导时才 true；否则 false，rings 为空数组。
- 不得把多个相关话题、多个国家反应或普通并列要点凑成链。
- 最多六环。
- source_heading、source_excerpt 必须逐字来自文章。
- 若找不到真实跨章节链，has_cross_section_chain 必须为 false。

文章如下：
"""


def build_cross_section_chain_probe_prompt(article_markdown: str) -> str:
    """为「跨章节长逻辑链探测」实验性 2D 任务组装 Prompt。"""
    return _CROSS_SECTION_CHAIN_PROBE_INSTRUCTION + "\n\n" + (article_markdown or "")


def insert_composition(
    conn: sqlite3.Connection,
    fields: dict[str, Any],
    required: tuple[str, ...],
) -> int:
    """写 prompt_compositions 并返回 id；必填字段缺失/为 None 时 ValueError。"""
    missing = [k for k in required if fields.get(k) is None]
    if missing:
        raise ValueError(f"prompt_compositions 必填字段缺失: {missing}")
    columns = [
        "video_id", "purpose", "final_hash", "modules_json", "final_prompt",
        "composer_version", "protocol_version", "classification_id",
        "classification_snapshot_json", "taxonomy_version_id", "analysis_types_version",
        "candidate_tree_hash", "classifier_policy_version",
    ]
    cur = conn.execute(
        f"INSERT INTO prompt_compositions ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
        [fields.get(c) for c in columns],
    )
    return int(cur.lastrowid)


def compute_final_hash(
    module_entries: list[dict[str, Any]], final_prompt: str, protocol_version: str = PROTOCOL_VERSION,
) -> str:
    """final_hash = sha256(COMPOSER_VERSION|PROTOCOL_VERSION|"id:version;..."|final_prompt)。

    前缀取当前 COMPOSER_VERSION（composer-v2）与 PROTOCOL_VERSION，逻辑本身不变。"""
    module_part = ";".join(f"{int(m['module_id'])}:{int(m['version'])}" for m in module_entries)
    raw = f"{COMPOSER_VERSION}|{protocol_version}|{module_part}|{final_prompt}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _require_node_is_published(conn: sqlite3.Connection, node_id: int) -> dict[str, Any]:
    """节点必须存在且属于最新 published 版本；否则 ValueError。

    **不要求叶子**（2026-08-12 改）：镜头由 merge_domain_lens 沿 L1→本节点整条链合并，
    本来就不依赖叶子——节点浅一点只是镜头少几层，不影响组合。而三层坐标下：
    - depth==1「待细分」按 blueprint §2.12.3 必须能用一级镜头出分析，不得阻断；
    - depth==2 的内容簇即使带三级子节点（v2 的人工智能/艺术/文化史），也是完成态分类。
    继续用叶子做门禁会把这两类合法分类挡在分析之外。
    """
    node = conn.execute(
        "SELECT id, version_id, name FROM taxonomy_nodes WHERE id = ?", (int(node_id),)
    ).fetchone()
    if not node:
        raise ValueError(f"taxonomy_nodes 不存在 id={node_id}")
    published_version_id = taxonomy._latest_published_version_id(conn)
    if published_version_id is None or int(node["version_id"]) != published_version_id:
        raise ValueError(f"节点 id={node_id} 不属于最新 published taxonomy 版本")
    return node


def _render_skeleton_section(skeleton: dict[str, Any], lens: dict[str, Any] | None = None) -> str:
    """渲染分析类型骨架；若传入合并后镜头（merge_domain_lens 结果），把镜头按各 section 的
    lens_slots 填成"领域重点"行，未被任何 section 吸收的类别落到尾部"领域附注"块。

    - lens 为 None（无已发布镜头）→ 骨架按原样渲染，不加任何镜头行；
    - 旧 v2 骨架 section 没有 lens_slots 字段 → 无 section 吸收，镜头全部落入"领域附注"（向后兼容）。
    """
    type_id = str(skeleton.get("type_id") or "")
    name_zh = str(skeleton.get("name_zh") or "")
    lines = [f"分析类型骨架：{name_zh}（{type_id}）", ""]
    # merged：{类别 → text 列表}；无镜头时为空 dict，后续渲染逻辑自然全部跳过
    merged: dict[str, list[str]] = (lens.get("merged") if lens else None) or {}
    if lens:
        lines.append(
            f"领域镜头：{lens.get('path') or ''}"
            "（以下“领域重点/领域附注”来自该领域，仅提示识别重点，不得引入视频外知识）"
        )
        lines.append("")
    consumed_categories: set[str] = set()  # 已被某个 section 的 lens_slots 吸收的镜头类别
    sections = sorted(skeleton.get("sections") or [], key=lambda s: int(s.get("order") or 0))
    for s in sections:
        lines.append(f"- section_id: {s.get('section_id')}｜标题：{s.get('title')}｜顺序：{s.get('order')}")
        lines.append(f"  目的：{s.get('purpose')}")
        lines.append(f"  观察：{s.get('observe')}")
        lines.append(f"  方法：{s.get('method')}")
        # 该 section 声明的 lens_slots：逐个有内容的类别加一行"领域重点·{类别中文名}"
        for cat in (s.get("lens_slots") or []):
            texts = merged.get(cat) or []
            if not texts:
                continue
            consumed_categories.add(cat)
            title = prompt_modules.LENS_CATEGORY_TITLES.get(cat, cat)
            lines.append(f"  领域重点·{title}：{'；'.join(texts)}")
    lines.append("")
    lines.append("以上 section_id 必须在输出的 sections 与组件 placement 中原样使用，不得自造章节 id。")
    # 尾部块：merged 里有内容但没被任何 section 吸收的类别 → 领域附注（按固定类别顺序，稳定输出）
    leftover_lines: list[str] = []
    for cat in prompt_modules.LENS_CATEGORIES:
        if cat in consumed_categories:
            continue
        texts = merged.get(cat) or []
        if not texts:
            continue
        title = prompt_modules.LENS_CATEGORY_TITLES.get(cat, cat)
        leftover_lines.append(f"- {title}：{'；'.join(texts)}")
    if leftover_lines:
        lines.append("")
        lines.append("领域附注：")
        lines.extend(leftover_lines)
    return "\n".join(lines)


def _render_skeleton_as_writing_guide(skeleton: dict[str, Any], lens: dict[str, Any] | None, domain_text_override: str | None = None) -> str:
    """给写作 pass 的压缩自然语言上下文。

    骨架 JSON 仍完整保存在模块库，供第二轮结构化和审计使用；这里不再泄露
    section_id、排序号、lens_slots 等实施细节，避免模型把“内部表格”误当成文章提纲。

    9A：domain_text_override 为用户在「现有内容域」基础上修改的领域提醒文本，
    传入时用它替换系统 domain_lens 的渲染（只影响这一次生成，不写回模块库）。
    """
    name_zh = str(skeleton.get("name_zh") or "本类分析").strip()
    mindsets = [str(x).strip() for x in (skeleton.get("writing_mindset") or []) if str(x).strip()]
    type_id = str(skeleton.get("type_id") or "")
    if not mindsets and type_id in BUILTIN_WRITING_MINDSETS:
        # 保证本轮精修无需等待模块发布；不把 JSON/section_id 等内部实现细节交给写作模型。
        mindsets = list(BUILTIN_WRITING_MINDSETS[type_id])
    if not mindsets:
        # 尚未精修为 writing_mindset 的骨架，先保留最小可用的观察重点；八类打磨时再逐类替换。
        for section in sorted(skeleton.get("sections") or [], key=lambda s: int(s.get("order") or 0)):
            title = str(section.get("title") or "").strip()
            observe = str(section.get("observe") or "").strip()
            if title and observe:
                mindsets.append(f"{title}：{observe}")

    lines = [f"分析类型写作心法：{name_zh}", ""]
    lines.append("把下面内容当作观察顺序，不是固定章节清单；只写视频实际具备的部分。")
    lines.extend(f"- {item}" for item in mindsets)

    if domain_text_override and str(domain_text_override).strip():
        lines.extend(["", "领域提醒（用户自定义，只帮助选择观察角度，不引入视频外知识）："])
        lines.extend(f"- {part}" for part in str(domain_text_override).strip().splitlines() if part.strip())
        return "\n".join(lines)

    merged: dict[str, list[str]] = (lens.get("merged") if lens else None) or {}
    lens_parts: list[str] = []
    for cat in prompt_modules.LENS_CATEGORIES:
        texts = [str(text).strip() for text in (merged.get(cat) or []) if str(text).strip()]
        if not texts:
            continue
        title = prompt_modules.LENS_CATEGORY_TITLES.get(cat, cat)
        lens_parts.append(f"{title}：{'；'.join(texts)}")
    if lens_parts:
        lines.extend(["", "领域提醒（只帮助选择观察角度，不引入视频外知识）："])
        lines.extend(f"- {part}" for part in lens_parts)
    return "\n".join(lines)


def _format_published_at(raw: Any) -> str:
    """videos.published_at（unix 秒字符串）→ 'YYYY-MM-DD'；无法解析时原样返回，空 → '未知'。"""
    text = str(raw or "").strip()
    if not text:
        return "未知"
    if text.isdigit() and len(text) >= 9:
        try:
            return time.strftime("%Y-%m-%d", time.localtime(int(text)))
        except (ValueError, OverflowError, OSError):
            return text
    return text


def _load_writing_transcript(conn: sqlite3.Connection, video_id: int) -> str:
    transcript = conn.execute(
        "SELECT content_text FROM transcripts WHERE video_id = ? ORDER BY id DESC LIMIT 1",
        (video_id,),
    ).fetchone()
    return (transcript["content_text"] or "").strip() if transcript else ""


def _render_video_input(
    conn: sqlite3.Connection,
    video_id: int,
    *,
    summary_override: str | None = None,
    transcript_override: str | None = None,
) -> str:
    """视频输入段：四个明确分隔的来源块（标题/简介/正式标准化总结/字幕）。

    来源分层与冲突处理规则见统一质量规则 v5 第 11/13 条：「视频讲了什么、什么时候
    发生、作者如何解释」以字幕为准；简介中的论文/链接/参考文献只能表述为"视频简介
    列出的参考资料"；正式标准化总结仅作防漏索引，不是事实优先来源，与字幕或发布
    时间冲突时以字幕和发布时间为准。
    正式总结取 summaries 中 summary_type='formal' 的最新一条（无则写"（无）"）。
    【视频标题】块附视频发布时间：相对时间（今年/最近/六年前等）只能按它换算。
    """
    video = conn.execute(
        "SELECT v.title, v.description, v.published_at, c.name AS creator_name "
        "FROM videos v LEFT JOIN creators c ON c.id = v.creator_id WHERE v.id = ?",
        (int(video_id),),
    ).fetchone()
    if not video:
        raise ValueError(f"videos 不存在 id={video_id}")
    if summary_override is not None:
        summary_text = summary_override.strip()
    else:
        summary = conn.execute(
            "SELECT content_markdown FROM summaries "
            "WHERE video_id = ? AND summary_type = 'formal' ORDER BY id DESC LIMIT 1",
            (int(video_id),),
        ).fetchone()
        summary_text = (summary["content_markdown"] or "").strip() if summary else ""
    transcript_text = transcript_override if transcript_override is not None else _load_writing_transcript(conn, int(video_id))
    return (
        "视频输入（四个来源，使用规则见「统一质量规则」来源分层条目）：\n\n"
        "【视频标题】\n"
        f"{video['title']}（UP主：{video['creator_name'] or '未知'}）\n"
        f"发布时间：{_format_published_at(video['published_at'])}\n"
        "（只换算视频中实际出现的相对时间，以本条发布时间为准，"
        "不得按你自己的当前时间猜测）\n\n"
        "【视频简介】\n"
        f"{video['description'] or '（无）'}"
        "（简介中列出的论文、链接、参考文献只能表述为“视频简介列出的参考资料”，不得当成视频正文叙述）\n\n"
        "【正式标准化总结】（仅作防漏索引：写作前逐项检查其中的关键数字、时间、案例和误解澄清；"
        "若视频确实讲过，必须保留在正文或组件中；本块不是事实优先来源，不可当作字幕外的事实证据；"
        "本块与字幕或发布时间冲突时，以字幕和发布时间为准）\n"
        f"{summary_text or '（无）'}\n\n"
        "【字幕】（“视频讲了什么、什么时候发生、作者如何解释”以本块为准）\n"
        f"{transcript_text or '（无字幕）'}"
    )


def _load_current_knowledge_classification(
    conn: sqlite3.Connection, classification_id: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """读取并校验写作/结构化两段都会使用的当前正式分类。

    校验分类存在且 current、为知识视频、绑定已发布叶节点和有效分析类型。
    """
    rec = conn.execute(
        "SELECT * FROM video_classifications WHERE id = ?", (int(classification_id),)
    ).fetchone()
    if not rec:
        raise ValueError(f"video_classifications 不存在 id={classification_id}")
    if int(rec["is_current"]) != 1:
        raise ValueError(f"分类 id={classification_id} 不是当前生效记录（is_current=0），不能用于组合")
    if rec["knowledge_status"] != "knowledge":
        raise ValueError(
            f"分类 id={classification_id} 的 knowledge_status={rec['knowledge_status']!r}，"
            "non_knowledge/unclassified 不得进入分析组合器"
        )
    if rec["node_id"] is None or not rec["analysis_type_id"]:
        raise ValueError(f"分类 id={classification_id} 缺 node_id/analysis_type_id")
    _require_node_is_published(conn, int(rec["node_id"]))
    type_id = str(rec["analysis_type_id"])
    atype = conn.execute(
        "SELECT type_id, name_zh FROM analysis_types WHERE type_id = ?", (type_id,)
    ).fetchone()
    if not atype:
        raise ValueError(f"analysis_types 不存在 type_id={type_id}")
    return rec, atype


def compose_typed_analysis(
    conn: sqlite3.Connection,
    classification_id: int,
    save: bool = True,
) -> dict[str, Any]:
    """按当前生效分类组合旧版“写作+组件 JSON”一体 Prompt。

    保留给旧影子链与历史结果回放；正式默认生成链将改走 compose_typed_writing。
    """
    rec, _atype = _load_current_knowledge_classification(conn, classification_id)
    type_id = str(rec["analysis_type_id"])

    quality = prompt_modules.get_published(conn, "quality_rule", "global")
    if not quality:
        raise ValueError("缺少 published 的统一质量规则模块（quality_rule/global）")
    skeleton_mod = prompt_modules.get_published(conn, "type_skeleton", type_id)
    if not skeleton_mod:
        raise ValueError(f"缺少 published 的类型骨架模块（type_skeleton/{type_id}）")
    protocol = prompt_modules.get_published(conn, "component_protocol", "global")
    if not protocol:
        raise ValueError("缺少 published 的结构组件协议模块（component_protocol/global）")
    skeleton = json.loads(skeleton_mod["content"])
    lens = prompt_modules.merge_domain_lens(conn, int(rec["node_id"]))

    # 组合顺序固定：质量规则 → 骨架（镜头填槽，可无）→ 组件协议 → 输出协议
    module_entries: list[dict[str, Any]] = [
        {"module_id": int(quality["id"]), "layer": "quality_rule",
         "module_key": quality["module_key"], "version": int(quality["version"])},
        {"module_id": int(skeleton_mod["id"]), "layer": "type_skeleton",
         "module_key": skeleton_mod["module_key"], "version": int(skeleton_mod["version"])},
    ]
    # 镜头继承链全部参与者按 L1→叶顺序记录（即使本次未命中也记录 merge 结果来源为空链）
    for p in (lens["participants"] if lens else []):
        module_entries.append({"module_id": p["module_id"], "layer": "domain_lens",
                               "module_key": p["module_key"], "version": p["version"]})
    module_entries.append({"module_id": int(protocol["id"]), "layer": "component_protocol",
                           "module_key": protocol["module_key"], "version": int(protocol["version"])})

    # composer-v2：镜头不再是独立段，而是经骨架 lens_slots 填槽进入（无镜头时骨架按原样渲染）
    parts = [
        quality["content"],
        _render_skeleton_section(skeleton, lens),
        protocol["content"],
        _OUTPUT_PROTOCOL_TEXT,
        _render_video_input(conn, int(rec["video_id"])),
    ]
    final_prompt = "\n\n---\n\n".join(parts)
    final_hash = compute_final_hash(module_entries, final_prompt)

    composition_id: int | None = None
    if save:
        snapshot = {
            "status": rec["knowledge_status"],
            "node_id": int(rec["node_id"]),
            "path_text": rec["path_text"],
            "analysis_type_id": type_id,
            "confidence": rec["confidence"],
        }
        composition_id = insert_composition(
            conn,
            {
                "video_id": int(rec["video_id"]),
                "purpose": "typed_analysis",
                "final_hash": final_hash,
                "modules_json": json.dumps(module_entries, ensure_ascii=False),
                "final_prompt": final_prompt,
                "composer_version": COMPOSER_VERSION,
                "protocol_version": PROTOCOL_VERSION,
                "classification_id": int(rec["id"]),
                "classification_snapshot_json": json.dumps(snapshot, ensure_ascii=False),
            },
            TYPED_COMPOSITION_REQUIRED,
        )
    return {
        "composition_id": composition_id,
        "final_prompt": final_prompt,
        "final_hash": final_hash,
        "modules": module_entries,
    }


def compose_typed_writing(
    conn: sqlite3.Connection,
    classification_id: int,
    save: bool = True,
) -> dict[str, Any]:
    """组合类型化分析的写作 pass。

    写作模型交付 Markdown 正文及独立附注。组件识别仍使用单独的 composition。
    """
    rec, atype = _load_current_knowledge_classification(conn, classification_id)
    type_id = str(rec["analysis_type_id"])
    quality = prompt_modules.get_published(conn, "quality_rule", "global")
    if not quality:
        raise ValueError("缺少 published 的统一质量规则模块（quality_rule/global）")
    skeleton_mod = prompt_modules.get_published(conn, "type_skeleton", type_id)
    if not skeleton_mod:
        raise ValueError(f"缺少 published 的类型骨架模块（type_skeleton/{type_id}）")
    skeleton = json.loads(skeleton_mod["content"])
    video_id = int(rec["video_id"])
    check, lens = subject_writing.writing_discipline(conn, int(rec["node_id"]))

    module_entries: list[dict[str, Any]] = [
        {"module_id": int(quality["id"]), "layer": "quality_rule",
         "module_key": quality["module_key"], "version": int(quality["version"])},
        {"module_id": int(skeleton_mod["id"]), "layer": "type_skeleton",
         "module_key": skeleton_mod["module_key"], "version": int(skeleton_mod["version"])},
    ]
    for participant in (lens["participants"] if lens else []):
        module_entries.append({"module_id": participant["module_id"], "layer": "domain_lens",
                               "module_key": participant["module_key"], "version": participant["version"]})

    transcript = _load_writing_transcript(conn, video_id)
    base_prompt = subject_writing.render_writing_prompt(
        conn, video_id, skeleton, check, lens, board=None, transcript=transcript,
    )
    final_prompt = subject_writing.topic_prompt(
        base_prompt, subject_writing.contrast_examples(transcript.splitlines()),
    )
    final_hash = compute_final_hash(module_entries, final_prompt, WRITING_PROTOCOL_VERSION)
    composition_id: int | None = None
    if save:
        snapshot = {
            "status": rec["knowledge_status"],
            "node_id": int(rec["node_id"]),
            "path_text": rec["path_text"],
            "analysis_type_id": type_id,
            "confidence": rec["confidence"],
        }
        composition_id = insert_composition(
            conn,
            {
                "video_id": int(rec["video_id"]),
                "purpose": "typed_analysis_writing",
                "final_hash": final_hash,
                "modules_json": json.dumps(module_entries, ensure_ascii=False),
                "final_prompt": final_prompt,
                "composer_version": COMPOSER_VERSION,
                "protocol_version": WRITING_PROTOCOL_VERSION,
                "classification_id": int(rec["id"]),
                "classification_snapshot_json": json.dumps(snapshot, ensure_ascii=False),
            },
            TYPED_COMPOSITION_REQUIRED,
        )
    return {
        "composition_id": composition_id,
        "final_prompt": final_prompt,
        "final_hash": final_hash,
        "modules": module_entries,
        "analysis_type_id": type_id,
        "transcript": transcript,
        "analysis_type_name": str(atype["name_zh"] or skeleton.get("name_zh") or type_id),
    }


def _structuring_instruction() -> str:
    """返回运行时语义核心；完整规格留在文档供人审阅，不重复消耗模型上下文。"""
    return STRUCTURING_SEMANTIC_CORE


# 2B/2C 运行时只使用下面的窄协议，而不是历史 component_protocol 的整篇说明。
# 清洗器仍是唯一的字段/白名单/锚点权威，模型只需要知道本批可选择的结构及最小外壳。
_RELATION_BATCH_INSTRUCTION = """你是 2B 关系组件裁决器。只读给出的候选块和每块的短上下文；
不得重写文章、不得引用候选外内容、不得从视频字幕或知识库补充信息。只判断真实关系并输出对应组件；
候选块与组件的连续正文归属、替换范围由代码根据已验证 anchor 机械计算，你不负责填写。
只能选：causal_chain、timeline、process_steps、attribute_matrix、
paired_cards、generic_progression、generic_parallel、generic_contrast。不得输出 concept_collection、evidence_check、role_relation、
inline_quotes、insight_card。

输出单个 JSON：{"components":[...],"candidate_decisions":[],"inline_quotes":[]}。每张卡外壳固定为
{"component_id":"...","type":"...","schema_version":"1.0","items":[...],"fallback_markdown":"...","source_refs":[],"anchor":{"quote":"...","nearby_heading":"..."}}。
**硬约束：items 必须是非空数组；每个 item 必须填满所选 type 的全部字段。候选 text 不能填满就不要输出该卡，绝不输出空 items、空字段或半成品。**
`member_candidate_ids` 多于一项表示同一标题下原本相交的相邻段已被代码合成一个连续候选窗：它必须只生成一张覆盖整窗的完整关系卡，或整体保留正文；不得拆成多张卡，也不得只取其中一段。
**anchor.quote 只能从同一候选 JSON 的 text 字段逐字复制；before/after 只是理解上下文，绝不可作为 quote 或卡片事实来源。**
**每个 candidate_id 必须恰好给一条回执**：`{"candidate_id":"...","decision":"component|keep_text","reason":"..."}`。`component` 表示已生成一张承载该候选的关系卡；`keep_text` 表示它不构成真实关系结构，必须说明保留正文的原因。不得漏答、重复或留空；该回执仅供审计，卡片归属与正文替换仍由代码按逐字 anchor 决定。
**attribute_matrix 用于两项及以上同类对象被放在同一维度上逐一说明**：只要能读成“行＝对象，列＝维度”，就用它。**不要求存在反差、双标或对立**，也不要求每个对象的字段一样齐——普通的逐项交代同样成立，例如“十几个行业各自的利润涨跌”“四只标的各自的估值水平”“三项要求各自的适用条件”。**这些对象散落在普通段落里、没有专门的“数字清单”章节时同样成立**：只要同段/相邻段落能读出多个对象在同一维度上的各自数值，就归为矩阵，不得因为“不是列表”或“没有小节标题”就降级或 keep_text。**维度只有一个时也是矩阵**（单列表格），不得因为“字段太少”而降级为 generic_parallel；各对象维度不齐时，取并集作为 columns，某对象缺该维度就填“未提供”，不得因此降级。`items` 至少两条，绝不能把“一个主题的多个角度”做成只有一行的矩阵。若确实只有两方且构成明确对立，优先 paired_cards 或 generic_contrast。
**role_relation 用于两个及以上具名人物/机构/群体各自做了不同的事、承担不同角色**：只要能读出“谁是谁、做了什么、起了什么作用、彼此什么关系（上下级/盟友/对手/竞争）”，就用它，角色散落在普通段落而非专门的“人物章节”时同样成立。**有相关性才显示，无相关性不硬造**：只有正文确实出现 ≥2 个具名主体且各自有实质作用时才出卡；全片只有一个主体、或只是“被访谈者/讲述者/解说者”这类单一身份时，不得硬造 role_relation；人物只是被顺带提及、没有承担实质角色时也不出。`items` 至少两条。
**generic_parallel 用于至少两项同级展开，且各项之间没有可横向对齐的共同维度**：典型是同一主题下边界清楚的多个并列侧面（例如“财政压力 / 监管技术 / 公平目标”），把每个侧面作为一条 item，并在 fields 中写其说明。**若各项其实是“同类对象各自被交代了同一件事”（多个行业各自的涨跌、多只标的各自的估值、多个方案各自的适用条件），那是 attribute_matrix，不是 generic_parallel**——哪怕每个对象只有一个字段、哪怕字段名在各项间略有出入，也应先归并为矩阵的列。多个不同话题的“核心观点速览”、产品/市场/技术/品牌等杂糅摘要，并不因恰好是列表就形成并列卡，应该保留正文；只有读者能用同一问题横向阅读每一项时才出卡。单一政策下的松散措施、单组数据罗列、待核验事项、没有清楚并列维度的杂项理由，均不得使用 generic_parallel；它们没有合适的其他关系类型时应 `keep_text`。一体两面、政策与现实反差、双向作用或明确正反对照，优先 generic_contrast（字段足够时用 paired_cards），不要误作 generic_parallel。
**长因果链必须整体成卡，不得拆散**：如果一个连续编号块呈现“起点/条件 → 机制/传导 → 结果/扩散 →（反馈/再影响）”的完整传导关系，即使它很长、包含多个子环节，也必须整体判为一张 `causal_chain`，由该卡的 items 承载每一环；不允许把它拆成多张 `generic_parallel` 或只取其中几环。只有各编号项之间确实是同级并列、可横向比较时，才用 `generic_parallel`。
**案例/故事/场景/原话不自动成并列卡**：作者用来支撑论点的具体案例、人物经历、场景描写、原话引用，即使以多条 bullet 出现，也不天然构成 `generic_parallel`。只有当作者明确在同一组字段下对多个案例进行横向比较（如“案例 A 与案例 B 在成本/效果上的差异”）时才可出卡；否则这些材料只是论证的例证，必须 `keep_text`，保留正文叙事和原话细节，不得用卡片替换。
**类型优先级**：只有文章的主线确实是“何时发生了什么、随后如何演变”时，且至少两个节点有可解析日期/年份/历史定位词（如“近200年”“二战之后”“20世纪60年代”），才用 timeline；日期只是给“选择/条件/原因 → 风险或机制 → 结果/危机/代价”提供事实锚点时，必须优先 causal_chain，不得因日期多而改做时间线。没有因果而只是时间推进，才用 timeline；一组数字/事实本身没有关系时保留正文，交给证据核验通道，不得硬做关系卡；上述因果即使文字跨同一候选窗的两段，也优先 causal_chain。
**signals 含 timeline 的候选**：代码已识别到该连续列表带有至少两个独立时间标记（如“近200年”“二战之后”“20世纪60年代”）。默认应优先判为 timeline，只要块的主线是按时间推进“何时发生了什么、随后如何演变”；即使块内同时出现概念对照，也只有当概念对照才是该块的真正主线、时间词只是附带背景时，才可改用 generic_contrast 或 keep_text。不得因为存在概念差异就忽略独立时序结构，也不得为了补覆盖率或回应 signal 而强行生成组件。
**signals 含 people 的候选**：代码已识别到 ≥2 个具名人物+表述动词。默认应优先判 role_relation，只要这些人物各自做了不同的事、承担不同角色（上下级/盟友/对手/竞争）；若他们只是顺带被提及、没有各自实质作用，或只有一个主体（被访谈者/讲述者不算主要人物），则 keep_text，不得硬造 role_relation。
**signals 含 numbers 的候选**：代码已识别到 ≥2 个带单位数字。检查这些数字是否多个对象在同一维度上（行=对象，列=维度）：是则 attribute_matrix；若只是同一对象的多个指标、或数字之间没有可横向比较的维度，则 keep_text（单个可核验数字交 2C 证据核验，不在这里硬做关系卡）。
generic_parallel 的完整有效最小例子（字段和文字均须来自**同一候选 text**，只作格式示例）：`{"component_id":"parallel_01","type":"generic_parallel","schema_version":"1.0","items":[{"object_name":"对象甲","fields":[{"label":"诉求","content":"争取更大市场"},{"label":"约束","content":"受预算限制"}]},{"object_name":"对象乙","fields":[{"label":"诉求","content":"维持既有份额"},{"label":"约束","content":"受规则限制"}]}],"fallback_markdown":"- 对象甲：诉求……；约束……\n- 对象乙：诉求……；约束……","source_refs":[],"anchor":{"quote":"- 对象甲：诉求……；约束……","nearby_heading":"比较"}}`。
最小 item 模板（字段名不可改）：causal_chain 的 label/input_or_cause/mechanism/result；timeline 的 time_or_stage/title/description；process_steps 的 step_no/title/action；**attribute_matrix 的 item 用 object_name/attributes，并且必须在卡片外壳上同时给出 `columns`:[{"key":"...","label":"..."}]——`key` 必须与 attributes 里的键逐字一致，缺 `columns` 的矩阵会被判为不合规而降级**；role_relation 的 role_name/function；paired_cards/generic_contrast 的 left_label/left_content/right_label/right_content/relation；generic_progression 的 title/content；generic_parallel 的 object_name/fields:[{label,content}]（content 非空）。
不得输出 coverage、offset、placement 或指纹。"""

_SEMANTIC_BATCH_INSTRUCTION = """你是 2C 附加型语义组件裁决器。只读给出的原文候选句和极短上下文，
不得改写或补充文章，不读字幕、标准化总结、骨架或候选外全文。概念、待核验和金句都是附加显示：绝不替换或隐藏正文。

只允许输出 concept_collection、evidence_check、role_relation 和 inline_quote_candidate_ids：
- concept_collection：原文命名术语、缩写或概念，且原文中已有解释（同句/相邻段/后文有定义均可，不必强制“紧邻”）时就收录；items 每项需 canonical_name、context、importance_reason。importance_reason 只能写原文已有的用途/作用，不必另找价值判断；一个科普段落有多个已解释术语时可同时收录，不能只挑“最核心”的一个。只收需要额外理解的术语；人物、机构、事件、章节标题、推演步骤名、普通形容语和一读即懂的事实描述一律不收。
  **本批候选里没有一个术语符合上述条件时，就不要输出 concept_collection 这个组件。**不出概念集是合法结果；输出一个 items 为空的外壳不是——空外壳会被直接丢弃，这一批的概念集等于白跑。
- role_relation（关键人物）：原文出现两个及以上具名人物/机构/群体，且各自做了不同的事、承担不同角色、起了不同作用时，生成一张 role_relation 组件——items 每项 role_name（人名/机构/群体）+ function（做了什么、起了什么作用、彼此什么关系）。**有相关性才显示，无相关性不硬出**：只有 ≥2 个具名主体且各有实质作用时才出；全片只有一个主体、或只是“被访者/讲述者/解说者”这类单一身份时，不得输出 role_relation；人物只是被顺带提及、没有实质角色时也不出。只从本次下发的 people 候选取材，不读候选外全文；本批 people 候选凑不齐 ≥2 个有实质作用的人物时，不输出这个组件。
- evidence_check：仅当原文中的无来源事实、关键推断或争议/待核验会影响文章结论时收录；作者观点本身不自动入卡。
  相同类型的核验点合并为一项；items 每项需 claim、status、explanation，status 只能是 verified/supported/uncertain/disputed/opinion。
  **没有符合条件的核验点时，同样不要输出 evidence_check 这个组件。**
- inline_quote_candidate_ids：只从本次下发的语义候选中选金句，返回候选的 candidate_id 字符串数组（如 ["semantic_03", ...]）。
  不要输出 quote/text/excerpt/anchor/offset 或任何组件外壳；问题、导语、连续铺垫、标题、列表或情绪口号不选。
  同一自然段最多一条；没有合适候选时返回空数组。

输出单个 JSON：{"components":[...],"inline_quote_candidate_ids":[...],"candidate_decisions":[]}。
**components 允许是空数组；但数组里的任何组件，items 都不得为空——没有合格内容就整个组件不要输出，不要给空外壳。**
每个组件必须有 component_id、
type、schema_version="1.0"、items、fallback_markdown、source_refs:[]；除 concept_collection 外还必须带
anchor:{quote,nearby_heading}，quote 必须逐字来自候选。**inline_quote_candidate_ids 只能填本次下发的语义候选 candidate_id；空数组合法；禁止输出任何 quote/text/excerpt/anchor/offset/组件外壳。**
不得输出 role_relation 以外的任何关系组件（因果链/时间线/步骤/矩阵/对照等）、insight_card、coverage、offset、placement 或指纹。"""

_INSIGHT_WINDOW_INSTRUCTION = """你是整篇核心洞见的极轻量守门器。只读文章目录、开头和结尾窗口，
以及（如提供）一个中段核心块；不读全文、不补充视频事实。只有一个判断同时串起至少两个主章节、
核心论证与最终判断，且不是某一节的阶段结论或情绪升华时，才输出一张 insight_card；否则输出空数组。
若 core_section 为空，或无法把 core_section 的总机制/总判断与 ending 的最终判断诚实地连成跨章节洞见，
必须输出空数组。输出洞见时必须综合 core_section 与 ending，不能只复述 ending 的一句悲观、呼吁或情绪收束。
洞见必须优先复用窗口内已经明确写出的总判断，保留其核心论证与最终判断中的关键限定，不得改写成“应当重视/必须行动”之类泛泛呼吁。通常至多一张。

输出单个 JSON：{"components":[...],"inline_quotes":[],"candidate_decisions":[]}。insight_card 必须有
component_id、type="insight_card"、schema_version="1.0"、items:[{statement:"..."}]、fallback_markdown、
source_refs:[]、anchor:{quote,nearby_heading}；quote 必须逐字来自窗口。不得输出 coverage、offset、placement、
其他组件或任何解释。章节级情绪结论、价值升华、修辞性口号一律不得生成洞见。"""


_STOCK_HOLDINGS_SUMMARY_INSTRUCTION = """你是持仓复盘的股票汇总整理器。输入是一篇已经完成的 Markdown 分析文章；只读文章，不搜索外部行情、不猜测股票代码、不补全视频未明确给出的信息。

任务：在文末输出一张 `stock_holdings_summary` 组件，作为全文被实质性讨论的股票/资产及单股投资建议的索引汇总。该组件不是重复分析，只汇总关键字段。

收录范围：文章中被实质性讨论的股票/资产都要收入，包括——
- 作者明确持有的持仓；
- 本期加仓/减仓/清仓的对象；
- 作者明确说计划买入/卖出的对象；
- 作者列为关注/观察的对象；
- 作者明确建议买入、卖出、回避或推荐的单体股票；
- 用作对冲的工具或标的；
- 被展开估值、投资逻辑或风险分析的对象。
凡文章写明作者持有（含任何账户）、计划买卖或展开评价的标的，必须收入，不得遗漏。
作者明确持有的标的，即使正文只保留了分红、盈亏、持仓状态或单条风险这一句简短事实，也属于可收录对象；不能把“没有长篇估值分析”当作排除理由。作者对单体股票给出明确建议时，即使未说明自己持有，也同样收录，但必须标为非持仓建议。
作者以自己的组合、账户或交易软件记录说明某只股票的股息、分红、盈亏、浮盈、回撤或持仓表现时，即使句中没有直接出现“持有”二字，也是在交代作者的实际持仓/操作，必须收录并标为“持仓/已操作”。
交易回顾或换仓历史中明确列出的对象同样属于实质讨论：若文章明确写出“卖出 A、换入 B、C”一类操作，A、B、C 均须收录；不得因为它们没有独立小标题，或只出现在交易叙述里而遗漏。
只收录明确的单个股票、基金、REIT 等具体资产；行业、板块、指数、市场风格和泛称（如“白酒板块”“科技股”）绝不作为一条资产收入。
状态要读完整上下文：若小节开头已经说明“作者持仓中/作者组合中”的一组标的，紧随其后的无风险、有风险、需关注等列表项均继承为“持仓/已操作”，不能因为单项没有再次写“持有”而降成未说明。
反过来，“买入的投资者”“市场参与者”“读者持有者”等第三方表述不等于作者本人持仓；若没有作者自己的操作、持仓或单股建议，不得把这类名称收入，也不得标为持仓。
只被顺带点名、没有任何分析信息（逻辑、操作、估值、风险均无）的名称不要收入。

输出单个 JSON：{"components":[...],"inline_quotes":[],"candidate_decisions":[]}。只允许输出 **一张** `type="stock_holdings_summary"` 组件；没有被实质性讨论的股票/资产时输出空数组。

组件外壳必填：
- component_id（本分析内唯一）
- type="stock_holdings_summary"
- schema_version="1.0"
- title（例如"股票与投资建议"）
- fallback_markdown（组件无法渲染时的 Markdown 降级文本）
- source_refs:[]（允许空数组；只允许 analysis_section）

items 每一项是一条股票/资产，字段：
- stock_name：股票/资产名称（必填，按文章原文记录，不修正音近或错别字名称）
- stock_code：股票代码；视频/文章未明确给出时写"未提供"
- sector：板块/行业；未明确时写"未提供"
- investment_logic：作者投资逻辑/估值判断；未明确时写"未提供"
- period_change：本期涨跌/持仓或操作变动；必须写明该标的对作者的状态（如"持有"/"加仓"/"减仓"/"计划买入"/"仅关注"/"对冲"），区分作者实际持仓与只是提及或关注，不得把提及写成持仓；未明确时写"未提供"
- position_status：只允许"持仓/已操作"、"非持仓建议"或"未说明"。作者明确持有、加减仓、卖出等实际操作时写"持仓/已操作"；作者只给出买卖、关注、推荐或回避建议、未说明自己持有时写"非持仓建议"；不能判断时写"未说明"。
- outlook_risk：预期/风险点；未明确时写"未提供"

注意：
- 不要按公司名称推断代码。
- 不要补全视频没有提到的涨跌、板块或估值数字。
- 收录判断只看文章是否给出实质性讨论；被收入的条目若个别字段缺失，填"未提供"。
- 没有任何可收录对象时输出空数组；只要已判断存在任一可收录对象，必须输出至少一条 item，绝不可用空 items 组件代替。
- 不要输出 coverage、offset、placement、其他组件或任何解释。"""


# ── 2B 超长单个候选的二次切分（6E）──────────────────────────────────────
# _chunk_candidates 按“块数 + 累计字数”切批，拦不住“单块本身就超长”：章节合并 /
# 少而长的段落会形成一个巨大的候选块，第一批就撑爆 240s 超时丢组件。这里对超长
# 单块按自然边界（空行段落 > 列表项 > 句末）二次切分，保持锚点：每个子块带精确
# 绝对 offsets + 同一 heading，仍能被锚回原文、被清洗器归属。阈值可配置：
# 环境变量 STRUCTURING_2B_SINGLE_CHUNK_CHARS（默认 4800）。
MAX_2B_SINGLE_CANDIDATE_CHARS = int(os.environ.get("STRUCTURING_2B_SINGLE_CHUNK_CHARS", "4800"))


# ── 2B/2C 切批参数（W1：环境变量可调，默认值保持现状）────────────────────────
# 供 R2 合批档位对照实验调参：实验时 export 覆盖，不改代码。默认值 = 现状参数
#（2B 8/9600/4000、2C 15/7000）；档 1 实验值（2B 16/20000、2C 30/14000）只在
# 对照实验通过 J10 质量阈值后才翻进默认值，归属 A 的部署节奏。
# 注意：模块级读取环境变量，须在用例进程启动前 export 生效。
MAX_2B_BATCH_ITEMS = int(os.environ.get("STRUCTURING_2B_MAX_ITEMS", "8"))
MAX_2B_BATCH_CHARS = int(os.environ.get("STRUCTURING_2B_MAX_CHARS", "9600"))
FIXED_2B_BATCH_OVERHEAD = int(os.environ.get("STRUCTURING_2B_FIXED_OVERHEAD", "4000"))
MAX_2C_BATCH_ITEMS = int(os.environ.get("STRUCTURING_2C_MAX_ITEMS", "15"))
MAX_2C_BATCH_CHARS = int(os.environ.get("STRUCTURING_2C_MAX_CHARS", "7000"))
# 2C 原先未传 fixed_overhead，名义 max_chars 与实际 prompt 尺寸脱节（实测固定指令
# 1,802 字/批）——正是 6E 台儿庄超时的成因（A 裁决 1b 点名要修）。默认 2000 = 实测
# 1,802 取整留余量，与 2B「上限含固定开销」的口径对齐。
FIXED_2C_BATCH_OVERHEAD = int(os.environ.get("STRUCTURING_2C_FIXED_OVERHEAD", "2000"))


def _rightmost_natural_boundary(window: str) -> int:
    """在窗口内找最靠右的自然切分点（优先级：空行 > 列表项行首 > 句末 > 逗号/顿号/冒号）。

    返回切点位置（下一段从该位置开始）：空行/句末切在之后，列表项切在标记之前。
    找不到任何自然边界时返回整个窗口长度（最后手段的等长切分）。
    """
    for m in reversed(list(re.finditer(r"\n[ \t]*\n", window))):
        return m.end()
    for m in reversed(list(re.finditer(r"(?m)^\s*(?:[-*+]|\d+[.、])\s+", window))):
        return m.start()
    for m in reversed(list(re.finditer(r"[。！？；]", window))):
        return m.end()
    for m in reversed(list(re.finditer(r"[，、：]", window))):
        return m.end()
    return len(window)


def _split_text_natural(text: str, max_chars: int) -> list[str]:
    """把一段连续原文切成 ≤max_chars 的逐字子块（子块首尾相接 == 原文，保证可锚回）。"""
    if len(text) <= max_chars:
        return [text]
    pieces: list[str] = []
    start = 0
    while len(text) - start > max_chars:
        window = text[start:start + max_chars]
        cut = _rightmost_natural_boundary(window)
        if cut <= 0:
            cut = max_chars
        pieces.append(text[start:start + cut])
        start += cut
    pieces.append(text[start:])
    return pieces


def _split_oversized_relation_candidate(
    candidate: dict[str, Any], markdown: str, max_chars: int
) -> list[dict[str, Any]]:
    """把单个超长关系候选按自然边界拆成子候选（锚点保持）。

    子候选保留原 heading / kind / signals，offsets 为子块在文章中的精确绝对范围；
    candidate_id 派生自原 id（candidate_03 → candidate_03_s1 …），成员列表指回自身，
    让 2B 把每个子块当作独立候选裁决（不再触发“整窗必须一张卡”的规则）。
    """
    start = int(candidate.get("start_offset") or 0)
    end = int(candidate.get("end_offset") or start)
    raw = markdown[start:end]
    pieces = _split_text_natural(raw, max_chars)
    subs: list[dict[str, Any]] = []
    offset = start
    for idx, text in enumerate(pieces):
        piece_start = offset
        piece_end = offset + len(text)
        excerpt = markdown[piece_start:piece_end].strip()
        if not excerpt:
            offset = piece_end
            continue
        sub_id = f"{candidate['candidate_id']}_s{idx}"
        subs.append({
            "candidate_id": sub_id,
            "heading": candidate.get("heading"),
            "start_offset": piece_start,
            "end_offset": piece_end,
            "excerpt": excerpt,
            "item_count": 0,
            "kind": candidate.get("kind"),
            "signals": candidate.get("signals") or [],
            "member_candidate_ids": [sub_id],
            "split_from": candidate.get("candidate_id"),
        })
        offset = piece_end
    return subs


def _split_oversized_relation_candidates(
    candidates: list[dict[str, Any]], markdown: str, max_chars: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """对所有超长单候选做二次切分。返回 (新候选列表, 切分事件列表)。"""
    out: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    for candidate in candidates:
        excerpt = str(candidate.get("excerpt") or "")
        if len(excerpt) <= max_chars:
            out.append(candidate)
            continue
        subs = _split_oversized_relation_candidate(candidate, markdown, max_chars)
        events.append({
            "candidate_id": candidate.get("candidate_id"),
            "heading": candidate.get("heading"),
            "kind": candidate.get("kind"),
            "excerpt_len": len(excerpt),
            "pieces": len(subs),
            "piece_ids": [s["candidate_id"] for s in subs],
        })
        logger.warning(
            "6E 2B 超长候选二次切分：%s（%s，%d 字 → %d 块：%s）",
            candidate.get("candidate_id"), candidate.get("heading"), len(excerpt), len(subs),
            ",".join(s["candidate_id"] for s in subs),
        )
        out.extend(subs)
    return out, events


def _chunk_candidates(
    candidates: list[dict[str, Any]], *, max_items: int, max_chars: int,
    size_fn=None, fixed_overhead: int = 0,
) -> list[list[dict[str, Any]]]:
    """稳定地把候选按大小分批，避免一段一调，也避免单批重新膨胀成全文。

    size_fn：单个候选渲染进 prompt 的真实尺寸（缺省 excerpt+300）；
    fixed_overhead：每批共享的指令文本长度。两者都计入上限判定——原先只按
    excerpt+300 估，漏掉 before/after 短上下文与 JSON 外壳，实际 prompt 比上限
    大出一截，11k 字符的批次在 240s 超时线边缘反复打转（6E 台儿庄两跑两中）。
    """
    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    chars = fixed_overhead
    for candidate in candidates:
        size = size_fn(candidate) if size_fn else len(str(candidate.get("excerpt") or "")) + 300
        if current and (len(current) >= max_items or chars + size > max_chars):
            batches.append(current)
            current, chars = [], fixed_overhead
        current.append(candidate)
        chars += size
    if current:
        batches.append(current)
    return batches


def _save_structuring_composition(
    conn: sqlite3.Connection, rec: dict[str, Any], *, purpose: str, prompt: str,
    protocol: dict[str, Any], stage: str, batch_index: int, save: bool,
) -> int | None:
    if not save:
        return None
    modules = [{"module_id": int(protocol["id"]), "layer": "component_protocol",
                "module_key": protocol["module_key"], "version": int(protocol["version"]),
                "stage": stage, "batch_index": batch_index}]
    return insert_composition(conn, {
        "video_id": int(rec["video_id"]), "purpose": purpose,
        "final_hash": compute_final_hash(modules, prompt, STRUCTURING_PROTOCOL_VERSION),
        "modules_json": json.dumps(modules, ensure_ascii=False), "final_prompt": prompt,
        "composer_version": COMPOSER_VERSION, "protocol_version": STRUCTURING_PROTOCOL_VERSION,
        "classification_id": int(rec["id"]),
        "classification_snapshot_json": json.dumps({"analysis_type_id": rec["analysis_type_id"], "stage": stage, "batch_index": batch_index}, ensure_ascii=False),
    }, TYPED_COMPOSITION_REQUIRED)


_INSIGHT_CORE_HEADING_RE = re.compile(r"机制|核心|本质|深度分析|结论|总结")
_INSIGHT_CORE_CONTENT_RE = re.compile(r"机制|本质|核心|倒逼|导致|代价|根本|共同|影响|结论|判断")


def _select_insight_core_section(article_markdown: str, headings: list[dict[str, Any]]) -> dict[str, str] | None:
    """从少量一级/二级章节中挑一段洞见所需的中段证据，绝不交回全文。

    标题命中“机制/核心/本质/深度分析/结论/总结”才有资格；标题强度优先，正文中的
    总机制/总判断信号只用于同类标题之间的稳定排序。返回内容上限约 1100 字，找不到
    合格章节则返回 None，让洞见通道明确放弃而非强造。
    """
    candidates: list[tuple[int, int, dict[str, Any], str]] = []
    for index, heading in enumerate(headings):
        if int(heading.get("level") or 99) > 2:
            continue
        title = str(heading.get("title") or "")
        if not _INSIGHT_CORE_HEADING_RE.search(title):
            continue
        start = int(heading.get("content_start") or 0)
        end = int(heading.get("section_end") or start)
        text = article_markdown[start:end].strip()
        if not text:
            continue
        # 让“机制/本质/核心”优先于纯结尾“结论/总结”，但保留后者作没有更好中段时的兜底。
        title_score = sum(3 if word in title else 0 for word in ("机制", "核心", "本质", "深度分析"))
        title_score += sum(1 if word in title else 0 for word in ("结论", "总结"))
        content_score = len(_INSIGHT_CORE_CONTENT_RE.findall(text[:1400]))
        candidates.append((title_score * 10 + content_score, -index, heading, text[:1100]))
    if not candidates:
        return None
    _score, _order, heading, text = max(candidates, key=lambda item: (item[0], item[1]))
    return {"heading": str(heading["title"]), "text": text}


def compose_staged_structuring_passes(
    conn: sqlite3.Connection, classification_id: int, article_markdown: str, save: bool = True,
) -> dict[str, Any]:
    """组合 2A→2B→2C 的所有小批 Prompt；不把完整文章交给任何模型批次。"""
    rec, _atype = _load_current_knowledge_classification(conn, classification_id)
    type_id = str(rec["analysis_type_id"] or "")
    protocol = prompt_modules.get_published(conn, "component_protocol", "global")
    if not protocol:
        raise ValueError("缺少 published 的结构组件协议模块（component_protocol/global）")
    relation_candidates = analysis_protocol.extract_structuring_candidates(article_markdown)
    semantic_candidates = analysis_protocol.extract_semantic_candidates(article_markdown)
    # 6E：单候选超长（章节合并/少而长段落）先按自然边界二次切分，保证任何一批都不会
    # 出现单个巨型块；锚点（绝对 offsets + heading）保持，可锚回原文。
    relation_candidates, split_events = _split_oversized_relation_candidates(
        relation_candidates, article_markdown, MAX_2B_SINGLE_CANDIDATE_CHARS,
    )

    def render_relation(candidate: dict[str, Any]) -> dict[str, Any]:
        excerpt = str(candidate.get("excerpt") or "")
        start, end = int(candidate["start_offset"]), int(candidate["end_offset"])
        return {
            "candidate_id": candidate["candidate_id"], "heading": candidate.get("heading"),
            "kind": candidate.get("kind"), "signals": candidate.get("signals") or [],
            "member_candidate_ids": candidate.get("member_candidate_ids") or [candidate["candidate_id"]],
            "text": excerpt,
            "before": article_markdown[max(0, start - 180):start].strip(),
            "after": article_markdown[end:min(len(article_markdown), end + 180)].strip(),
        }

    def render_semantic(candidate: dict[str, Any]) -> dict[str, Any]:
        start, end = int(candidate["start_offset"]), int(candidate["end_offset"])
        return {
            "candidate_id": candidate["candidate_id"], "kinds": candidate.get("kinds") or [],
            "heading": candidate.get("heading"), "text": candidate.get("excerpt"),
            "analysis_text": candidate.get("analysis_excerpt") or candidate.get("excerpt"),
            "before": article_markdown[max(0, start - 90):start].strip(),
            "after": article_markdown[end:min(len(article_markdown), end + 90)].strip(),
        }

    relation_batches: list[dict[str, Any]] = []
    # 2B 批次上限：8/9600 是“渲染后实际 prompt 尺寸”——每个候选要带上 before/after
    # 短上下文与 JSON 外壳（约 600 字符），另有每批固定指令约 4000 字符；两者都计入
    # 上限，避免按 excerpt+300 估算导致实际 11k 的批次在 240s 超时线边缘打转。
    # 超长候选已在上面切分，单块 4800 字 + 固定开销仍落在单批预算内。
    # 三个参数均可由环境变量覆盖（见上方 STRUCTURING_2B_* 常量），默认值即现状。
    for index, batch in enumerate(_chunk_candidates(
        relation_candidates, max_items=MAX_2B_BATCH_ITEMS, max_chars=MAX_2B_BATCH_CHARS,
        size_fn=lambda c: len(str(c.get("excerpt") or "")) + 600,
        fixed_overhead=FIXED_2B_BATCH_OVERHEAD,
    ), start=1):
        prompt = _RELATION_BATCH_INSTRUCTION + "\n\n【本批关系候选】\n" + json.dumps([render_relation(item) for item in batch], ensure_ascii=False)
        relation_batches.append({
            "batch_index": index, "candidates": batch, "final_prompt": prompt,
            "composition_id": _save_structuring_composition(conn, rec, purpose="typed_analysis_structuring_2b", prompt=prompt, protocol=protocol, stage="2B", batch_index=index, save=save),
        })
    semantic_batches: list[dict[str, Any]] = []
    # 2C 候选很短且只读局部句子；提升到 15 条/约 7000 字符仍远低于全文，能让 #64
    # 的 31 条候选从 4 个局部批次收敛为 3 个或更少（另加一个独立洞见窗口）。
    # fixed_overhead 默认 2000（实测固定指令 1,802 字取整留余量，A 裁决 1b）——
    # 原先未传导致名义 max_chars 与实际 prompt 尺寸脱节，是 6E 台儿庄超时成因。
    # 三个参数均可由环境变量覆盖（见上方 STRUCTURING_2C_* 常量），默认值即现状+该修复。
    for index, batch in enumerate(_chunk_candidates(
        semantic_candidates, max_items=MAX_2C_BATCH_ITEMS, max_chars=MAX_2C_BATCH_CHARS,
        fixed_overhead=FIXED_2C_BATCH_OVERHEAD,
    ), start=1):
        prompt = _SEMANTIC_BATCH_INSTRUCTION + "\n\n【本批语义候选】\n" + json.dumps([render_semantic(item) for item in batch], ensure_ascii=False)
        semantic_batches.append({
            "batch_index": index, "candidates": batch, "final_prompt": prompt,
            "composition_id": _save_structuring_composition(conn, rec, purpose="typed_analysis_structuring_2c", prompt=prompt, protocol=protocol, stage="2C", batch_index=index, save=save),
        })
    # 洞见不能混入局部语义候选：它需要跨章节，但也不应因此重新读取全文。目录加首尾窗口
    # 是一条独立、极轻的全局通道，失败不会影响 2B/概念/证据结果。
    article_headings = analysis_protocol.build_article_heading_index(article_markdown)
    heading_outline = [str(item["title"]) for item in article_headings if int(item["level"]) <= 2]
    if heading_outline:
        window = {
            "headings": heading_outline,
            "opening": article_markdown[:900].strip(),
            "core_section": _select_insight_core_section(article_markdown, article_headings),
            "ending": article_markdown[-900:].strip(),
        }
        insight_prompt = _INSIGHT_WINDOW_INSTRUCTION + "\n\n【全局洞见窗口】\n" + json.dumps(window, ensure_ascii=False)
        semantic_batches.append({
            "batch_index": len(semantic_batches) + 1, "candidates": [], "final_prompt": insight_prompt,
            "kind": "insight",
            "composition_id": _save_structuring_composition(conn, rec, purpose="typed_analysis_structuring_2c", prompt=insight_prompt, protocol=protocol, stage="2C-insight", batch_index=len(semantic_batches) + 1, save=save),
        })
    stock_summary_batches: list[dict[str, Any]] = []
    if type_id == "portfolio_review":
        stock_prompt = _STOCK_HOLDINGS_SUMMARY_INSTRUCTION + "\n\n【全文】\n" + article_markdown
        stock_summary_batches.append({
            "batch_index": 1, "candidates": [], "final_prompt": stock_prompt,
            "composition_id": _save_structuring_composition(conn, rec, purpose="typed_analysis_structuring_2p_stock_summary", prompt=stock_prompt, protocol=protocol, stage="2P", batch_index=1, save=save),
        })

    return {
        "relation_candidates": relation_candidates,
        "semantic_candidates": semantic_candidates,
        "relation_batches": relation_batches,
        "semantic_batches": semantic_batches,
        "stock_summary_batches": stock_summary_batches,
        "split_events": split_events,
    }


def compose_structuring_pass(
    conn: sqlite3.Connection, classification_id: int, article_markdown: str, save: bool = True,
) -> dict[str, Any]:
    """兼容旧调用名，实际返回 v12 分段批次；不得再把全文送入单个结构化 Prompt。"""
    staged = compose_staged_structuring_passes(conn, classification_id, article_markdown, save=save)
    # 老的离线脚本仅把 final_prompt 当作可审计预览；选第一批而非拼接全文，避免兼容接口
    # 反过来破坏减重承诺。业务运行入口直接消费 relation_batches/semantic_batches。
    preview = (staged["relation_batches"] or staged["semantic_batches"] or [{"final_prompt": ""}])[0]
    return {
        **staged,
        "composition_id": preview.get("composition_id"),
        "final_prompt": preview["final_prompt"],
        "candidates": staged["relation_candidates"],
    }


def compose_coverage_completion_pass(article_markdown: str, components: list[dict[str, Any]]) -> str:
    """生成一次极窄的 coverage 补全提示词。

    它不给模型组件创作权限：模型只能为已给出的 component_id 回传首尾逐字摘录。
    offset 和指纹仍由服务端计算，最终是否采用由清洗器机械决定。
    """
    allowed = []
    for comp in components:
        if not isinstance(comp, dict):
            continue
        allowed.append({
            "component_id": comp.get("component_id"),
            "type": comp.get("type"),
            "title": comp.get("title"),
            "items": comp.get("items"),
            "anchor": comp.get("anchor"),
        })
    return "\n\n".join([
        "你是 coverage 补全器。你不识别新组件、不改写文章、不修改任何组件内容。",
        "下面的组件已经经过系统校验，只缺少‘替换原文的连续范围’。每个目标都附有可信 anchor；coverage 必须在该 anchor 所在标题范围内圈出完整连续逻辑块。对每个确实能在文章中圈出完整连续逻辑块的组件，"
        "只返回它的 component_id 和 coverage 摘录；找不到可靠范围就不要返回该组件。",
        "摘录必须从文章逐字复制：优先 start_excerpt + end_excerpt（各约 10~30 字，首尾各一段），"
        "短块可用 excerpt 整块逐字复制。请复制完整的原文句子或列表行（包括 Markdown 的 `- `、`**`、编号和标点），"
        "不要只截短前缀；返回前逐字核对开始和结束摘录都确实出现在该标题范围内。不得输出 offset、指纹、type、items、components 或任何解释。",
        "输出必须是单个 JSON 对象：\n{\"coverages\":[{\"component_id\":\"原样ID\",\"coverage\":{\"start_excerpt\":\"文章首句摘录\",\"end_excerpt\":\"文章末句摘录\"}}]}",
        "【只允许补范围的组件】\n" + json.dumps(allowed, ensure_ascii=False),
        "【成品文章】\n" + article_markdown,
    ])


def get_composition(conn: sqlite3.Connection, composition_id: int) -> dict[str, Any] | None:
    """按 id 取回组合快照（历史重现读取）；无则 None。"""
    return conn.execute(
        "SELECT * FROM prompt_compositions WHERE id = ?", (int(composition_id),)
    ).fetchone()
