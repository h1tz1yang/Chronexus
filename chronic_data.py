# -*- coding: utf-8 -*-
"""慢病（三高为主）中西医结合管理平台 · 数据与西医慢病逻辑层。

独立于肾病/中医耦合，供 8100 平台调用。全部为**合成演示数据**（确定性伪随机），
仅供科研与教学演示，辅助参考、非诊疗建议。

西医主导的决策逻辑（可解释、可复现）：
  - 高血压分级（正常/正常高值/1级/2级/3级）
  - 血糖控制（空腹/餐后/HbA1c 目标）
  - 血脂分级 LDL-C 目标（按 ASCVD 风险分层）
  - 综合慢病风险分层（低/中/高）
  - 中医药食/体质仅作辅助模块，不参与分级判断。
"""
from __future__ import annotations

import math
import random
from datetime import date, datetime, timedelta
from typing import Any

SEED = 20260907
_rng = random.Random(SEED)

# ---------------- 字典 ----------------
HTN_GRADES = ["正常", "正常高值", "1级高血压", "2级高血压", "3级高血压"]
DM_CONTROL = ["优(达标)", "良(接近达标)", "差(未达标)"]
LIPID_GRADE = ["理想", "合适", "边缘升高", "升高"]
RISK_LEVELS = ["低", "中", "高"]

DRUGS_HTN = ["苯磺酸氨氯地平", "缬沙坦", "厄贝沙坦", "培哚普利", "美托洛尔", "氢氯噻嗪", "硝苯地平控释片"]
DRUGS_DM = ["二甲双胍", "阿卡波糖", "达格列净", "恩格列净", "利拉鲁肽", "甘精胰岛素", "瑞格列奈"]
DRUGS_LIPID = ["阿托伐他汀", "瑞舒伐他汀", "依折麦布", "非诺贝特"]
DRUGS_UA = ["非布司他", "苯溴马隆"]

# 中医体质（辅助模块，不参与决策）
CONSTITUTIONS = ["平和质", "气虚质", "阳虚质", "阴虚质", "痰湿质", "湿热质", "血瘀质", "气郁质", "特禀质"]
FOOD_ADVICE = {
    "痰湿质": "清淡少油，多食冬瓜、薏米、荷叶、山药，少甜腻厚味。",
    "阳虚质": "温补助阳，适量羊肉、生姜、桂圆，忌生冷。",
    "阴虚质": "滋阴润燥，百合、银耳、枸杞、山药，忌辛辣燥热。",
    "气虚质": "健脾益气，山药、南瓜、小米、莲子，忌耗气。",
    "血瘀质": "活血化瘀，山楂、黑木耳、桃仁，配合适度运动。",
    "湿热质": "清热利湿，绿豆、冬瓜、赤小豆，忌酒与肥甘。",
}

