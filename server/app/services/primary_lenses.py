"""补齐一级学科写作提示。仅由显式导入和隔离试读调用，不在服务启动时改库。"""
import json

from . import prompt_modules, taxonomy

# 顺序为观察对象、解释关系、证据、适用边界。只供写作使用，不发给分类模型。
SUPPLEMENTS = {
    "哲学": (
        "抓住讲者追问的根本问题，说明关键词在这段论述中的含义。",
        "把前提、推论与价值选择连起来，比较不同回答从哪一步分开。",
        "说明思想实验、类比或反例具体检验哪一个前提。",
        "分清原学说、讲者的诠释和当代应用，保留尚未回应的质疑。",
    ),
    "心理学": (
        "区分可观察的行为、当事人的感受和讲者假定的心理机制。",
        "追踪情境、认知、情绪与行为之间的联系，关注个体差异。",
        "分清自述、观察和实验，交代比较对象与实际测量的指标。",
        "个案只说明个案，相关性保留其他解释，不替当事人下诊断。",
    ),
    "医学": (
        "明确讨论的人群、问题、干预或暴露因素，以及关心的结局。",
        "沿讲者给出的机制解释变化，区分生理指标与实际健康结果。",
        "保留比较组、剂量、观察期和风险基数，区分个人体验与研究结论。",
        "注明结论适用人群和不确定性，避免把科普推演成个人诊疗建议。",
    ),
    "法学": (
        "明确争议事实、主体关系与待判断的权利义务。",
        "沿规则的适用条件逐一对照事实，保留例外和程序差异。",
        "区分条文、裁判、当事人主张与讲者评价，标明材料能支持的环节。",
        "保留法域、时间与案件阶段，不把个案推及所有情形。",
    ),
    "语言": (
        "指出具体语料、表达场景和交谈双方的意图。",
        "用讲者的例句还原语音、词义、句法或语境变化如何改变理解。",
        "对照最有区分力的用例，标出差异发生在哪里。",
        "区分规范、实际用法和个人语感，保留地区、时代与语体限制。",
    ),
    "教育与学习": (
        "先辨认学习者已有基础、学习目标与真正卡住的环节。",
        "把教学方法对应到具体困难，说明练习、反馈和迁移怎样发生。",
        "分开短期表现、长期保持和独立应用，说明讲者如何判断学会了。",
        "保留适用的年龄、环境与资源条件，不把个人经验推成普遍规律。",
    ),
    "农学": (
        "明确生产对象、生长阶段、当地环境和经营目标。",
        "用季节和生产环节串起投入、管理措施与产量品质变化。",
        "分清田间观察、对照试验和规模化结果，保留成本及统计口径。",
        "注明品种、地域、气候和年份的限制，避免跨条件套用。",
    ),
    "地理学": (
        "先定位区域、空间尺度及要解释的分布差异。",
        "追踪地形、资源、交通和人口流动怎样共同形成空间格局。",
        "比较不同区域或时期的地图与数据，交代范围和统计单位。",
        "区分空间共现与因果，注意尺度改变后结论是否仍成立。",
    ),
}


def install_missing(conn):
    """限当前生效的一级节点。保留已有版本，包括草稿和曾主动下架的提示。"""
    version = taxonomy._latest_published_version_id(conn)
    rows = conn.execute(
        """SELECT name, node_key FROM taxonomy_nodes
           WHERE version_id=? AND depth=1 AND content_status='active'""", (version,)
    )
    added = []
    for row in rows:
        key, name = row["node_key"], row["name"]
        if name not in SUPPLEMENTS or prompt_modules._seed_status_for_module(conn, "domain_lens", key) != "published":
            continue
        lens = {cat: [{"key": "primary_" + cat, "text": text}] for cat, text in zip(
            ("objects", "attributes", "evidence", "boundaries"), SUPPLEMENTS[name], strict=True)}
        if prompt_modules._insert_prompt_module(
            conn, "domain_lens", key, 1, json.dumps(lens, ensure_ascii=False),
            "published", "seed", "一级学科写作提示补充 v1",
        ):
            added.append(name)
    return added
