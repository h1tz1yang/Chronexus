# -*- coding: utf-8 -*-
"""中西医结合 AI 层（自包含版）：证型规则预测 / 知识图谱 / 辅助写病历。

本地演示规则与词典，未经临床验证。

全部为规则/算法生成，标注"辅助参考·非诊疗建议"。中医为辅助模块，
不改变基于西医指标（ASCVD/ACC-AHA/ADA/ESC/KDIGO）的风险与用药判断。
"""
from __future__ import annotations

__version__ = "1.0"

DISCLAIMER = "辅助参考·非诊疗建议，最终结论需由专业医务人员审核确认。"

# =========================================================================
# 一、中西医结合领域字典（内联，取代原 kidney_tcm.domain.dictionaries）
# =========================================================================

# 辨证：证候要素 → 特征关键词（用于规则匹配）
ELEM_KW = {
    "阳虚": ["畏寒", "肢冷", "腰膝冷", "手足不温", "神疲", "乏力", "夜尿多", "喜温",
             "舌淡胖", "脉沉迟", "脉沉弱", "便溏", "下利清谷"],
    "阴虚": ["五心烦热", "潮热", "盗汗", "口干", "咽燥", "心烦不寐", "腰膝酸软",
             "头晕耳鸣", "舌红", "舌少苔", "脉细数"],
    "气虚": ["乏力", "气短", "懒言", "神疲", "纳差", "自汗", "易感冒", "舌淡",
             "边有齿痕", "脉细弱", "语低", "动则汗出"],
    "血瘀": ["腰痛如刺", "固定痛", "痛有定处", "肌肤甲错", "舌紫暗", "舌有瘀斑",
             "脉涩", "刺痛", "青筋", "面色晦暗"],
    "湿热": ["口苦", "口粘", "小便黄", "苔黄腻", "尿频", "尿急", "尿道灼热",
             "脉滑数", "肢体困重", "呕恶", "大便粘滞", "带下"],
    "水湿": ["水肿", "尿少", "苔白腻", "腹水", "肢体浮肿", "沉重", "舌苔水滑",
             "胸水", "腹胀", "便溏"],
}

# 证候要素 → 前端展示的类别标签（"要素"兜底）
ELEM_KIND = {
    "阳虚": "寒/虚", "阴虚": "热/虚", "气虚": "虚",
    "血瘀": "实/瘀", "湿热": "热/实", "水湿": "实/湿",
}

# 证型 → 主方 / 治法 / 所属证候要素（规则模型）
SYNDROMES = {
    "脾肾阳虚证": {"formula": "真武汤", "treatment": "温补脾肾，利水消肿", "elements": ["阳虚", "水湿"], "basis": "阳衰水泛"},
    "肾阳亏虚证": {"formula": "金匮肾气丸", "treatment": "温补肾阳，化气行水", "elements": ["阳虚"], "basis": "肾阳虚损"},
    "气阴两虚证": {"formula": "生脉散合六味地黄丸", "treatment": "益气养阴", "elements": ["气虚", "阴虚"], "basis": "气阴耗伤"},
    "湿热下注证": {"formula": "八正散", "treatment": "清热利湿通淋", "elements": ["湿热"], "basis": "湿热蕴结"},
    "血瘀水停证": {"formula": "桃红四物汤合五苓散", "treatment": "活血化瘀，利水消肿", "elements": ["血瘀", "水湿"], "basis": "瘀水互结"},
    "肝肾阴虚证": {"formula": "杞菊地黄丸", "treatment": "滋补肝肾", "elements": ["阴虚"], "basis": "肝肾阴亏"},
}

# 西医诊断（中西医结合的西医侧）
DIAGNOSIS_CODES = {
    "糖尿病肾病": "N08.3", "高血压肾病": "I12.0", "慢性肾病": "N18.9",
    "慢性肾衰竭": "N18.5", "高尿酸血症": "E79.0", "蛋白尿": "R80",
    "尿路感染": "N39.0", "贫血": "D64.9", "水肿查因": "R60.9",
}

# 症状 / 舌象 / 脉象 词典（知识图谱节点）
SYMPTOM_TERMS = ["乏力", "水肿", "夜尿多", "腰痛", "头晕", "纳差", "口干",
                 "五心烦热", "畏寒肢冷", "气短懒言", "小便黄", "尿频", "口苦",
                 "目眩", "耳鸣", "失眠", "腹胀", "皮肤瘙痒", "恶心", "便秘"]