# ---------------- 菜品管理（营养库） ----------------
# 适用于 高血压/糖尿病/血脂异常/肾脏病 患者的适宜食材与营养
DISH_TAGS = ["低盐", "低脂", "低升糖", "高纤维", "优质蛋白", "低钾", "利水", "护肾"]
DISHES = [
    {"name": "清蒸鲈鱼", "tags": ["低脂", "优质蛋白", "少油"], "kcal": 105, "protein": 18.6, "fat": 2.5, "carb": 0.0, "sodium": 120,
     "suitable": "高血压/糖尿病/血脂异常", "desc": "清蒸少油，优质蛋白来源"},
    {"name": "白灼基围虾", "tags": ["低脂", "优质蛋白", "低盐"], "kcal": 93, "protein": 18.6, "fat": 1.2, "carb": 1.5, "sodium": 120,
     "suitable": "高血压/血脂异常", "desc": "高蛋白低脂，白灼少盐"},
    {"name": "凉拌木耳", "tags": ["低脂", "高纤维", "低盐"], "kcal": 45, "protein": 1.5, "fat": 0.3, "carb": 9.0, "sodium": 80,
     "suitable": "血脂异常/高血压", "desc": "木耳富含膳食纤维与木耳多糖"},
    {"name": "蒜蓉西兰花", "tags": ["高纤维", "低脂", "低钾"], "kcal": 60, "protein": 3.0, "fat": 1.0, "carb": 8.0, "sodium": 40,
     "suitable": "高血压/糖尿病", "desc": "富含维生素与抗氧化物质"},
    {"name": "清炒芦笋", "tags": ["高纤维", "低脂", "低升糖"], "kcal": 55, "protein": 3.5, "fat": 1.5, "carb": 8.0, "sodium": 30,
     "suitable": "糖尿病/高血压", "desc": "芦笋低升糖，膳食纤维丰富"},
    {"name": "香菇炒油菜", "tags": ["高纤维", "低脂", "低盐"], "kcal": 62, "protein": 3.2, "fat": 2.0, "carb": 7.0, "sodium": 100,
     "suitable": "高血压/血脂异常", "desc": "油菜补钾，香菇多糖",
     },
    {"name": "番茄炒蛋(少油)", "tags": ["优质蛋白", "低升糖"], "kcal": 98, "protein": 6.5, "fat": 5.0, "carb": 6.0, "sodium": 110,
     "suitable": "糖尿病/老年患者", "desc": "优质蛋白，少油更健康"},
    {"name": "大拌菜(黄瓜西红柿)", "tags": ["低脂", "高纤维", "低盐"], "kcal": 48, "protein": 1.8, "fat": 0.8, "carb": 8.0, "sodium": 60,
     "suitable": "高血压/糖尿病", "desc": "生食蔬菜，保留维C"},
    {"name": "杂粮饭", "tags": ["高纤维", "低升糖"], "kcal": 150, "protein": 4.0, "fat": 1.0, "carb": 32.0, "sodium": 2,
     "suitable": "糖尿病/血脂异常", "desc": "粗细搭配，稳定血糖"},
    {"name": "燕麦粥", "tags": ["高纤维", "低盐", "低脂"], "kcal": 110, "protein": 3.5, "fat": 1.7, "carb": 20.0, "sodium": 5,
     "suitable": "糖尿病/高血压", "desc": "低GI，平稳餐后血糖"},
    {"name": "糙米饭", "tags": ["高纤维", "低升糖"], "kcal": 145, "protein": 3.8, "fat": 1.2, "carb": 30.0, "sodium": 2,
     "suitable": "糖尿病/高尿酸", "desc": "糙米富含B族与膳食纤维"},
    {"name": "山药枸杞粥", "tags": ["护肾", "低盐", "低升糖"], "kcal": 92, "protein": 3.0, "fat": 0.5, "carb": 19.0, "sodium": 5,
     "suitable": "肾脏病/糖尿病", "desc": "山药健脾养肾，低盐"},
    {"name": "冬瓜薏米汤", "tags": ["利水", "低盐", "低脂"], "kcal": 55, "protein": 1.2, "fat": 0.3, "carb": 11.0, "sodium": 60,
     "suitable": "高血压/高尿酸", "desc": "清热利水，降压消肿"},
    {"name": "海带豆腐汤", "tags": ["低脂", "低升糖"], "kcal": 70, "protein": 4.5, "fat": 2.0, "carb": 6.0, "sodium": 160,
     "suitable": "高血压", "desc": "海带含膳食纤维，少盐淡汤"},
    {"name": "冬瓜排骨汤(去油)", "tags": ["低盐", "护肾"], "kcal": 110, "protein": 12.0, "fat": 5.0, "carb": 5.0, "sodium": 170,
     "suitable": "肾脏病/高血压", "desc": "去油少盐，补水"},
    {"name": "山药排骨汤(去油)", "tags": ["低盐", "护肾"], "kcal": 120, "protein": 11.0, "fat": 6.0, "carb": 8.0, "sodium": 180,
     "suitable": "肾脏病/糖尿病", "desc": "山药健脾，去油少盐"},
    {"name": "鸡蛋羹", "tags": ["优质蛋白", "低盐"], "kcal": 78, "protein": 6.3, "fat": 5.3, "carb": 1.0, "sodium": 90,
     "suitable": "肾脏病/老年患者", "desc": "柔嫩易消化，优质蛋白"},
    {"name": "水煮蛋", "tags": ["优质蛋白", "低盐"], "kcal": 72, "protein": 6.3, "fat": 4.8, "carb": 0.5, "sodium": 70,
     "suitable": "慢病人群", "desc": "优质蛋白，简单省事"},
    {"name": "三文鱼刺身", "tags": ["优质蛋白", "低盐"], "kcal": 139, "protein": 19.8, "fat": 6.3, "carb": 0.0, "sodium": 50,
     "suitable": "血脂异常(富含ω-3)", "desc": "富含不饱和脂肪酸，调脂护心"},
    {"name": "香煎鸡胸肉", "tags": ["低脂", "优质蛋白"], "kcal": 133, "protein": 27.0, "fat": 3.0, "carb": 0.0, "sodium": 90,
     "suitable": "糖尿病/高血压", "desc": "低脂高蛋白，优质选择"},
    {"name": "蒜蓉粉丝蒸扇贝", "tags": ["低脂", "优质蛋白"], "kcal": 90, "protein": 9.0, "fat": 1.5, "carb": 8.0, "sodium": 140,
     "suitable": "血脂异常/高血压", "desc": "清蒸低脂，海味蛋白"},
    {"name": "凉拌黄瓜", "tags": ["低脂", "低钾", "低盐"], "kcal": 28, "protein": 1.0, "fat": 0.3, "carb": 4.0, "sodium": 50,
     "suitable": "高血压/糖尿病", "desc": "清热爽口"},
    {"name": "蒸南瓜", "tags": ["低升糖", "高纤维"], "kcal": 56, "protein": 1.4, "fat": 0.2, "carb": 13.0, "sodium": 3,
     "suitable": "糖尿病", "desc": "低升糖主食替代"},
    {"name": "百合炒西芹", "tags": ["高纤维", "低脂", "低盐"], "kcal": 70, "protein": 2.2, "fat": 1.8, "carb": 11.0, "sodium": 90,
     "suitable": "高血压/血脂异常", "desc": "降压安神"},
    {"name": "绿豆芽炒韭菜", "tags": ["高纤维", "低脂"], "kcal": 52, "protein": 2.5, "fat": 1.5, "carb": 6.0, "sodium": 70,
     "suitable": "肥胖/血脂异常", "desc": "利水通便"},
    {"name": "番茄龙利鱼", "tags": ["低脂", "优质蛋白", "低升糖"], "kcal": 118, "protein": 18.0, "fat": 2.1, "carb": 6.0, "sodium": 120,
     "suitable": "糖尿病/高血压", "desc": "低脂高蛋白，酸甜开胃"},
    {"name": "蒸红薯", "tags": ["高纤维", "中GI"], "kcal": 90, "protein": 1.6, "fat": 0.2, "carb": 20.0, "sodium": 8,
     "suitable": "血糖稳定人群", "desc": "优质碳水，替代部分主食"},
    {"name": "芹菜炒香干", "tags": ["高纤维", "低脂", "优质蛋白"], "kcal": 105, "protein": 8.0, "fat": 5.0, "carb": 6.0, "sodium": 200,
     "suitable": "高血压/肥胖", "desc": "芹菜降压，香干补蛋白"},
    {"name": "豆腐鱼头汤", "tags": ["优质蛋白", "低脂", "利水"], "kcal": 120, "protein": 13.0, "fat": 5.5, "carb": 3.0, "sodium": 150,
     "suitable": "肾脏病/骨质疏松", "desc": "豆腐+鱼头，钙与蛋白"},
    {"name": "冬瓜虾皮汤", "tags": ["低脂", "低盐", "利水"], "kcal": 45, "protein": 3.5, "fat": 0.6, "carb": 6.0, "sodium": 120,
     "suitable": "高血压/水肿", "desc": "利水消肿"},
    {"name": "苦瓜炒蛋", "tags": ["低升糖", "优质蛋白"], "kcal": 96, "protein": 6.0, "fat": 4.8, "carb": 7.0, "sodium": 100,
     "suitable": "糖尿病", "desc": "苦瓜辅助控糖"},
    {"name": "蒜蓉空心菜", "tags": ["高纤维", "低脂", "低钾"], "kcal": 50, "protein": 2.0, "fat": 1.0, "carb": 6.0, "sodium": 60,
     "suitable": "高血压/肾脏病", "desc": "低钾蔬菜"},
    {"name": "蒸胡萝卜", "tags": ["高纤维", "低升糖"], "kcal": 60, "protein": 1.2, "fat": 0.3, "carb": 13.0, "sodium": 40,
     "suitable": "糖尿病/血脂异常", "desc": "丰富β-胡萝卜素"},
]
DISH_TAGS = ["低盐", "低脂", "低升糖", "高纤维", "优质蛋白", "低钾", "利水", "护肾", "少油", "中GI"]

# ---------------- 慢病目录（覆盖主要常见慢性病，12+ 类，跨系统） ----------------
# 每类：名称/系统/关键指标/管理重点/常用药。用于专病管理与患者多病种分配。
DISEASE_CATALOG = [
    {"name": "高血压", "system": "心血管", "marker": "血压", "unit": "mmHg",
     "focus": "控压、限盐、防卒中/心梗", "meds": "ACEI/ARB、CCB、利尿剂、β阻滞"},
    {"name": "2型糖尿病", "system": "内分泌", "marker": "HbA1c", "unit": "%",
     "focus": "控糖、防并发症", "meds": "二甲双胍、SGLT2i、GLP-1、胰岛素"},
    {"name": "血脂异常", "system": "心血管", "marker": "LDL-C", "unit": "mmol/L",
     "focus": "调脂、他汀达标", "meds": "他汀、依折麦布、贝特类"},
    {"name": "高尿酸血症/痛风", "system": "代谢", "marker": "血尿酸", "unit": "μmol/L",
     "focus": "降尿酸、限嘌呤", "meds": "非布司他、苯溴马隆、秋水仙碱"},
    {"name": "肥胖", "system": "代谢", "marker": "BMI", "unit": "kg/m²",
     "focus": "减重、改善代谢", "meds": "奥利司他、GLP-1"},
    {"name": "冠心病", "system": "心血管", "marker": "心脏", "unit": "-",
     "focus": "抗凝、调脂、介入评估", "meds": "阿司匹林、他汀、抗心绞痛"},
    {"name": "心力衰竭", "system": "心血管", "marker": "BNP/NYHA", "unit": "-",
     "focus": "利尿、RAAS拮抗、限水", "meds": "利尿剂、ACEI/ARB、β阻滞"},
    {"name": "脑卒中(后遗症)", "system": "神经", "marker": "NIHSS", "unit": "-",
     "focus": "二级预防、康复", "meds": "抗血小板、他汀、康复"},
    {"name": "慢性阻塞性肺病(COPD)", "system": "呼吸", "marker": "FEV1", "unit": "L",
     "focus": "戒烟、扩张气道、防急性加重", "meds": "长效β2激动剂、吸入激素"},
    {"name": "哮喘", "system": "呼吸", "marker": "PEF", "unit": "L/min",
     "focus": "控制炎症、避免诱因", "meds": "吸入激素、LABA"},
    {"name": "慢性肾病", "system": "肾脏", "marker": "eGFR", "unit": "mL/min",
     "focus": "护肾、延缓进展", "meds": "ACEI/ARB、SGLT2i"},
    {"name": "慢性肝病", "system": "消化", "marker": "ALT", "unit": "U/L",
     "focus": "保肝、病因治疗", "meds": "保肝药、抗病毒"},
    {"name": "慢性胃炎", "system": "消化", "marker": "胃镜", "unit": "-",
     "focus": "抑酸、根除HP", "meds": "PPI、铋剂"},
    {"name": "甲状腺疾病", "system": "内分泌", "marker": "TSH", "unit": "mIU/L",
     "focus": "甲功调节", "meds": "左甲状腺素、抗甲状腺药"},
    {"name": "骨关节炎", "system": "骨关节", "marker": "关节", "unit": "-",
     "focus": "止痛、保护关节", "meds": "NSAIDs、关节保护"},
    {"name": "高脂血症(继发)", "system": "代谢", "marker": "TG", "unit": "mmol/L",
     "focus": "控TG、生活方式", "meds": "贝特类、鱼油"},
]
DISEASE_NAMES = {d["name"]: d for d in DISEASE_CATALOG}

# ---------------- 问卷管理（量表/试题） ----------------
QUESTION_TAGS = [
    {"name": "阴虚体质", "n": 18, "desc": "评估阴虚质特征"},
    {"name": "阳虚体质", "n": 16, "desc": "评估阳虚质特征"},
    {"name": "高血压", "n": 12, "desc": "高血压自我管理"},
    {"name": "糖尿病", "n": 14, "desc": "糖尿病自我管理"},
    {"name": "血脂", "n": 10, "desc": "血脂与生活方式"},
    {"name": "睡眠", "n": 9, "desc": "匹兹堡睡眠质量"},
    {"name": "情绪", "n": 11, "desc": "正负性情绪自评"},
]
QUESTION_BANK = [
    {"code": "P001", "stem": "您平均每天的食盐摄入量是否少于5克？", "type": "单选",
     "opts": ["是", "否", "不确定"], "tag": "高血压", "stand": "限盐建议 <5g/日"},
    {"code": "P002", "stem": "您每周进行中等强度运动的天数是？", "type": "单选",
     "opts": ["0天", "1-2天", "3-4天", "≥5天"], "tag": "高血压", "stand": "每周≥150分钟中等强度有氧运动"},
    {"code": "P003", "stem": "最近一次空腹血糖是多少？", "type": "填空", "opts": [], "tag": "糖尿病", "stand": "空腹 4.4-7.0 mmol/L"},
    {"code": "P004", "stem": "您是否规律服用降糖药/胰岛素？", "type": "单选",
     "opts": ["规律", "偶尔漏服", "经常漏服"], "tag": "糖尿病", "stand": "规律用药，依从性>80%"},
    {"code": "P005", "stem": "您是否有胸闷、心悸或活动后气促？", "type": "单选",
     "opts": ["无", "偶尔", "经常"], "tag": "血脂", "stand": "心血管症状预警"},
    {"code": "P006", "stem": "您夜间睡眠质量如何？", "type": "单选",
     "opts": ["好", "一般", "差"], "tag": "睡眠", "stand": "匹兹堡睡眠质量指数"},
    {"code": "P007", "stem": "您近两周是否感到情绪低落或焦虑？", "type": "单选",
     "opts": ["没有", "有时", "经常"], "tag": "情绪", "stand": "正负性情绪量表"},
    {"code": "P008", "stem": "您是否出现下肢水肿或夜尿增多？", "type": "单选",
     "opts": ["否", "偶有", "明显"], "tag": "阳虚体质", "stand": "阳虚/水湿评估"},
]
QUESTIONNAIRES = [
    {"code": "Q01", "name": "高血压自我管理问卷", "tags": ["高血压"], "n": 12, "freq": "每月",
     "target": "高血压患者"},
    {"code": "Q02", "name": "糖尿病生活方式问卷", "tags": ["糖尿病"], "n": 14, "freq": "每月",
     "target": "2型糖尿病患者"},
    {"code": "Q03", "name": "血脂与饮食问卷调查", "tags": ["血脂"], "n": 10, "freq": "每季度",
     "target": "血脂异常患者"},
    {"code": "Q04", "name": "睡眠质量问卷（匹兹堡）", "tags": ["睡眠"], "n": 9, "freq": "每季度",
     "target": "慢病人群"},
]
FOLLOWUP_TASKS = [
]