TONGUE_TERMS = ["舌淡胖", "舌红", "舌紫暗", "舌淡", "苔白腻", "苔黄腻", "舌少苔",
                "边有齿痕", "舌有瘀斑", "舌苔水滑", "舌暗红", "舌绛", "裂纹舌",
                "舌淡白", "舌红绛", "苔厚腻", "剥苔"]
PULSE_TERMS = ["脉沉迟", "脉细数", "脉细弱", "脉滑数", "脉涩", "脉沉弱", "脉弦",
               "脉濡", "脉细", "脉结代"]

# 西医诊断 → 对应检查 / 治则（中西医结合知识图谱连线）
WESTERN_MAP = {
    "糖尿病肾病": {"dx": ["糖尿病肾病", "慢性肾病"], "lab": ["血肌酐", "估算肾小球滤过率", "尿蛋白", "空腹血糖"], "tx": ["SGLT2i", "降糖治疗", "ACEI/ARB"]},
    "高血压肾病": {"dx": ["高血压肾病", "慢性肾病"], "lab": ["血压", "血肌酐", "尿蛋白"], "tx": ["ACEI/ARB", "降压治疗"]},
    "慢性肾病":   {"dx": ["慢性肾病"], "lab": ["血肌酐", "估算肾小球滤过率", "尿蛋白"], "tx": ["饮食控制", "避免肾毒性药物", "ACEI/ARB"]},
    "血瘀水停证": {"dx": ["慢性肾病", "水肿查因"], "lab": ["血肌酐", "尿蛋白", "血红蛋白"], "tx": ["利尿剂", "避免肾毒性药物"]},
    "气阴两虚证": {"dx": ["糖尿病肾病"], "lab": ["空腹血糖", "估算肾小球滤过率"], "tx": ["降糖治疗", "SGLT2i"]},
    "湿热下注证": {"dx": ["尿路感染"], "lab": ["尿蛋白", "血尿酸"], "tx": ["抗感染", "饮食控制"]},
}

# 知识图谱构建用的要素规则（前端图谱分列）
ELEMENT_RULES = {
    "阳虚": ["畏寒", "舌淡胖", "脉沉迟"], "阴虚": ["舌红", "脉细数", "口干"],
    "气虚": ["乏力", "气短", "脉细弱"], "血瘀": ["舌紫暗", "脉涩", "固定痛"],
    "湿热": ["苔黄腻", "脉滑数", "口苦"], "水湿": ["苔白腻", "水肿", "尿少"],
}


# =========================================================================
# 二、规则式证型预测模型（取代原 kidney_tcm RuleSyndromeModel）
# =========================================================================

class _Prediction:
    """predict_from_features() 的返回容器：payload/evidence/model/version/disclaimer。"""
    def __init__(self, payload, evidence, model, version, disclaimer):
        self.payload = payload
        self.evidence = evidence
        self.model = model
        self.version = version
        self.disclaimer = disclaimer


class RuleSyndromeModel:
    """基于证候要素关键词的确定性规则模型（可解释）。"""

    MODEL_NAME = "RuleSyndromeModel"
    VERSION = __version__

    def predict_from_features(self, symptoms=None, tongue=None, pulse=None, text=""):
        symptoms = symptoms or []
        tongue = tongue or []
        pulse = pulse or []
        text = text or ""
        corpus = " ".join(list(symptoms) + list(tongue) + list(pulse)) + " " + text
        evidence = []

        # 1) 逐证候要素匹配（关键词子串匹配，确定性）
        elem_hits = {}
        for elem, kws in ELEM_KW.items():
            hit = 0
            matched = []
            for kw in kws:
                if kw in corpus:
                    hit += 1
                    matched.append(kw)
            if hit:
                elem_hits[elem] = {"count": hit, "matched": matched}
                for m in matched:
                    evidence.append(f"{elem}：见「{m}」")

        # 2) 证型得分 = 所属要素命中数之和（要素同类去重）
        syn_scores = {}
        for name, meta in SYNDROMES.items():
            s = 0
            for el in meta["elements"]:
                s += elem_hits.get(el, {}).get("count", 0)
            # 证型名/病案名直接命中给加权分
            if name[:2] in corpus or meta["basis"] in corpus:
                s += 3
            syn_scores[name] = s

        # 3) 归一化到 0-10 的要素得分（雷达图友好）
        max_hit = max((v["count"] for v in elem_hits.values()), default=0)
        elements = []
        for elem, v in elem_hits.items():
            score = 10.0 if max_hit else 0.0
            if max_hit:
                score = round(min(10.0, v["count"] / max_hit * 10.0), 1)
            elements.append({"element": elem, "score": score,
                             "kind": ELEM_KIND.get(elem, "证候要素"), "matched": v["matched"]})
        elements.sort(key=lambda e: e["score"], reverse=True)

        # 4) 候选证型（去零，按得分排序）
        syndromes = []
        for name, s in sorted(syn_scores.items(), key=lambda kv: kv[1], reverse=True):
            if s <= 0 and not (elements and name.split("证")[0] == elements[0]["element"]):
                continue
            meta = SYNDROMES[name]
            syndromes.append({"syndrome": name, "treatment": meta["treatment"],
                              "formula": meta["formula"], "score": round(s, 1),
                              "factors": [e for e in meta["elements"]]})
        syndromes = syndromes[:4]

        payload = {"elements": elements, "syndromes": syndromes,
                   "model": self.MODEL_NAME, "version": self.VERSION}
        return _Prediction(payload=payload, evidence=evidence, model=self.MODEL_NAME,
                           version=self.VERSION, disclaimer=DISCLAIMER)