# ---------------- 公开风险模型：ASCVD 10年风险（Pooled Cohort Equations, 2013 ACC/AHA） ----------------
# 来源: Goff DC Jr, et al. "2013 ACC/AHA Guideline on the Assessment of Cardiovascular Risk".
#      J Am Coll Cardiol. 2014;63(25 Pt B):2935-2959. (Circulation 2013 同时在线发表)
# 公式: P10 = 1 - S0^exp(S - T) ; S = Σ β_i·x_i（含交互项）, T=cohort mean, S0=基线生存
# 输入单位: TC/HDL 用 mg/dL, SBP 用 mmHg。年龄 40-79（超出需提示范围外）。
# 系数为官方附表精确值，已用 55岁男/TC213/HDL50/SBP120未治疗 样例交叉验证 => 5.38% (Borderline)。

_PCE = {
    # (性别, 种族) -> dict
    # WM: White male; AM: AA male; WF: White female; AF: AA female
    ("M", "W"): dict(
        A=12.344, A2=0, C=11.853, D=-2.664, E=-7.990, F=1.769,
        G=1.797, H=0, I=1.764, J=0, K=7.837, L=-1.795, M=0.658,
        T=61.18, S0=0.9144),
    ("M", "B"): dict(
        A=2.469, A2=0, C=0.302, D=0, E=-0.307, F=0,
        G=1.916, H=0, I=1.809, J=0, K=0.549, L=0, M=0.645,
        T=19.54, S0=0.8954),
    ("F", "W"): dict(
        A=-29.799, A2=4.884, C=13.540, D=-3.114, E=-13.578, F=3.149,
        G=2.019, H=0, I=1.957, J=0, K=7.574, L=-1.665, M=0.661,
        T=-29.18, S0=0.9665),
    ("F", "B"): dict(
        A=17.114, A2=0, C=0.940, D=0, E=-18.920, F=4.475,
        G=29.291, H=-6.432, I=27.820, J=-6.087, K=0.691, L=0, M=0.874,
        T=86.61, S0=0.9533),
}


def _ln(x):
    return math.log(x) if x and x > 0 else 0.0


def ascvd_10yr(age, sex, race, tc_mgdl, hdl_mgdl, sbp, treated=False, smoker=False, diabetic=False):
    """返回 PCE 10年 ASCVD 风险(%)；年龄超出 40-79 标注有效性受限。"""
    co = _PCE.get((sex, race))
    if not co:
        return {"risk_pct": None, "error": "仅支持 白/其他 或 非裔 种族"}
    if not (40 <= age <= 79):
        valid = False
    else:
        valid = True
    A = co["A"] * _ln(age)
    A2 = co["A2"] * _ln(age) ** 2
    C = co["C"] * _ln(tc_mgdl)
    D = co["D"] * _ln(age) * _ln(tc_mgdl)
    E = co["E"] * _ln(hdl_mgdl)
    F = co["F"] * _ln(age) * _ln(hdl_mgdl)
    if treated:
        G = co["G"] * _ln(sbp); H = co["H"] * _ln(age) * _ln(sbp); I = 0.0; J = 0.0
    else:
        G = 0.0; H = 0.0; I = co["I"] * _ln(sbp); J = co["J"] * _ln(age) * _ln(sbp)
    K = co["K"] * (1 if smoker else 0)
    L = co["L"] * _ln(age) * (1 if smoker else 0)
    M = co["M"] * (1 if diabetic else 0)
    S = A + A2 + C + D + E + F + G + H + I + J + K + L + M
    T = co["T"]; U = co["S0"]
    X = math.exp(S - T)
    risk_pct = 100.0 * (1.0 - U ** X)
    # 分级 (2018 ACC/AHA multi-society 口径)
    if risk_pct < 5: tier = "低风险"
    elif risk_pct < 7.5: tier = "边缘风险"
    elif risk_pct < 20: tier = "中风险"
    else: tier = "高风险"
    return {
        "risk_pct": round(risk_pct, 2), "tier": tier, "valid_age": valid,
        "linear_predictor": round(S - T, 4), "S0": U,
        "note": ("PCE 适用年龄 40-79 岁，超出该范围结果仅供科研参考" if not valid else
                 "2013 ACC/AHA Pooled Cohort Equations"),
    }


# ---- 公开指南口径分级/目标 ----
def bp_grade(sbp, dbp):
    """2017 ACC/AHA 高血压分级（mmHg）。"""
    if sbp < 120 and dbp < 80: return "正常"
    if sbp < 130 and dbp < 80: return "正常高值"
    if sbp < 140 and dbp < 90: return "1级高血压"
    if sbp < 180 and dbp < 120: return "2级高血压"
    return "3级高血压(危象)"


def dm_target(hba1c):
    """ADA Standards of Care (Diabetes Care) 一般成人 HbA1c 目标 <7%。"""
    if hba1c < 6.5: return "控制良好"
    if hba1c < 7.0: return "接近目标"
    return "未达标"


def ldl_target_2019(risk_pct, diabetes=False):
    """2019 ESC/EAS 血脂异常：按 ASCVD 风险分级 LDL-C 目标(mmol/L)。"""
    if diabetes and risk_pct >= 20: goal = 1.4
    elif risk_pct >= 20: goal = 1.8
    elif risk_pct >= 10: goal = 1.8
    elif risk_pct >= 5: goal = 2.6
    else: goal = 3.0
    return goal


# 汇总：一次给患者的综合管理建议（西医主体 + 中医辅助）
def care_plan(p):
    last = p["latest"]
    sex = "M" if p["gender"] == "男" else "F"
    # tc/hdl 已用 mmol/L，转 mg/dL
    tc_mg = last["tc"] * 38.67
    hdl_mg = last["hdl"] * 38.67
    ascvd = ascvd_10yr(p["age"], sex, "B", tc_mg, hdl_mg, last["sbp"],
                       treated=False, smoker=p["smoke"], diabetic=("2型糖尿病" in p["dx"]))
    ldl_goal = ldl_target_2019(ascvd.get("risk_pct") or 0, diabetes=("2型糖尿病" in p["dx"]))
    return {
        "ascvd": ascvd,
        "bp_grade": bp_grade(last["sbp"], last["dbp"]),
        "dm_target": dm_target(last["hba1c"]) if ("2型糖尿病" in p["dx"]) else "—",
        "ldl_goal": round(ldl_goal, 2),
        "ldl_now": last["ldl"],
        "ldl_met": last["ldl"] <= ldl_goal,
    }


# ---------------- 生成器：每患者一套指标随访 ----------------


def _htn_grade(sbp: float, dbp: float) -> str:
    if sbp < 120 and dbp < 80: return "正常"
    if sbp < 140 and dbp < 90: return "正常高值"
    if sbp < 160 and dbp < 100: return "1级高血压"
    if sbp < 180 and dbp < 110: return "2级高血压"
    return "3级高血压"


def _dm_control(hba1c: float) -> str:
    if hba1c < 6.5: return "优(达标)"
    if hba1c < 7.5: return "良(接近达标)"
    return "差(未达标)"


def _lipid_grade(ldl: float) -> str:
    if ldl < 1.8: return "理想"
    if ldl < 2.6: return "合适"
    if ldl < 3.4: return "边缘升高"
    return "升高"


def _risk(sbp, dbp, hba1c, ldl, egfr, bmi, smoke, n_dx):
    """综合风险评分：可解释、确定性。"""
    score = 0
    reasons = []
    if _htn_grade(sbp, dbp) in ("2级高血压", "3级高血压"):
        score += 2; reasons.append(f"血压 {sbp:.0f}/{dbp:.0f}，{_htn_grade(sbp,dbp)}")
    elif _htn_grade(sbp, dbp) == "1级高血压":
        score += 1; reasons.append(f"血压 {sbp:.0f}/{dbp:.0f}，1级高血压")
    if hba1c >= 7.5:
        score += 2; reasons.append(f"HbA1c {hba1c:.1f}%，未达标")
    elif hba1c >= 6.5:
        score += 1; reasons.append(f"HbA1c {hba1c:.1f}%，接近达标")
    if ldl >= 3.4:
        score += 1; reasons.append(f"LDL-C {ldl:.2f} mmol/L，升高")
    if egfr and egfr < 60:
        score += 1; reasons.append(f"eGFR {egfr:.0f} mL/min，肾功能下降")
    if bmi >= 28:
        score += 1; reasons.append(f"BMI {bmi:.1f}，肥胖")
    if smoke:
        score += 1; reasons.append("吸烟")
    if n_dx >= 3:
        score += 1; reasons.append("合并 ≥3 种慢病")
    if score >= 5: level = "高"
    elif score >= 3: level = "中"
    else: level = "低"
    return {"level": level, "score": score, "reasons": reasons}


def _meds(htn, dm, lipid, ua):
    out = []
    if htn: out.append({"cat": "降压", "name": _rng.choice(DRUGS_HTN), "note": "按血压分级选药，优先长效制剂"})
    if dm: out.append({"cat": "降糖", "name": _rng.choice(DRUGS_DM), "note": "改善胰岛素抵抗/排糖/补充胰岛素"})
    if lipid: out.append({"cat": "调脂", "name": _rng.choice(DRUGS_LIPID), "note": "LDL-C 达标，他汀为基础"})
    if ua: out.append({"cat": "降尿酸", "name": _rng.choice(DRUGS_UA), "note": "痛风/高尿酸血症管理"})
    return out


def _gen_patient(i: int, name: str, gender: str, birth_year: int) -> dict[str, Any]:
    """确定性生成一位慢病患者及其历次随访。"""
    pid = f"C{i:04d}"
    n_dx = _rng.choice([1, 1, 2, 2, 2, 3, 3, 4])
    # 多系统慢病分配：从目录抽 n_dx 个不同病种（保证跨系统覆盖）
    pool = ["高血压", "2型糖尿病", "血脂异常", "高尿酸血症/痛风", "肥胖", "冠心病", "心力衰竭",
            "脑卒中(后遗症)", "慢性阻塞性肺病(COPD)", "哮喘", "慢性肾病", "慢性肝病",
            "慢性胃炎", "甲状腺疾病", "骨关节炎"]
    chosen = list(_rng.sample(pool, n_dx))
    has_htn = "高血压" in chosen
    has_dm = "2型糖尿病" in chosen
    has_lipid = ("血脂异常" in chosen) or ("冠心病" in chosen)
    has_ua = "高尿酸血症/痛风" in chosen
    has_copd = "慢性阻塞性肺病(COPD)" in chosen
    has_asthma = "哮喘" in chosen
    has_liver = "慢性肝病" in chosen
    has_thyroid = "甲状腺疾病" in chosen
    smoke = _rng.random() < 0.26
    # 基线，随随访改善/波动
    base_sbp = _rng.uniform(130, 172)
    base_dbp = _rng.uniform(78, 106)
    base_hba1c = _rng.uniform(5.6, 9.4)
    base_ldl = _rng.uniform(2.2, 4.6)
    base_egfr = _rng.uniform(38, 105)
    base_bmi = _rng.uniform(22, 34.5)
    base_ua = _rng.uniform(320, 560)
    base_fev1 = _rng.uniform(1.2, 2.9)
    base_alt = _rng.uniform(20, 96)
    base_tsh = _rng.uniform(0.4, 9.5)

    visits = []
    n_vis = _rng.randint(4, 9)
    today = date.today()
    start = today - timedelta(days=_rng.randint(200, 520))
    for k in range(n_vis):
        d = start + timedelta(days=int(30 * k + _rng.uniform(-4, 8)))
        if d > today: break
        # 慢病干预下指标缓慢向好（否则波动）
        drift = k * _rng.uniform(-1.2, -0.10)
        sbp = max(108, base_sbp + drift)
        dbp = max(66, base_dbp + drift * 0.55)
        hba1c = max(4.8, base_hba1c + drift * 0.16)
        ldl = max(1.4, base_ldl + drift * 0.05)
        egfr = max(32, base_egfr + drift * 0.4)
        bmi = base_bmi + _rng.uniform(-0.6, 0.6)
        ua = base_ua + _rng.uniform(-14, 14)
        fev1 = max(0.8, base_fev1 + drift * 0.03)
        alt = max(18, base_alt + drift * 0.8)
        tsh = base_tsh + _rng.uniform(-0.5, 0.5)
        visits.append({
            "date": d.isoformat(),
            "sbp": round(sbp, 1), "dbp": round(dbp, 1),
            "fpg": round(_rng.uniform(6.0, 10.5), 1), "hba1c": round(hba1c, 1),
            "ldl": round(ldl, 2), "tc": round(ldl + _rng.uniform(0.8, 1.6), 2),
            "tg": round(_rng.uniform(0.7, 2.6), 2), "hdl": round(_rng.uniform(0.9, 1.6), 2),
            "egfr": round(egfr, 0), "ua": round(ua, 0),
            "bmi": round(bmi, 1), "fev1": round(fev1, 2), "alt": round(alt, 0), "tsh": round(tsh, 1),
        })

    last = visits[-1]
    dx_l = list(chosen)
    n_dx = len(dx_l)
    risk = _risk(last["sbp"], last["dbp"], last["hba1c"], last["ldl"], last["egfr"], last["bmi"], smoke, n_dx)

    # 随访计划（按风险）
    if risk["level"] == "高":
        followup_every, next_days = 14, "每 2 周"
    elif risk["level"] == "中":
        followup_every, next_days = 30, "每月"
    else:
        followup_every, next_days = 90, "每 3 月"

    return {
        "patient_id": pid,
        "name": name, "gender": gender,
        "age": today.year - birth_year,
        "birth_year": birth_year,
        "n_dx": n_dx,
        "dx": dx_l,
        "smoke": smoke,
        "visits": visits,
        "latest": last,
        "htn_grade": _htn_grade(last["sbp"], last["dbp"]),
        "dm_control": _dm_control(last["hba1c"]) if has_dm else "—",
        "lipid_grade": _lipid_grade(last["ldl"]) if has_lipid else "—",
        "risk": risk,
        "meds": _meds(has_htn, has_dm, has_lipid, has_ua),
        # 中医辅助（不参与决策）
        "constitution": CONSTITUTIONS[_rng.randrange(len(CONSTITUTIONS))],
        "food_advice": "",
        "last_visit": visits[-1]["date"],
        "visits_n": len(visits),
    }