def annotate_conflicts(elements):
    """对候选证候要素做冲突/兼夹提示（供前端与病案标注）。"""
    names = [e.get("element") for e in (elements or [])]
    conflicts = []
    pairs = [
        (("阳虚", "阴虚"), "阳虚与阴虚均显，寒热错杂，需结合舌脉与病程进一步鉴别。"),
        (("血瘀", "水湿"), "瘀水互结常见，宜活血与利水并举，参考桃红四物汤合五苓散。"),
        (("气虚", "湿热"), "本虚标实，宜扶正与祛湿并重，避免单纯清利耗气。"),
        (("阳虚", "水湿"), "阳虚水泛，宜温阳利水，参考真武汤，并警惕水饮凌心。"),
    ]
    for (a, b), msg in pairs:
        if a in names and b in names:
            conflicts.append({"element": f"{a}/{b}", "score": 1.0,
                              "kind": "兼夹/" + a + ",",  "message": msg})
    return conflicts


# =========================================================================
# 三、随访计划（取代原 kidney_tcm.algorithms.followup）
# =========================================================================

class _FollowupPlan:
    def __init__(self, risk_level, questionnaire_every_days, remind_frequency):
        self._d = {"risk_level": risk_level, "questionnaire_every_days": questionnaire_every_days,
                   "remind_frequency": remind_frequency}

    def to_dict(self):
        return dict(self._d)


def make_followup_plan(patient_id="", lab_rows=None, symptoms=None, overdue_tasks=0):
    """按症状风险生成随访节奏（规则口径）。symptoms: list[str]。"""
    symptoms = symptoms or []
    severe = [s for s in symptoms if any(k in s for k in ["水肿", "尿少", "血尿", "胸水", "腹水", "嗜睡"])]
    moderate = [s for s in symptoms if any(k in s for k in ["乏力", "头晕", "纳差", "苔黄腻", "夜尿"])]
    if len(severe) >= 2 or any(s in severe for s in ["胸水", "腹水", "血尿"]):
        risk = "高"
    elif severe or len(moderate) >= 2:
        risk = "中"
    else:
        risk = "低"

    plan = {
        "高": _FollowupPlan("高", 7, "每 2 周联系，必要时转诊"),
        "中": _FollowupPlan("中", 14, "每月随访"),
        "低": _FollowupPlan("低", 30, "每季度随访"),
    }[risk]
    return plan


# =========================================================================
# 四、知识图谱（取代原 kidney_tcm.knowledge.builder，直接内联构建）
# =========================================================================

WESTERN_DX = ["糖尿病肾病", "高血压肾病", "慢性肾病", "肾衰竭", "高尿酸血症", "蛋白尿",
              "贫血", "水肿查因", "慢性肾衰", "尿路感染"]
LAB_ITEMS = ["血肌酐", "估算肾小球滤过率", "尿蛋白", "血红蛋白", "血尿酸",
             "空腹血糖", "血脂", "血压"]
WESTERN_TX = ["ACEI/ARB", "SGLT2i", "降糖治疗", "调脂治疗", "降压治疗",
              "利尿剂", "饮食控制", "避免肾毒性药物"]