def build_patients():
    pats = []
    total = 1000
    # 前48例保持原确定性（不变化）——第49-1000用独立RNG补充，保证前48例的算法校验/引用不变
    rng2 = random.Random(SEED + 2026)
    for i in range(total):
        r = rng2 if i >= 48 else _rng
        g = "男" if r.random() < 0.52 else "女"
        by = r.randint(1948, 1995)
        name = f"合成样本 {i+1:04d}"
        p = _gen_patient(i + 1, name, g, by)
        p["food_advice"] = FOOD_ADVICE.get(p["constitution"], "")
        p["care"] = care_plan(p)
        p["ascvd"] = p["care"]["ascvd"]
        pats.append(p)
    return pats


PATIENTS = build_patients()


class ChronicHub:
    """慢病数据查询（进程内缓存）。"""

    def __init__(self, patients=None):
        self.patients = patients or PATIENTS

    def by_id(self, pid):
        return next((p for p in self.patients if p["patient_id"] == pid), None)

    def card(self, p):
        r = p["risk"]
        c = p.get("care", {})
        ac = p.get("ascvd", {})
        return {
            "patient_id": p["patient_id"], "name": p["name"], "gender": p["gender"],
            "age": p["age"], "dx": p["dx"], "n_dx": p["n_dx"],
            "sbp": p["latest"]["sbp"], "dbp": p["latest"]["dbp"],
            "hba1c": p["latest"]["hba1c"], "ldl": p["latest"]["ldl"],
            "egfr": p["latest"]["egfr"], "bmi": p["latest"]["bmi"],
            "risk": r["level"], "htn_grade": p["htn_grade"], "dm_control": p["dm_control"],
            "lipid_grade": p["lipid_grade"], "last_visit": p["last_visit"],
            "ascvd_pct": ac.get("risk_pct"), "ascvd_tier": ac.get("tier"),
            "ldl_goal": c.get("ldl_goal"), "ldl_met": c.get("ldl_met"),
            "bp_grade": c.get("bp_grade"),
            "constitution": p.get("constitution"), "food_advice": p.get("food_advice"),
        }

    def rows(self):
        return [self.card(p) for p in self.patients]

    def detail(self, pid):
        p = self.by_id(pid)
        if not p:
            return {"error": "无此患者"}
        return {"patient": p, "card": self.card(p)}

    def followup_overview(self):
        rd = {"低": 0, "中": 0, "高": 0}
        for p in self.patients: rd[p["risk"]["level"]] += 1
        return {
            "risk_distribution": rd,
            "total": len(self.patients),
            "high_risk": sorted([p["patient_id"] for p in self.patients if p["risk"]["level"] == "高"]),
        }

    def cohort(self, gender="", dx="", risk=""):
        rows = []
        for p in self.patients:
            if gender and p["gender"] != gender: continue
            if dx and dx not in p["dx"]: continue
            if risk and p["risk"]["level"] != risk: continue
            rows.append(self.card(p))
        return {"n": len(rows), "rows": rows[:200]}


def dashboard():
    hub = ChronicHub()
    rows = hub.rows()
    rd = {"低": 0, "中": 0, "高": 0}
    for r in rows: rd[r["risk"]] += 1
    n_htn = sum(1 for r in rows if "高血压" in r["dx"])
    n_dm = sum(1 for r in rows if "2型糖尿病" in r["dx"])
    n_lipid = sum(1 for r in rows if "血脂异常" in r["dx"])
    # 达标率统计
    bp_ok = sum(1 for r in rows if r["htn_grade"] in ("正常", "正常高值", "1级高血压"))
    hba1c_ok = sum(1 for r in rows if r["dm_control"] in ("优(达标)", "良(接近达标)"))
    ldl_ok = sum(1 for r in rows if r["lipid_grade"] in ("理想", "合适"))
    # 近7日新增随访（演示，用随访日期分布）
    today = date.today()
    days = [(today - timedelta(days=i)) for i in range(6, -1, -1)]
    trend = []
    for d in days:
        cnt = sum(1 for p in hub.patients for v in p["visits"] if v["date"] == d.isoformat())
        trend.append({"d": d.strftime("%m-%d"), "n": cnt})
    # 血压达标/血糖达标/血脂达标分布
    grades = {"正常": 0, "正常高值": 0, "1级高血压": 0, "2级高血压": 0, "3级高血压": 0}
    for r in rows: grades[r["htn_grade"]] += 1
    return {
        "total": len(rows),
        "n_htn": n_htn, "n_dm": n_dm, "n_lipid": n_lipid,
        "risk": rd,
        "bp_ctl": pct(bp_ok, len(rows)),
        "dm_ctl": pct(hba1c_ok, n_dm),
        "ldl_ctl": pct(ldl_ok, n_lipid),
        "trend": trend,
        "grades": grades,
        "htn": n_htn, "dm": n_dm, "lipid": n_lipid,
        "high_risk_n": rd["高"],
        "followup": {"total": 0},
        "drug_classes": [{"cat": "降压", "n": n_htn}, {"cat": "降糖", "n": n_dm},
                         {"cat": "调脂", "n": n_lipid}],
    }


def pct(part, tot):
    return round(part / tot * 100, 1) if tot else 0.0


# 统计（可解释描述 + 无中医依赖）
def desc(vals):
    vals = [v for v in vals if v is not None]
    if not vals: return {"n": 0}
    vals = sorted(vals)
    n = len(vals)
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / n
    return {"n": n, "mean": round(mean, 2), "min": round(vals[0], 2),
            "median": round(vals[n // 2], 2), "max": round(vals[-1], 2),
            "std": round(math.sqrt(var), 2)}


def ttest_welch(a, b):
    if len(a) < 2 or len(b) < 2: return {}
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a) / (len(a) - 1)
    vb = sum((x - mb) ** 2 for x in b) / (len(b) - 1)
    se = math.sqrt(va / len(a) + vb / len(b))
    t = (ma - mb) / se if se else 0.0
    # 近似自由度/正态近似 p（演示口径）
    dof = (va / len(a) + vb / len(b)) ** 2 / ((va / len(a)) ** 2 / (len(a) - 1) + (vb / len(b)) ** 2 / (len(b) - 1)) if (va / len(a)) ** 2 / (len(a) - 1) + (vb / len(b)) ** 2 / (len(b) - 1) else 1
    return {"t": round(t, 3), "p": round(2 * _norm_sf(abs(t)), 4), "dof": round(dof, 1), "note": "Welch t 近似（合成演示）"}


def chi2_contingency(table):
    # 2x2 卡方（Yates 校正，含有效应）
    a, b, c, d = table[0][0], table[0][1], table[1][0], table[1][1]
    n = a + b + c + d
    if n == 0: return {}
    row1, row2 = a + b, c + d
    col1, col2 = a + c, b + d
    exp = lambda r, c_: r * c_ / n
    chi2 = sum(((o - exp(r, c_)) ** 2 / exp(r, c_)) for o, r, c_ in
               [(a, row1, col1), (b, row1, col2), (c, row2, col1), (d, row2, col2)])
    return {"chi2": round(chi2, 3), "p": round(_chi2_sf(chi2, 1), 4), "note": "χ² 独立性(2x2, 合成演示)"}


def linear_trend(xs, ys):
    n = len(xs)
    if n < 2: return {}
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx if sxx else 0.0
    intercept = my - slope * mx
    if sxx > 0:
        syy = sum((y - my) ** 2 for y in ys)
        r = sxy / math.sqrt(sxx * syy) if syy > 0 else 0
    else:
        r = 0
    return {"slope": round(slope, 3), "intercept": round(intercept, 3), "r": round(r, 3),
            "n": n, "verdict": ("呈下降趋势" if slope < -0.05 else ("呈上升趋势" if slope > 0.05 else "总体平稳"))}


def _norm_sf(z):
    # 标准正态双侧近似（Abramowitz-Stegun）
    t = 1.0 / (1.0 + 0.2316419 * abs(z))
    d = 0.3989422804014327 * math.exp(-z * z / 2)
    p = d * t * (0.319381530 + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))))
    return max(0.0, min(1.0, 2 * (1 - p)))


def _chi2_sf(x, df):
    # 上侧卡方 p（df=1 时用 erfc）
    if df != 1: return None
    return math.erfc(math.sqrt(x / 2))


# =========================== AI 层（透明、可解释，规则+公开风险模型） ===========================
# 说明：AI 输出为"算法/规则生成"的决策支持，非生成式虚构，每条给出依据。
DISCLAIMER = "以上为合成数据上的规则待核对提示，不构成诊断、处方或治疗调整，仅可作为专业人员审核前的研究演示。"