def _build_graph():
    """内联构建中西医结合知识图谱节点/边/邻接/属性，返回 (nodes, edges, adj, attrs, stats)。"""
    nodes, edges, node_attr = [], [], {}

    def add_node(typ, name):
        nid = f"{typ}-{name}"
        nodes.append({"id": nid, "label": str(name), "type": typ})
        node_attr.setdefault(nid, {"label": str(name), "type": typ})
        return nid

    # 西医实体
    for name in WESTERN_DX:
        add_node("西医诊断", name)
    for name in LAB_ITEMS:
        add_node("检查", name)
    for name in WESTERN_TX:
        add_node("治则", name)

    # 证型/方剂/治法/症状/舌象/脉象 实体（去重）
    formula_set, tx_set = set(), set()
    for meta in SYNDROMES.values():
        formula_set.add(meta["formula"])
        tx_set.add(meta["treatment"])
    for name in SYNDROMES:
        add_node("证型", name)
    for name in sorted(formula_set):
        add_node("方剂", name)
    for name in sorted(tx_set):
        add_node("治法", name)
    for name in SYMPTOM_TERMS:
        add_node("症状", name)
    for name in TONGUE_TERMS:
        add_node("舌象", name)
    for name in PULSE_TERMS:
        add_node("脉象", name)

    def edge(frm, to, rel):
        if frm and to:
            edges.append({"from": frm, "to": to, "rel": rel})

    # 证型 → 主方 / 治法 / 要素
    for name, meta in SYNDROMES.items():
        fid = "证型-" + name
        edge(fid, "方剂-" + meta["formula"], "主方")
        edge(fid, "治法-" + meta["treatment"], "治以")
        node_attr.setdefault(fid, {"label": name, "type": "证型",
                                   "formula": meta["formula"], "treatment": meta["treatment"],
                                   "elements": list(meta["elements"])})
        # 证型 → 西医诊断 / 检查 / 治则（中西医结合）
        info = WESTERN_MAP.get(name, {})
        wdx = info.get("dx") or [WESTERN_DX[int(hash(name) % len(WESTERN_DX))]]
        for x in wdx[:2]:
            edge(fid, "西医诊断-" + x, "对应西医诊断")
        lab = info.get("lab") or [LAB_ITEMS[int(hash(name) % len(LAB_ITEMS))]]
        for x in lab[:3]:
            edge(fid, "检查-" + x, "对应检查")
        tx = info.get("tx") or [WESTERN_TX[int(hash(name) % len(WESTERN_TX))]]
        for x in tx[:2]:
            edge(fid, "治则-" + x, "西医治则")
        # 证型 → 症状 / 舌象 / 脉象（按要素规则）
        sym_set = set(SYMPTOM_TERMS)
        for el in meta["elements"]:
            for kw in ELEMENT_RULES.get(el, []):
                if kw in sym_set and ("症状-" + kw) in node_attr:
                    edge(fid, "症状-" + kw, "见症")
                if ("舌象-" + kw) in node_attr:
                    edge(fid, "舌象-" + kw, "见于舌象")
                if ("脉象-" + kw) in node_attr:
                    edge(fid, "脉象-" + kw, "见于脉象")

    # 邻接表
    adj = {n["id"]: [] for n in nodes}
    seen = set()
    for e in edges:
        key = (e["from"], e["to"], e["rel"])
        if key in seen:
            continue
        seen.add(key)
        if e["from"] in adj:
            adj[e["from"]].append({"to": e["to"], "rel": e["rel"]})
        if e["to"] in adj:
            adj[e["to"]].append({"to": e["from"], "rel": "反向·" + e["rel"]})

    # 统计
    nodes_by_type, edges_by_rel = {}, {}
    for n in nodes:
        nodes_by_type[n["type"]] = nodes_by_type.get(n["type"], 0) + 1
    for e in edges:
        edges_by_rel[e["rel"]] = edges_by_rel.get(e["rel"], 0) + 1
    stats = {"nodes": len(nodes), "edges": len(edges),
             "nodes_by_type": nodes_by_type, "edges_by_rel": edges_by_rel}
    return nodes, edges, adj, node_attr, stats


# =========================================================================
# 五、对外统一接口（与 server.py 的调用契约完全一致）
# =========================================================================

def knowledge_cats():
    return [
        {"cat": "疾病", "items": list(DIAGNOSIS_CODES.keys())},
        {"cat": "证型", "items": list(SYNDROMES.keys())},
        {"cat": "中医草药", "items": ["黄芪", "茯苓", "山药", "泽泻", "白术", "车前子", "丹参", "当归"]},
        {"cat": "方剂", "items": list(sorted({m["formula"] for m in SYNDROMES.values()}))[:12]},
        {"cat": "穴位", "items": ["足三里", "三阴交", "关元", "肾俞", "太溪", "中极"]},
        {"cat": "名医医案", "items": ["脾肾阳虚水肿案", "湿热下注淋证案", "气阴两虚消渴案", "瘀水互结腰痛案"]},
    ]


def knowledge_graph():
    nodes, edges, adj, attrs, stats = _build_graph()
    return {"nodes": nodes, "edges": edges, "stats": stats, "adj": adj, "attrs": attrs}


def syndrome_predict(symptoms, tongue, pulse, text=""):
    """证型预测（规则、可解释）。symptoms/tongue/pulse 为 list，text 为 str。"""
    out = SYND.predict_from_features(symptoms=list(symptoms), tongue=list(tongue),
                                     pulse=list(pulse), text=text)
    payload = out.payload
    payload["conflicts"] = annotate_conflicts(payload.get("elements", []))
    return {"model": out.model, "version": out.version, "payload": payload,
            "evidence": out.evidence, "disclaimer": out.disclaimer}


def write_case(keywords, patient_id="演示患者", age=52, gender="男"):
    """按关键词生成规范病案（中西医结合）。返回 {"markdown", "fields"}。"""
    kw = (keywords or "").replace("，", ",").replace("、", ",")
    terms = [x.strip() for x in kw.split(",") if x.strip()]
    symptoms, tongue, pulse = [], [], []
    for t in terms:
        if t.startswith("舌"):
            tongue.append(t)
        elif t.startswith("脉"):
            pulse.append(t)
        else:
            symptoms.append(t)
    out = SYND.predict_from_features(symptoms=symptoms, tongue=tongue, pulse=pulse)
    top = out.payload.get("elements", [])
    cands = out.payload.get("syndromes", [])
    sy = cands[0] if cands else {"syndrome": "待辨证", "treatment": "—", "formula": "—"}
    conflicts = annotate_conflicts(top)
    plan = make_followup_plan(patient_id, lab_rows=[], symptoms=symptoms, overdue_tasks=0).to_dict()

    elems_txt = "、".join(f"{c['element']}({c['score']})" for c in top[:5]) if top else "（未匹配，请补充主诉）"
    sy_txt = f"{sy['syndrome']}（治法 {sy.get('treatment', '—')}，方剂 {sy.get('formula', '—')}）"
    md = [f"# 规范病案 · {patient_id}", "",
          f"**主诉**：{'、'.join(symptoms[:6]) or '（请补充主诉症状）'}。", "",
          f"**现病史**：患者{gender}，{age}岁，因上述症状就诊。辨证分析如下。", "",
          "**四诊**：症状 " + ("、".join(symptoms[:8]) if symptoms else "—") +
          ("；舌象 " + "、".join(tongue) if tongue else "") +
          ("；脉象 " + "、".join(pulse) if pulse else "") + "。", "",
          "**辨证**：候选证候要素 " + elems_txt + "；倾向 **" + sy_txt + "**。"]
    for c in conflicts:
        md += ["", "⚠ " + c["message"]]
    md += ["", f"**随访建议**：风险 {plan['risk_level']}，问卷每 {plan['questionnaire_every_days']} 天，提醒 {plan['remind_frequency']}；异常走医生复核。",
           "", "> " + DISCLAIMER]
    return {"markdown": "\n".join(md),
            "fields": {"patient_id": patient_id, "symptoms": symptoms, "tongue": tongue,
                       "pulse": pulse, "syndrome": cands[:3], "conflicts": conflicts,
                       "followup": plan, "disclaimer": DISCLAIMER}}


def data_quality_insight():
    """数据治理/AI 清洗洞察（演示口径）。"""
    return {
        "columns": [{"name": "患者编号", "missing": 0, "dup": 0, "type": "文本"},
                    {"name": "收缩压", "missing": 2, "dup": 0, "type": "数值"},
                    {"name": "HbA1c", "missing": 5, "dup": 0, "type": "数值"},
                    {"name": "吸烟", "missing": 1, "dup": 0, "type": "枚举"}],
        "summary": "总体完整度高；对缺失数值做插补、对异常血压做标记，供科研队列清洗。",
        "anomalies": [{"field": "收缩压", "rule": ">200 mmHg 疑似录入异常", "n": 3},
                      {"field": "HbA1c", "rule": "<3% 或 >18% 疑似异常", "n": 1}],
    }


# 模块级实例，供 syndrome_predict / write_case 使用
SYND = RuleSyndromeModel()