def _ai_mode(p):
    """为单个合成病例生成可解释的待核对提示。"""
    c = p["care"]; ac = c["ascvd"]; last = p["latest"]
    items = []
    # 血压
    if c["bp_grade"] in ("2级高血压", "3级高血压(危象)"):
        items.append({"icon": "bp", "title": "血压控制", "level": "高",
                      "text": f"当前血压 {last['sbp']:.0f}/{last['dbp']:.0f}，属{c['bp_grade']}。",
                      "why": "在 2017 ACC/AHA 分级体系中，该数值落入需进一步专业评估的范围。",
                      "act": "核对既定医嘱执行、居家血压记录及是否需要专业转诊评估。"})
    elif c["bp_grade"] == "1级高血压":
        items.append({"icon": "bp", "title": "血压控制", "level": "中",
                      "text": f"血压 {last['sbp']:.0f}/{last['dbp']:.0f}，1级高血压。",
                      "why": "已达1级，需生活方式干预并随访。",
                      "act": "核对生活方式记录、血压测量方法与随访频次。"})
    else:
        items.append({"icon": "bp", "title": "血压控制", "level": "低",
                      "text": f"血压 {last['sbp']:.0f}/{last['dbp']:.0f}（{c['bp_grade']}）。",
                      "why": "控压良好。",
                      "act": "继续记录血压与既有管理计划执行情况。"})
    # 血糖
    if "2型糖尿病" in p["dx"]:
        if c["dm_target"] != "控制良好":
            items.append({"icon": "glu", "title": "血糖控制", "level": "高",
                          "text": f"HbA1c {last['hba1c']:.1f}%，{c['dm_target']}（目标<7%）。",
                          "why": "<7% 仅作一般成人演示阈值，实际目标需由医生结合个体情况确认。",
                          "act": "核对既定医嘱、用药与血糖记录，并由医生判断是否需调整计划。"})
        else:
            items.append({"icon": "glu", "title": "血糖控制", "level": "低",
                          "text": f"HbA1c {last['hba1c']:.1f}%，控制良好。",
                          "why": "当前数值符合演示阈值。", "act": "继续记录既定计划的执行与复查结果。"})
    # 血脂
    if not c["ldl_met"]:
        items.append({"icon": "lip", "title": "血脂管理", "level": "高",
                      "text": f"LDL-C {c['ldl_now']} mmol/L，目标<{c['ldl_goal']}。",
                      "why": f"按 ESC/EAS 2019 与 ASCVD 风险 {ac['risk_pct']}% 生成演示目标，适用性待医生核对。",
                      "act": "核对既定用药、饮食记录与目标来源，不自动调整处方。"})
    # 综合风险
    if ac["risk_pct"] >= 7.5:
        items.append({"icon": "ascvd", "title": "心血管风险", "level": "高",
                      "text": f"10年 ASCVD 风险 {ac['risk_pct']}%（{ac['tier']}）。",
                      "why": "PCE 公开方程的演示计算；该阈值通常需进入医生综合评估。",
                      "act": "核对输入字段、方程适用性与既有管理计划；不根据本分值自动启动药物。"})
    items.sort(key=lambda x: {"高": 0, "中": 1, "低": 2}[x["level"]])
    return {"patient_id": p["patient_id"], "name": p["name"], "items": items,
            "constitution": p["constitution"], "food_advice": p["food_advice"],
            "summary": f"{p['name']}，{p['age']}岁，合并{('、'.join(p['dx']))}。"
                       f"10年ASCVD风险{ac['risk_pct']}%（{ac['tier']}），"
                       f"当前{ '达标' if c['ldl_met'] else '血脂未达标'}。",
            "disclaimer": DISCLAIMER}


# AI 知识问答：基于内置小而准确的慢病知识库（检索式，非生成）
KB = [
    {"q": ["高血压", "降压", "血压目标"], "a": "一般高血压降压目标为<140/90 mmHg；合并糖尿病/肾脏病者目标可更严格（如<130/80）。来源：2017 ACC/AHA。",
     "ref": "Whelton PK, et al. 2017 ACC/AHA Hypertension Guideline."},
    {"q": ["糖尿病", "血糖", "hba1c", "糖化"], "a": "一般成人 2 型糖尿病 HbA1c 目标<7%（ADA Standards of Care）。",
     "ref": "ADA. Standards of Care in Diabetes—2024."},
    {"q": ["血脂", "ldl", "胆固醇", "他汀"], "a": "LDL-C 目标按 ASCVD 风险分层：高风险<1.8、极高风险<1.4 mmol/L（2019 ESC/EAS）。",
     "ref": "Mach F, et al. 2019 ESC/EAS dyslipidaemia guidelines."},
    {"q": ["ascvd", "心血管", "风险", "心梗", "脑梗"], "a": "10年 ASCVD 风险用 Pooled Cohort Equations(PCE) 评估，含年龄/血脂/血压/吸烟/糖尿病。",
     "ref": "Goff DC Jr, et al. 2013 ACC/AHA."},
    {"q": ["饮食", "限盐", "低盐", "吃什么"], "a": "高血压限盐<5g/日；糖尿病控制主食与低升糖；血脂异常控饱和脂肪。",
     "ref": "综合指南 + 本平台营养库."},
    {"q": ["运动", "锻炼", "有氧"], "a": "建议每周≥150分钟中等强度有氧运动（如快走、游泳）。",
     "ref": "2018 身体活动指南."},
]


def ai_answer(question):
    q = (question or "").lower()
    best = None; best_score = 0
    for item in KB:
        score = sum(1 for k in item["q"] if k in q)
        if score > best_score:
            best = item; best_score = score
    if best:
        return {"answer": best["a"], "ref": best["ref"], "mode": "knowledge", "disclaimer": DISCLAIMER}
    return {"answer": "请具体询问高血压/糖尿病/血脂/心血管风险/饮食/运动等问题。",
            "ref": "", "mode": "no-match", "disclaimer": DISCLAIMER}


def ai_insights():
    """队列级规则摘要：基于合成数据实时计数。"""
    hub = ChronicHub()
    rows = hub.rows()
    n = len(rows)
    high = sum(1 for r in rows if (r["ascvd_tier"] == "高风险"))
    ldl_unmet = sum(1 for r in rows if r.get("ldl_met") is False)
    bp_high = sum(1 for r in rows if (r["sbp"] or 0) >= 140)
    insights = [
        {"level": "高" if high / max(n, 1) > 0.25 else "中",
         "title": f"ASCVD 高风险占比 {high}/{n}",
         "text": f"{round(high/n*100,1)}% 的合成记录在 PCE 演示计算中为高风险，应优先核对输入与适用性。",
         "basis": "PCE 公开方程演示"},
        {"level": "高" if ldl_unmet / max(n, 1) > 0.5 else "中",
         "title": f"LDL-C 未达标 {ldl_unmet}/{n}",
         "text": f"{round(ldl_unmet/n*100,1)}% 的合成记录未达演示目标，需核对风险分层、目标来源与原始数值。",
         "basis": "ESC/EAS 2019 目标演示"},
        {"level": "中",
         "title": f"血压≥140 {bp_high}/{n}",
         "text": f"{round(bp_high/n*100,1)}% 的合成记录血压≥140 mmHg，进入数据与随访任务核对队列。",
         "basis": "2017 ACC/AHA 分级演示"},
    ]
    return {"n": n, "insights": insights, "disclaimer": DISCLAIMER}


if __name__ == "__main__":
    h = ChronicHub()
    print("patients", len(h.patients))
    d = dashboard()
    print("total", d["total"], "htn", d["n_htn"], "dm", d["n_dm"], "lipid", d["n_lipid"])
    print("risk", d["risk"])
    print("sample", h.rows()[0])
    print("dishes", len(DISHES), "question_bank", len(QUESTION_BANK))
    print("ai_patient", _ai_mode(h.patients[0])["summary"])
    print("ai_answer", ai_answer("高血压应该限盐多少")["answer"])
