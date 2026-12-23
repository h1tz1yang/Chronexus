# -*- coding: utf-8 -*-
"""慢病（三高为主）中西医结合管理平台。

主体为心血管慢病风险管理：以公开风险方程和指南规则做合成数据演示，
而非自写评分。全部为合成演示数据，辅助参考、非诊疗建议。

核心算法（可引用）：
  - 10年 ASCVD 风险：Pooled Cohort Equations (PCE)，2013 ACC/AHA，
    Goff et al., J Am Coll Cardiol. 2014;63(25 Pt B):2935-2959.
    四组性别/种族系数 + 基线生存函数，公式 1-S0^exp(S-T)，仅作演示，未经独立验证。
  - 血压分级：2017 ACC/AHA 高血压指南。
  - 糖尿病 HbA1c 目标：ADA Standards of Care (Diabetes Care)。
  - LDL-C 目标分层：2019 ESC/EAS 血脂异常管理。
  - 统计检验：Welch t / χ² / 线性趋势（自实现、可复现）。

中医为**辅助调理模块**（体质/食疗/情志），不参与风险与用药决策。
"""
import base64, hashlib, hmac, json, os, secrets, sys, threading
import warnings
warnings.filterwarnings("ignore", category=SyntaxWarning)
from datetime import datetime, timedelta, date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from chronic_data import (  # noqa: E402
    ChronicHub, dashboard as ch_dash, ascvd_10yr, bp_grade, dm_target,
    ldl_target_2019, desc, ttest_welch, chi2_contingency, linear_trend,
    CONSTITUTIONS, FOOD_ADVICE, DISH_TAGS, DISHES, QUESTION_TAGS,
    QUESTION_BANK, QUESTIONNAIRES, FOLLOWUP_TASKS,
    _ai_mode, ai_answer, ai_insights, KB,
    DISEASE_CATALOG, DISEASE_NAMES,
)
import tcm_knowledge as TKM  # noqa: E402
import deepseek_llm as LLM  # noqa: E402

import local_store as STORE

HUB = ChronicHub()  # Synthetic cohort only.
PORT = int(os.environ.get('CHRONEXUS_PORT', '8100'))


# 给患者生成的食谱（内存演示）
RECIPES = STORE.all_items('recipes')

# 西医药历记录（内存演示）
RECORDS = {}
for _record in STORE.all_items('records').values():
    RECORDS.setdefault(_record['pid'], []).append(_record)
def _soap(pl):
    """根据患者最新检验数据自动预填 SOAP 概要（西医）。"""
    latest = pl.get("latest", {})
    card = HUB.card(pl)
    subjective = "患者" + pl.get("name","") + "，" + str(pl.get("age","")) + "岁，" + pl.get("gender","") + "，因" + ("、".join(pl.get("dx",[]) or [])) + "就诊。"
    objective = ("血压 " + str(latest.get("sbp")) + "/" + str(latest.get("dbp")) + " mmHg；"
                 "HbA1c " + str(latest.get("hba1c")) + "%；LDL-C " + str(latest.get("ldl")) + " mmol/L；"
                 "eGFR " + str(latest.get("egfr")) + " mL/min。")
    ascvd = pl.get("ascvd", {})
    assessment = (pl.get("dx",[]) or [])
    plan = ("待医生核对：血压/血糖/血脂记录与随访节奏；" + ("ASCVD " + str(ascvd.get("risk_pct")) + "%（" + str(ascvd.get("tier")) + "）仅为演示计算，须检查输入与适用性。" if ascvd.get("risk_pct") else ""))
    return {"S": subjective, "O": objective, "A": assessment, "P": plan}

def _recipe_for(pl):
    """按患者病种+营养标签从菜品库智能匹配，生成一日食谱（早/午/晚+加餐）。"""
    dx = pl.get("dx", [])
    # 该患者应避免/优先的标签
    prefer = []
    avoid = []
    if "高血压" in dx:
        prefer += ["低盐", "低脂"]; avoid += ["高盐"]
    if "2型糖尿病" in dx:
        prefer += ["低升糖", "高纤维"]; avoid += ["高升糖"]
    if "血脂异常" in dx:
        prefer += ["低脂", "高纤维"]; avoid += ["高脂"]
    if "肾脏病" in dx or any("肾" in d for d in dx):
        prefer += ["低盐", "护肾", "优质蛋白"]; avoid += ["高钾"]
    # 过滤：菜品至少命中一个 prefer，或含'适宜'对应病种
    cands = []
    for dish in DISHES:
        tags = dish.get("tags", [])
        suitable = dish.get("suitable", "")
        hit = any(t in tags for t in prefer)
        if any(k in suitable for k in dx): hit = True
        if hit and not any(a in tags for a in avoid):
            cands.append(dish)
    if not cands:
        return {'patient_id':pl['patient_id'],'name':pl['name'],'dx':dx,'items':[],
                'total_kcal':0,'prefer':prefer,'avoid':avoid,
                'tip':'当前菜品库没有同时满足筛选条件的条目，请由营养师核对；不自动放宽限制。'}
    order = ["早", "午", "晚", "加餐"]
    slots = ["主食/蛋白", "蛋白+蔬菜", "蛋白+蔬菜", "果蔬/低糖"]
    items = []
    for i, slot in enumerate(order):
        d = cands[i % max(1, len(cands))]
        items.append({"slot": slot, "dish": d["name"], "kcal": d["kcal"],
                      "tags": d["tags"], "desc": d["desc"], "suitable": d["suitable"]})
    total_kcal = sum(i["kcal"] for i in items)
    return {"patient_id": pl["patient_id"], "name": pl["name"],
            "dx": dx, "items": items, "total_kcal": total_kcal,
            "prefer": prefer, "avoid": avoid,
            "tip": "按病种/营养标签智能匹配，实际以营养师建议为准，辅助参考·非处方"}

USER, PASS = "demo", "local-demo"  # Public loopback demo only. No access control guarantee.
VERSION = "Chronexus 医脉经纬 1.1 · 本地研究演示原型 · 合成数据 · 非临床诊断产品"

# 问卷答题记录（内存演示；正式环境落库/写回随访库）
_ANSWERS = list(STORE.all_items('answers').values())
def _add_answers_rec(pid, qcode, answers, score):
    _ANSWERS.insert(0, {"id": 'A'+secrets.token_hex(8), "submitted_at": _now(),
                        "patient_id": pid, "question": qcode, "answers": answers,
                        "score": score, "status": "已提交"})
    STORE.put('answers', _ANSWERS[0]['id'], _ANSWERS[0])
    return _ANSWERS[0]


def llm_answer(question):
    """默认仅检索本地知识条目。"""
    q = (question or "").strip()
    if not q:
        return {"answer": "请输入问题。", "ref": "", "mode": "empty", "disclaimer": DISCLAIMER}
    # 匹配本地知识作上下文
    ql = q.lower()
    ctx_parts = []
    for it in KB:
        if any(k in ql for k in it["q"]):
            ctx_parts.append(f"- {it['a']}（{it['ref']}）")
    if not ctx_parts:
        return {"answer": "本地知识库没有找到可支持该问题的条目，暂不生成医疗结论。请补充具体问题或转由医生核对；急症请立即就医。", "ref": "无匹配证据", "mode": "abstain", "disclaimer": DISCLAIMER}
    if os.environ.get('CHRONEXUS_ALLOW_KNOWLEDGE_LLM') == '1':
        context = "\n".join(ctx_parts)
        r = LLM.ask(q, context=context)
        if r.get("mode") == "llm":
            return r
    return ai_answer(q)


def _ai_summary(pl):
    """病例数据始终留在本地。"""
    return None


def build_survey_plot():
    """用 matplotlib 画问卷答题统计（均分柱状图 + 得分比例折线），返回 PNG bytes。"""
    try:
        import io
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        # 中文字体
        plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS"]
        plt.rcParams["axes.unicode_minus"] = False
    except Exception:
        return b""
    # 自含统计（模块级，不依赖类方法）
    if not _ANSWERS:
        return b""
    by_q = {}
    for a in _ANSWERS:
        d = by_q.setdefault(a["question"], {"n": 0, "score_sum": 0.0, "items": 0})
        d["n"] += 1
        d["score_sum"] += float(a.get("score") or 0)
        d['items'] += len(a.get('answers', []))
    _qn = {x["code"]: x["n"] for x in QUESTIONNAIRES}
    rows = []
    for qcode, d in by_q.items():
        avg = d["score_sum"] / max(d["n"], 1)
        rows.append({"question": qcode, "avg_score": avg,
                     "pass_rate": 100 * d['score_sum'] / max(d['items'], 1)})
    names = [r["question"] for r in rows]
    avgs = [r["avg_score"] for r in rows]
    passes = [r["pass_rate"] for r in rows]
    fig, ax1 = plt.subplots(figsize=(7, 3.6), dpi=110)
    ax1.set_facecolor("#f8fafc"); fig.patch.set_facecolor("#ffffff")
    x = range(len(names))
    bars = ax1.bar(x, avgs, color="#2563eb", width=0.5, label="均分")
    ax1.set_ylabel("均分", color="#1a2233")
    ax1.set_xticks(list(x)); ax1.set_xticklabels(names, rotation=15, ha="right", fontsize=9)
    ax1.set_ylim(0, max(avgs + [1]) * 1.3)
    ax1.spines["top"].set_visible(False); ax1.spines["right"].set_visible(False)
    for i, v in enumerate(avgs):
        ax1.text(i, v + 0.05, f"{v:.1f}", ha="center", fontsize=8, color="#1a2233")
    ax2 = ax1.twinx()
    ax2.plot(list(x), passes, color="#16a34a", marker="o", linewidth=2, label="得分比例%")
    ax2.set_ylabel("得分比例 %", color="#16a34a")
    ax2.set_ylim(0, 100)
    ax2.spines["top"].set_visible(False)
    l1, la1 = ax1.get_legend_handles_labels(); l2, la2 = ax2.get_legend_handles_labels()
    ax1.legend(l1 + l2, la1 + la2, loc="upper right", fontsize=8)
    ax1.set_title("问卷答题统计（演示）", fontsize=11, fontweight="bold")
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()

def build_cohort_plot(gender="", dx="", risk=""):
    """按筛选画队列统计图：性别×指标均值柱状 + LDL达标/未达标占比。"""
    try:
        import io, matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS"]
        plt.rcParams["axes.unicode_minus"] = False
    except Exception:
        return b""
    rows = []
    for p in HUB.patients:
        if gender and p["gender"] != gender: continue
        if dx and dx not in p["dx"]: continue
        if risk and p["risk"]["level"] != risk: continue
        rows.append(HUB.card(p))
    if not rows:
        return b""
    m = [r for r in rows if r["gender"] == "男"]; f = [r for r in rows if r["gender"] == "女"]
    def mean(vals): return sum(vals)/len(vals) if vals else 0
    groups = []
    labels = []
    colors = []
    if m:
        groups.append([mean([r["sbp"] for r in m]), mean([r["hba1c"] for r in m]), mean([r["ldl"] for r in m])])
        labels.append("男"); colors.append("#2563eb")
    if f:
        groups.append([mean([r["sbp"] for r in f]), mean([r["hba1c"] for r in f]), mean([r["ldl"] for r in f])])
        labels.append("女"); colors.append("#12b3a8")
    metrics = ["收缩压", "HbA1c", "LDL-C"]
    import numpy as np
    groups = np.array(groups)
    fig, ax = plt.subplots(figsize=(7, 3.8), dpi=110)
    fig.patch.set_facecolor("#111a2e"); ax.set_facecolor("#0f1728")
    ax.spines["top"].set_visible(False); ax.spines["right"].set_visible(False)
    ax.tick_params(colors="#9fb2d0"); ax.xaxis.label.set_color("#9fb2d0"); ax.yaxis.label.set_color("#9fb2d0")
    ax.title.set_color("#e6edf7")
    x = np.arange(len(metrics)); w = 0.34
    for i, g in enumerate(groups):
        bars = ax.bar(x + (i-(len(groups)-1)/2)*w, g, w, label=labels[i], color=colors[i])
        for b in bars:
            ax.text(b.get_x()+b.get_width()/2, b.get_height(), f"{b.get_height():.1f}", ha="center", va="bottom", fontsize=8, color="#e6edf7")
    ax.set_xticks(x); ax.set_xticklabels(metrics, color="#9fb2d0")
    ax.set_ylabel("均值", color="#9fb2d0")
    ax.legend(loc="upper right", fontsize=8, facecolor="#111a2e", labelcolor="#e6edf7")
    ax.set_title(f"队列统计 · 按性别（n={len(rows)}）", fontsize=11, fontweight="bold")
    fig.tight_layout()
    buf = io.BytesIO(); fig.savefig(buf, format="png", bbox_inches="tight", facecolor="#111a2e")
    plt.close(fig)
    return buf.getvalue()


DISCLAIMER = "以上为算法/规则生成，仅供科研与教学演示 · 辅助参考，非诊疗建议，请由执业医师判断。"
ALGO_REF = [
    {"name": "10年 ASCVD 风险", "model": "Pooled Cohort Equations (PCE)",
     "ref": "Goff DC Jr, et al. 2013 ACC/AHA Guideline on the Assessment of Cardiovascular Risk. J Am Coll Cardiol. 2014;63(25 Pt B):2935-2959.",
     "use": "一级预防心血管风险评估、他汀决策"},
    {"name": "血压分级", "model": "2017 ACC/AHA 高血压指南",
     "ref": "Whelton PK, et al. 2017 ACC/AHA Hypertension Guideline. Hypertension. 2018;71:e13-e115.",
     "use": "高血压分级与降压目标"},
    {"name": "糖尿病 HbA1c 目标", "model": "ADA Standards of Care",
     "ref": "American Diabetes Association. Standards of Care in Diabetes—2024. Diabetes Care. 2024;47(Suppl 1).",
     "use": "血糖控制目标与随访评估"},
    {"name": "血脂 LDL-C 目标", "model": "2019 ESC/EAS 血脂异常",
     "ref": "Mach F, et al. 2019 ESC/EAS Guidelines for the management of dyslipidaemias. Eur Heart J. 2020;41:111-188.",
     "use": "按风险分层调脂目标"},
]

# 会话随进程重启失效。
SECRET = secrets.token_hex(32)
def issue(u):
    expiry = str(int(datetime.now().timestamp()) + 8 * 3600)
    signature = hmac.new(SECRET.encode(), (u + ':' + expiry).encode(), hashlib.sha256).hexdigest()
    return expiry + '.' + signature
def verify(c):
    try:
        expiry, signature = c.split('.', 1)
        expected = hmac.new(SECRET.encode(), (USER + ':' + expiry).encode(), hashlib.sha256).hexdigest()
        return int(expiry) > datetime.now().timestamp() and hmac.compare_digest(signature, expected)
    except (ValueError, TypeError):
        return False
def _dumps(x): return json.dumps(x, ensure_ascii=False).encode("utf-8")
def _now(): return datetime.now().strftime("%Y-%m-%d %H:%M")
def _split(val):
    if isinstance(val, list): return [str(x) for x in val]
    if isinstance(val, str):
        return [x for x in val.replace("，", ",").replace("、", ",").split(",") if x.strip()]
    return []


# ---- 综合管理建议（西医主体 + 中医辅助 + 随访）----
def _life_advice(p):
    c = p["care"]; last = p["latest"]
    out = []
    if last["bmi"] >= 28: out.append("控制体重（当前 BMI %.1f，建议 18.5-23.9）" % last["bmi"])
    if p["smoke"]: out.append("戒烟（吸烟显著升高 ASCVD 风险）")
    if last["sbp"] >= 140: out.append("限盐 <5g/日，规律测量血压")
    if last.get("hba1c") and last["hba1c"] >= 7: out.append("控制主食、规律运动，监测血糖")
    out.append("每周 ≥150 分钟中等强度有氧运动")
    return out


def _patient_payload(p):
    c = p["care"]; last = p["latest"]; ac = p.get("ascvd") or {}
    card = HUB.card(p)
    return {
        "patient": {
            "patient_id": p["patient_id"], "name": p["name"], "gender": p["gender"],
            "age": p["age"], "dx": p["dx"], "n_dx": p["n_dx"], "smoke": p["smoke"],
            "constitution": p["constitution"], "food_advice": p["food_advice"],
            "last_visit": p["last_visit"], "visits_n": p["visits_n"],
        },
        "card": card,
        "care": {
            "ascvd": ac, "bp_grade": c["bp_grade"], "dm_target": c["dm_target"],
            "ldl_goal": c["ldl_goal"], "ldl_now": last["ldl"], "ldl_met": c["ldl_met"],
            "risk": p["risk"], "meds": p["meds"],
            "life": _life_advice(p),
        },
        "series": p["visits"],
    }


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def send(self, obj, code=200, ct="application/json; charset=utf-8", extra=None):
        b = _dumps(obj) if isinstance(obj, (dict, list)) else str(obj).encode("utf-8")
        self.send_response(code); self.send_header("Content-Type", ct)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def authed(self):
        raw = self.headers.get("Cookie") or ""
        for p in raw.split(";"):
            if p.strip().startswith("sid="): return verify(p.strip()[4:])
        return False
    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 <= n <= 262144:
            raise ValueError('请求内容过大')
        body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        if not isinstance(body, dict): raise ValueError('请求必须为 JSON 对象')
        return body

    def do_GET(self):
        p = urlparse(self.path).path
        if p in ("/", "/login"):
            self.send(HTML if (p == "/" and self.authed()) else LOGIN_HTML, ct="text/html; charset=utf-8")
            return
        if p == "/favicon.ico":
            self.send(b"", 204, ct="image/x-icon"); return
        if p == "/vendor/d3.min.js":
            try:
                with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "_vendor", "d3.min.js"), "rb") as f:
                    b = f.read()
                self.send_response(200); self.send_header("Content-Type", "application/javascript")
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
            except Exception:
                self.send(b"", 404); 
            return
        if p == '/logout':
            self.send('',302,extra={'Location':'/login','Set-Cookie':'sid=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0'})
            return
        if p == '/assets/workbench.js':
            with open(os.path.join(os.path.dirname(__file__), '_assets', 'workbench.js'), encoding='utf-8') as script:
                self.send(script.read(),ct='application/javascript; charset=utf-8')
            return
        if not self.authed(): return self.send({"ok": False, "error": "未登录"}, 401)
        q = parse_qs(urlparse(self.path).query)
        ok = lambda d: {"ok": True, "result": d}
        try:
            if p == "/api/dashboard":
                return self.send(ok(self._dashboard()))
            if p == "/api/patients":
                rows = HUB.rows()
                return self.send(ok({"rows": rows, "total": len(rows)}))
            if p == "/api/ai/screen":
                # AI 智能筛查：按指标+病种给每位患者打风险标签并生成 AI 建议
                screen = self._ai_screen()
                return self.send(ok(screen))
            if p.startswith("/api/patient/"):
                pid = p[len("/api/patient/"):]
                pl = HUB.by_id(pid)
                if not pl: return self.send({"ok": False, "error": "无此患者"}, 404)
                return self.send(ok(_patient_payload(pl)))
            if p == "/api/stats":
                return self.send(ok(self._stats(q)))
            if p == "/api/unmet":
                # 未达标清单（拟干预）
                rows = [r for r in HUB.rows() if (r.get("ldl_met") is False) or (r.get("ascvd_tier") == "高风险")]
                return self.send(ok({"rows": rows, "total": len(rows)}))
            if p == "/api/notifications":
                return self.send(ok(self._notifications()))
            if p == "/api/followup":
                return self.send(ok(self._followup_overview()))
            if p == '/api/followup/workflow':
                return self.send(ok({'tasks': list(STORE.all_items('tasks').values()), 'boundary': '本地单账号模拟审核，未连接真实患者端'}))
            if p == "/api/guidelines":
                return self.send(ok(ALGO_REF))
            if p == "/api/dishes":
                return self.send(ok({"tags": DISH_TAGS, "items": DISHES, "total": len(DISHES)}))
            if p == "/api/diseases":
                return self.send(ok({"list": DISEASE_CATALOG, "total": len(DISEASE_CATALOG)}))
            if p == "/api/recipe":
                # 为指定患者生成食谱（按病种+营养标签智能匹配，存内存）
                pid = q.get("pid", [""])[0]
                pl = HUB.by_id(pid)
                if not pl: return self.send({"ok": False, "error": "无此患者"}, 404)
                rx = _recipe_for(pl)
                RECIPES[pid] = rx
                return self.send(ok(rx))
            if p == "/api/recipe/get":
                # 读取某患者已保存的配餐（供患者详情显示）
                pid = q.get("pid", [""])[0]
                rx = RECIPES.get(pid)
                return self.send(ok(rx or {"patient_id": pid, "items": [], "total_kcal": 0}))
            if p == "/api/record":
                pid = q.get("pid", [""])[0]
                if pid:
                    return self.send(ok({"records": RECORDS.get(pid, []), "empty": not RECORDS.get(pid)}))
                return self.send(ok({"records": [{k: v} for k, v in RECORDS.items()][:50], "empty": not RECORDS}))
            if p == "/api/question":
                return self.send(ok({
                    "tags": QUESTION_TAGS, "bank": QUESTION_BANK,
                    "questionnaires": QUESTIONNAIRES, "tasks": FOLLOWUP_TASKS,
                    "bank_n": len(QUESTION_BANK), "q_n": len(QUESTIONNAIRES),
                    "answers": _ANSWERS[:200], "answers_n": len(_ANSWERS)}))
            if p == "/api/survey/records":
                return self.send(ok({"records": _ANSWERS[:200], "total": len(_ANSWERS)}))
            if p == "/api/research/survey":
                return self.send(ok(self._survey_stats()))
            if p == "/api/research/survey_plot":
                png = build_survey_plot()
                b = png if isinstance(png, (bytes, bytearray)) else str(png).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            if p == "/api/research/cohort_plot":
                png = build_cohort_plot(q.get("gender", [""])[0], q.get("dx", [""])[0], q.get("risk", [""])[0])
                b = png if isinstance(png, (bytes, bytearray)) else str(png).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            if p == "/api/ai/patient":
                pid = q.get("pid", [""])[0]
                pl = HUB.by_id(pid)
                if not pl: return self.send({"ok": False, "error": "无此患者"}, 404)
                mode = _ai_mode(pl)
                return self.send(ok(mode))
            if p == "/api/ai/ask":
                return self.send(ok(llm_answer(q.get("q", [""])[0])))
            if p == "/api/ai/insights":
                return self.send(ok(ai_insights()))
            if p == "/api/knowledge/cats":
                return self.send(ok(TKM.knowledge_cats()))
            if p == "/api/knowledge/graph":
                return self.send(ok(TKM.knowledge_graph()))
            if p == "/api/knowledge/search":
                kw = (q.get("q", [""])[0] or "").strip()
                hits = []
                if kw:
                    for c in TKM.knowledge_cats():
                        for it in c["items"]:
                            if kw in it:
                                hits.append({"category": c["cat"], "text": it})
                return self.send(ok({"query": kw, "hits": hits[:20], "total": len(hits)}))
            if p == "/api/quality/insight":
                return self.send(ok(STORE.quality(HUB.patients)))
            if p == "/api/export":
                pid = q.get("pid", [""])[0]
                pl = HUB.by_id(pid)
                if not pl: return self.send({"ok": False, "error": "no pid"}, 400)
                return self._export(pl, pid)
            if p == "/api/health":
                return self.send(ok({"version": VERSION, "user": USER, "generated_at": _now()}))
            return self.send({"ok": False, "error": "not found"}, 404)
        except Exception as e:
            return self.send({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)

    def _dashboard(self):
        d = ch_dash()
        rows = HUB.rows()
        # 按公开 PCE 方程进行 ASCVD 分层演示
        ac_counts = {"低风险": 0, "边缘风险": 0, "中风险": 0, "高风险": 0}
        for r in rows:
            t = r.get("ascvd_tier") or "低风险"
            ac_counts[t] = ac_counts.get(t, 0) + 1
        # 未达标 LDL / 未控血压 / 未控血糖
        ldl_unmet = sum(1 for r in rows if r.get("ldl_met") is False)
        bp_high = sum(1 for r in rows if (r.get("sbp") or 0) >= 140)
        dm_unmet = sum(1 for r in rows if r.get("dm_control") and r["dm_control"] != "优(达标)")
        # 近7日随访
        today = date.today()
        trend = []
        for i in range(6, -1, -1):
            dd = today - timedelta(days=i)
            cnt = sum(1 for p in HUB.patients for v in p["visits"] if v["date"] == dd.isoformat())
            trend.append({"d": dd.strftime("%m-%d"), "n": cnt})
        # 各慢病病种患者数（跨系统）
        d_dx = {}
        for p in HUB.patients:
            for x in (p.get("dx") or []):
                d_dx[x] = d_dx.get(x, 0) + 1
        return {
            "version": VERSION,
            "d_dx": d_dx,
            "kpi": [
                {"icon": "🧑‍⚕️", "k": "慢病患者", "v": d["total"]},
                {"icon": "🩸", "k": "高血压", "v": d["n_htn"]},
                {"icon": "🍬", "k": "糖尿病", "v": d["n_dm"]},
                {"icon": "🧈", "k": "血脂异常", "v": d["n_lipid"]},
                {"icon": "⚠️", "k": "ASCVD高风险", "v": ac_counts["高风险"]},
                {"icon": "🎯", "k": "血压控制率", "v": "%s%%" % d["bp_ctl"]},
                {"icon": "🎯", "k": "血糖控制率", "v": "%s%%" % d["dm_ctl"]},
                {"icon": "🎯", "k": "LDL-达标率", "v": "%s%%" % d["ldl_ctl"]},
                {"icon": "📉", "k": "LDL未达标", "v": ldl_unmet},
                {"icon": "⚠️", "k": "血压≥140", "v": bp_high},
            ],
            "ascvd_dist": ac_counts,
            "grades": d["grades"],
            "trend": trend,
            "drug": d["drug_classes"],
            "algo_ref": ALGO_REF,
            "generated_at": _now(),
        }

    def _survey_stats(self):
        """问卷答题聚合：按问卷统计份数/均分/达标。"""
        if not _ANSWERS:
            return {"total": 0, "by_question": [], "empty": True}
        by_q = {}
        for a in _ANSWERS:
            d = by_q.setdefault(a["question"], {"n": 0, "score_sum": 0.0, "items": 0})
            d["n"] += 1
            d["score_sum"] += float(a.get("score") or 0)
            d['items'] += len(a.get('answers', []))
        qn = {x["code"]: x["n"] for x in QUESTIONNAIRES}
        rows = []
        for qcode, d in by_q.items():
            avg = d["score_sum"] / max(d["n"], 1)
            denom = qn.get(qcode, 10) or 10
            rows.append({"question": qcode, "n": d["n"],
                         "avg_score": round(avg, 2),
                         "pass_rate": round(100 * d['score_sum'] / max(d['items'], 1), 1)})
        rows.sort(key=lambda r: -r["n"])
        return {"total": len(_ANSWERS), "by_question": rows,
                "overall_avg": round(sum(float(a.get('score') or 0) for a in _ANSWERS) / len(_ANSWERS), 2),
                "metric_note": "得分比例=总得分/实际作答题数，不代表临床达标率；仅为自编演示问卷"}

    def _stats(self, q):
        gender = q.get("gender", [""])[0]
        dx = q.get("dx", [""])[0]
        risk = q.get("risk", [""])[0]
        rows = []
        for p in HUB.patients:
            if gender and p["gender"] != gender: continue
            if dx and dx not in p["dx"]: continue
            if risk and p["risk"]["level"] != risk: continue
            rows.append(HUB.card(p))
        sbps = [r["sbp"] for r in rows if r["sbp"] is not None]
        hba1cs = [r["hba1c"] for r in rows if r["hba1c"] is not None]
        ldl = [r["ldl"] for r in rows if r["ldl"] is not None]
        # 男 vs 女 血压 Welch t
        m = [r["sbp"] for r in rows if r["gender"] == "男" and r["sbp"] is not None]
        f = [r["sbp"] for r in rows if r["gender"] == "女" and r["sbp"] is not None]
        gc = ttest_welch(m, f) if (m and f) else {}
        # χ²：高血压分级 ≥140 vs 血脂未达标
        tbl = [[sum(1 for r in rows if (r["sbp"] or 0) >= 140 and r.get("ldl_met") is False),
                sum(1 for r in rows if (r["sbp"] or 0) >= 140 and r.get("ldl_met") is not False)],
               [sum(1 for r in rows if (r["sbp"] or 0) < 140 and r.get("ldl_met") is False),
                sum(1 for r in rows if (r["sbp"] or 0) < 140 and r.get("ldl_met") is not False)]]
        cc = chi2_contingency(tbl)
        return {"n": len(rows), "rows": rows[:200], "describe_sbp": desc(sbps),
                "describe_hba1c": desc(hba1cs), "describe_ldl": desc(ldl),
                "group_compare": gc, "chi2": cc}

    def _ai_screen(self):
        """AI 智能筛查：按指标+病种给每位患者打风险标签并生成 AI 建议。"""
        rows = HUB.rows()
        high = []
        for r in rows:
            flags = []
            risk = "低"
            if (r.get("ascvd_tier") == "高风险") or ((r.get("ascvd_pct") or 0) >= 20):
                flags.append("ASCVD高风险"); risk = "高"
            if (r.get("sbp") or 0) >= 160: flags.append("血压≥160"); risk = "高"
            elif (r.get("sbp") or 0) >= 140: flags.append("血压≥140")
            if (r.get("hba1c") or 0) >= 8: flags.append("血糖未控HbA1c≥8"); risk = "高"
            if (r.get("ldl_met") is False) or ((r.get("ldl") or 0) >= 3.4): flags.append("LDL未达标")
            if (r.get("egfr") or 0) < 60: flags.append("肾功能受损eGFR<60")
            if (r.get("bmi") or 0) >= 28: flags.append("肥胖")
            if not flags: flags = ["指标平稳"]
            if risk == "高":
                high.append({"pid": r["patient_id"], "name": r["name"], "gender": r["gender"],
                             "age": r["age"], "risk": risk, "flags": flags, "dx": r.get("dx", [])})
        high.sort(key=lambda x: (x["risk"] != "高", -sum(1 for f in x["flags"] if f != "指标平稳")))
        # AI 智能筛查叙述
        n_high = len(high)
        n_bad = sum(1 for r in rows if (r.get("ascvd_tier") == "高风险") or ((r.get("hba1c") or 0) >= 8) or ((r.get("sbp") or 0) >= 160))
        narrative = ("基于 PCE/ASCVD 分层与未达标指标智能筛查：共 %d 位患者，其中自动识别 **%d 位高风险**（高风险 ASCVD、收缩压≥160、HbA1c≥8 等）。"
                     "建议对高风险人群优先强化干预（他汀/降压/控糖），并安排 2 周内随访复查。" % (len(rows), n_bad))
        return {"total": len(rows), "high": high, "n_high": n_high,
                "n_bad": n_bad, "narrative": narrative,
                "rule": "ASCVD(PCE)≥20% / 收缩压≥160 / HbA1c≥8 / 合并多指标未达标等演示规则组合；未作临床校准"}

    def _notifications(self):
        """模拟通知：从队列生成（高风险/未达标/逾期），供顶栏通知中心。"""
        rows = HUB.rows()
        n = []
        ascvd_high = [r for r in rows if r.get("ascvd_tier") == "高风险"]
        ldl_unmet = [r for r in rows if r.get("ldl_met") is False]
        bp_high = [r for r in rows if (r.get("sbp") or 0) >= 140]
        dm_unmet = [r for r in rows if r.get("dm_control") and r["dm_control"] != "优(达标)"]
        # 生成通知（优先级排序）
        for r in ascvd_high[:3]:
            n.append({"id": "N-ascvd-" + r["patient_id"], "level": "bad",
                      "title": "ASCVD 高风险", "text": r["patient_id"] + " 10年ASCVD风险≥20%，建议强化干预",
                      "time": "今日", "pid": r["patient_id"], "i": "⚠"})
        for r in ldl_unmet[:3]:
            n.append({"id": "N-ldl-" + r["patient_id"], "level": "warn",
                      "title": "LDL-C 未达标", "text": r["patient_id"] + " LDL=" + str(r["ldl"]) + "，目标<" + str(r.get("ldl_goal") or "-"),
                      "time": "今日", "pid": r["patient_id"], "i": "🧈"})
        for r in bp_high[:2]:
            n.append({"id": "N-bp-" + r["patient_id"], "level": "warn",
                      "title": "血压≥140", "text": r["patient_id"] + " 血压 " + str(r["sbp"]) + "/" + str(r["dbp"]) + "，需强化降压",
                      "time": "今日", "pid": r["patient_id"], "i": "🩸"})
        return {"unread": len(n), "items": n}

    def _followup_overview(self):
        rd = {"低": 0, "中": 0, "高": 0}
        for p in HUB.patients: rd[p["risk"]["level"]] += 1
        # 任务看板（模拟）
        kinds = ["血压随访", "血糖监测", "血脂复查", "用药提醒", "生活方式"]
        by_kind = {}
        for k in kinds:
            tot = len(HUB.patients)
            done = int(tot * (0.72 if k in ("血压随访", "用药提醒") else 0.6))
            by_kind[k] = {"total": tot, "done": done}
        high = [HUB.card(p) for p in HUB.patients if p["risk"]["level"] == "高"][:6]
        return {"risk_distribution": rd, "by_kind": by_kind, "high_risk": high,
                "total_tasks": sum(v["total"] for v in by_kind.values()),
                "done_tasks": sum(v["done"] for v in by_kind.values())}

    def _export(self, pl, pid):
        c = pl["care"]; ac = c["ascvd"]; latest = pl["latest"]
        life = []
        if latest.get("bmi") and latest["bmi"] >= 28: life.append(f"控制体重（当前 BMI {latest['bmi']}，建议 18.5-23.9）")
        if pl.get("smoke"): life.append("戒烟（吸烟显著升高 ASCVD 风险）")
        if latest.get("sbp") and latest["sbp"] >= 140: life.append("限盐 <5g/日，规律测量血压")
        if latest.get("hba1c") and latest["hba1c"] >= 7: life.append("控制主食、规律运动，监测血糖")
        life.append("每周 ≥150 分钟中等强度有氧运动")
        L = [f"# 慢病随访报告 · {pid}（{pl['name']}）", "",
             f"- 性别：{pl['gender']}　年龄：{pl['age']}　合并症：{'、'.join(pl['dx'])}",
             f"- 高血压分级：**{c['bp_grade']}**　HbA1c：{latest.get('hba1c')}%（{c['dm_target']}）",
             f"- LDL-C：{c['ldl_now']} mmol/L　目标 <{c['ldl_goal']}　{'达标' if c['ldl_met'] else '未达标'}",
             f"- **10年 ASCVD 风险：{ac.get('risk_pct')}%**（{ac.get('tier')}）",
             "", "## 用药", ""]
        for m in (pl.get("meds") or []):
            L.append(f"- {m['cat']}：{m['name']}（{m['note']}）")
        L += ["", "## 风险分层依据", ""]
        for r in (pl.get("risk", {}).get("reasons") or []): L.append(f"- {r}")
        L += ["", "## 生活方式建议", ""]
        for a in life: L.append(f"- {a}")
        L += ["", "## 中医辅助调理（不参与决策）", "",
              f"- 体质：{pl.get('constitution')}；{pl.get('food_advice')}",
              "", "---", "> " + DISCLAIMER,
              "> 算法：PCE (2013 ACC/AHA) 等公开方程与指南规则；数据为合成演示。"]
        md = "\n".join(L).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{pid}_report.md"')
        self.send_header("Content-Length", str(len(md)))
        self.end_headers(); self.wfile.write(md)

    def do_POST(self):
        p = urlparse(self.path).path
        try:
            b = self._body()
        except (ValueError, UnicodeError):
            return self.send({"ok": False, "error": "无效请求，需提供不超过256KB的JSON对象"}, 400)
        origin = self.headers.get('Origin')
        if origin and urlparse(origin).netloc != self.headers.get('Host'):
            return self.send({"ok": False, "error": "拒绝跨站写入"}, 403)
        if p == "/api/login":
            if b.get("username") == USER and b.get("password") == PASS:
                self.send({"ok": True}, extra={"Set-Cookie": f"sid={issue(USER)}; Path=/; HttpOnly; SameSite=Lax"})
            else:
                self.send({"ok": False, "error": "用户名或密码错误"}, 401)
            return
        if not self.authed(): return self.send({"ok": False, "error": "未登录"}, 401)
        ok = lambda d: {"ok": True, "result": d}
        try:
            if p == "/api/ascvd":
                # 交互式 PCE 计算器
                try:
                    age=int(b.get('age',0)); numbers=[int(b.get(k,0)) for k in ('tc','hdl','sbp')]
                except (ValueError,TypeError):
                    return self.send({'ok':False,'error':'请输入有效数字'},400)
                if not 40<=age<=79 or any(v<=0 or v>1000 for v in numbers) or b.get('sex') not in ('M','F') or b.get('race') not in ('W','B'):
                    return self.send({'ok':False,'error':'超出当前PCE演示输入范围；不输出外推风险'},400)
                res = ascvd_10yr(int(b.get("age") or 0), b.get("sex", "M"), b.get("race", "B"),
                                 int(b.get("tc") or 0), int(b.get("hdl") or 0), int(b.get("sbp") or 0),
                                 treated=bool(b.get("treated")), smoker=bool(b.get("smoker")),
                                 diabetic=bool(b.get("diabetic")))
                return self.send(ok(res))
            if p == "/api/syndrome":
                # 中西医结合证型规则演示（可解释，不替代诊断）
                res = TKM.syndrome_predict(_split(b.get("symptoms")), _split(b.get("tongue")),
                                           _split(b.get("pulse")), str(b.get("text", "")))
                return self.send(ok(res))
            if p == "/api/casegen":
                res = TKM.write_case(str(b.get("keywords", "")), str(b.get("patient_id", "演示患者")),
                                     int(b.get("age") or 0) or 52, str(b.get("gender") or "男"))
                return self.send(ok(res))
            if p == "/api/followup/plan":
                # 给某患者生成随访节奏（按风险）
                pl = HUB.by_id(b.get("patient_id", ""))
                if not pl: return self.send({"ok": False, "error": "无此患者"}, 404)
                r = pl["risk"]["level"]
                plan = {"risk": r, "questions": [], "remind": ""}
                if r == "高":
                    plan["questions"] = ["每周血压×3", "每月血糖×4", "每3月血脂", "用药依从性"]
                    plan["remind"] = "每 2 周联系，必要时转诊"
                elif r == "中":
                    plan["questions"] = ["每周血压×2", "每月血糖×2", "每6月血脂"]
                    plan["remind"] = "每月随访"
                else:
                    plan["questions"] = ["每月血压", "每季度血糖", "每6月血脂"]
                    plan["remind"] = "每 3 月随访"
                plan.update(id='F'+secrets.token_hex(8), patient_id=pl['patient_id'], status='draft',
                            created_at=_now(), evidence='合成病例既有风险标签与演示规则，非新训练模型',
                            audit=[{'event':'draft','at':_now(),'actor':USER}])
                STORE.put('tasks',plan['id'],plan)
                return self.send(ok(plan))
            if p in ('/api/followup/review', '/api/followup/complete'):
                task = STORE.all_items('tasks').get(str(b.get('id','')))
                if not task: return self.send({'ok':False,'error':'任务不存在'},404)
                if p.endswith('/review'):
                    if task['status'] != 'draft': return self.send({'ok':False,'error':'仅草案可审核'},409)
                    if b.get('decision') not in ('approved','rejected'): return self.send({'ok':False,'error':'审核结果无效'},400)
                    task['status']=b['decision']
                    task['review_note']=str(b.get('note',''))[:2000]
                else:
                    if task['status'] != 'approved': return self.send({'ok':False,'error':'仅已审核任务可记录反馈'},409)
                    if not str(b.get('feedback','')).strip(): return self.send({'ok':False,'error':'请填写执行反馈'},400)
                    task['status']='completed';task['feedback']=str(b['feedback'])[:2000]
                task['audit'].append({'event':task['status'],'at':_now(),'actor':USER})
                STORE.put('tasks',task['id'],task)
                return self.send(ok(task))
            if p == "/api/survey/submit":
                if not (b.get("patient_id") or "").strip():
                    return self.send({"ok": False, "error": "请填写患者编号"}, 400)
                if not b.get("scale"):
                    return self.send({"ok": False, "error": "请选择量表"}, 400)
                record={"id":'S'+secrets.token_hex(8),
                    "submitted_at": _now(), "patient_id": b["patient_id"].strip(),
                    "scale": b["scale"], "note": b.get("note", "")}
                if not HUB.by_id(record['patient_id']): return self.send({'ok':False,'error':'患者编号无效'},400)
                STORE.put('surveys',record['id'],record)
                return self.send(ok({'accepted':True,'record':record,'hint':'已登记到本地演示库'}))
            if p == "/api/question/submit":
                # 提交问卷答题
                pid = (b.get("patient_id") or "").strip()
                if not pid or not HUB.by_id(pid):
                    return self.send({"ok": False, "error": "请填写患者编号"}, 400)
                qcode = b.get("question", "")
                answers = b.get("answers", [])
                if not isinstance(answers, list) or not answers:
                    return self.send({"ok": False, "error": "请作答后提交"}, 400)
                if not qcode or len(answers) > 100 or any(not isinstance(a, dict) or a.get('score') not in (0, 0.5, 1) for a in answers):
                    return self.send({"ok": False, "error": "请选择问卷并完成有效作答"}, 400)
                score = round(sum(a['score'] for a in answers), 1)
                rec = _add_answers_rec(pid, qcode, answers, score)
                return self.send(ok({"accepted": True, "record": rec,
                                     "hint": "已记录，可在「答题记录」与科研模块查看"}))
            if p == "/api/record/save":
                # 保存西医药历（SOAP）
                pid = (b.get("patient_id") or "").strip()
                if not pid or not HUB.by_id(pid): return self.send({"ok": False, "error": "请选择有效患者"}, 400)
                rec = {"id": 'R'+secrets.token_hex(8), "pid": pid, "date": _now(),
                       "S": b.get("S", ""), "O": b.get("O", ""), "A": b.get("A", ""), "P": b.get("P", "")}
                STORE.put('records', rec['id'], rec)
                RECORDS.setdefault(pid, []).insert(0, rec)
                return self.send(ok({"record": rec, "hint": "病历已保存（演示）"}))
            if p == "/api/recipe/save":
                # 保存用户编辑后的配餐到患者（反馈到患者详情）
                pid = (b.get("patient_id") or "").strip()
                items = b.get("items")
                total = b.get("total_kcal")
                if not pid or not HUB.by_id(pid): return self.send({"ok": False, "error": "请选择有效患者"}, 400)
                if not isinstance(items, list) or len(items)>30 or any(not isinstance(x,dict) or not isinstance(x.get('kcal',0),(int,float)) or not 0 <= x.get('kcal',0) <= 10000 for x in items):
                    return self.send({"ok": False, "error": "配餐数据无效"}, 400)
                total = sum(x.get('kcal',0) for x in items)
                RECIPES[pid] = {"patient_id": pid, "items": items, "total_kcal": total or sum((x.get("kcal") or 0) for x in items)}
                STORE.put('recipes', pid, RECIPES[pid])
                return self.send(ok({"hint": "配餐已保存并同步到患者详情"}))
            return self.send({"ok": False, "error": "not found"}, 404)
        except Exception as e:
            return self.send({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)


LOGIN_HTML = """<!DOCTYPE html><html lang="zh-CN" data-theme="dark"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>登录 · Chronexus 医脉经纬</title><style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:"Microsoft YaHei",system-ui,sans-serif;min-height:100vh;display:flex;align-items:center;justify-content:center;
 background:radial-gradient(1200px 600px at 20% -10%,#1f6feb22,transparent),radial-gradient(900px 500px at 90% 110%,#22d3aa14,transparent),#0b1120;color:#e6edf6}
.glass{width:400px;padding:30px;border-radius:18px;background:rgba(20,32,52,.72);border:1px solid rgba(120,160,220,.18);
 box-shadow:0 30px 60px rgba(0,0,0,.45);backdrop-filter:blur(8px)}
.logo{display:flex;align-items:center;gap:10px;margin-bottom:6px}
.logo .dot{width:34px;height:34px;border-radius:10px;background:linear-gradient(135deg,#2f6fae,#22d3aa);display:flex;align-items:center;justify-content:center;font-size:18px}
.logo h1{font-size:17px;color:#fff}
.sub{color:#8fa4c0;font-size:12px;margin-bottom:22px}
label{display:block;color:#a9b8d0;font-size:12px;margin:12px 0 5px}
input{width:100%;padding:11px 13px;border-radius:10px;border:1px solid #2c3d57;background:#0e1a2b;color:#e6edf6;font-size:14px}
input:focus{outline:none;border-color:#2f6fae}
button{width:100%;margin-top:20px;padding:12px;border:0;border-radius:10px;cursor:pointer;font-size:15px;font-weight:700;color:#fff;
 background:linear-gradient(90deg,#2f6fae,#1b9d8a)}
button:hover{filter:brightness(1.1)}
.err{color:#ff8a8a;font-size:12px;margin-top:12px;min-height:16px}
</style></head><body>
<div class="glass"><div class="logo"><div class="dot">◆</div><h1>Chronexus 医脉经纬</h1></div>
<div class="sub">知识增强 · 中西医协同 · 专病全周期管理（合成数据研究原型）</div>
<label>用户名</label><input id="u" value="demo" autocomplete="username">
<label>密码</label><input id="p" type="password" value="local-demo" autocomplete="current-password">
<div class="err" id="err"></div>
<button onclick="go()">登 录</button>
<p>仅限本机演示 · 合成数据 · 非临床诊断产品</p>
</div>
<script>
function go(){var u=document.getElementById('u').value,p=document.getElementById('p').value;
 document.getElementById('err').textContent='';fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({username:u,password:p})}).then(function(r){if(!r.ok){return r.json().then(function(j){throw new Error(j.error||'登录失败')})}
 location.href='/';}).catch(function(e){document.getElementById('err').textContent=e.message})}
document.getElementById('p').addEventListener('keydown',function(e){if(e.key==='Enter')go()});
</script></body></html>"""

HTML = """<!DOCTYPE html><html lang="zh-CN" data-theme="dark"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Chronexus 医脉经纬 · 中西医协同专病管理</title><style>
:root{
  --brand:#2563eb; --brand2:#1d4ed8; --brand3:#12b3a8;
  --ok:#16a34a; --ok-soft:#e8f7ef; --warn:#d97706; --warn-soft:#fdf2e3; --bad:#dc2626; --bad-soft:#fdecec;
  --rad:12px; --rad-s:8px;
}
[data-theme="dark"]{
  --bg:#0d1428; --panel:rgba(30,42,72,.78); --panel2:rgba(22,32,58,.72); --line:rgba(130,170,230,.16); --line2:rgba(130,170,230,.11);
  --text:#eef2fc; --text2:#aebdd8; --text3:#7d8cad;
  --surface:#1a2745; --soft:rgba(33,48,82,.55); --soft2:#1c2b4d;
  --brand-soft:rgba(37,99,235,.16); --brand-line:rgba(37,99,235,.4);
  --ok-soft:rgba(34,197,94,.14); --warn-soft:rgba(245,158,11,.15); --bad-soft:rgba(239,68,68,.15);
  --ink:#0d1428; --ink2:#182A4A; --side:rgba(13,22,42,.92); --side-hover:rgba(40,64,110,.55);
  --side-text:#b3c2dc; --side-hi:#1e3560;
  --shadow:0 3px 12px rgba(0,0,0,.45); --shadow-lg:0 16px 48px rgba(0,0,0,.6);
  --glass:rgba(30,42,72,.66); --glass-brd:rgba(130,170,230,.2);
  --blur:18px;
}
[data-theme="light"]{
  --bg:#eef2fb; --panel:rgba(255,255,255,.82); --panel2:rgba(248,251,255,.9); --line:#dfe7f3; --line2:#eaeff8;
  --text:#1b2740; --text2:#5b6b86; --text3:#8896ad;
  --surface:#ffffff; --soft:#eef3fb; --soft2:#f5f8fd;
  --brand-soft:#e8f0ff; --brand-line:#c9d9ff;
  --ok-soft:#e7f7ee; --warn-soft:#fdf3e2; --bad-soft:#fdecec;
  --ink:#16213a; --ink2:#eef3fb; --side:#12233f; --side-hover:#1b3357;
  --side-text:#c6d3e8; --side-hi:#1b3357;
  --shadow:0 2px 8px rgba(30,45,80,.06); --shadow-lg:0 12px 34px rgba(30,45,80,.14);
  --glass:rgba(255,255,255,.75); --glass-brd:rgba(30,45,80,.06); --blur:16px;
}
*{box-sizing:border-box;margin:0;padding:0}
input,button,select,textarea,th,td{font-family:inherit}
html,body{height:100%;overflow-x:hidden}
body{font-family:"Segoe UI","Microsoft YaHei","PingFang SC","Hiragino Sans GB","Noto Sans CJK SC",system-ui,-apple-system,sans-serif;color:var(--text);font-size:14px;line-height:1.6;-webkit-font-smoothing:antialiased;-moz-osx-font-smoothing:grayscale;background:
 radial-gradient(1100px 640px at 20% -6%,color-mix(in srgb,var(--brand) 18%,transparent),transparent 60%),
 radial-gradient(900px 560px at 96% 106%,color-mix(in srgb,var(--brand) 12%,transparent),transparent 55%),
 var(--bg)}
a{color:var(--brand);text-decoration:none}
.app{display:flex;min-height:100vh;
 background:radial-gradient(1100px 640px at 12% -8%,color-mix(in srgb,var(--brand) 26%,transparent),transparent 62%),
 radial-gradient(1000px 620px at 104% 12%,color-mix(in srgb,var(--brand) 18%,transparent),transparent 58%),
 linear-gradient(180deg,var(--bg),color-mix(in srgb,var(--brand) 6%,var(--bg)))}
/* ---- 侧边栏 ---- */
.side{width:200px;background:var(--side);backdrop-filter:blur(var(--blur,16px));border-right:1px solid var(--line);color:var(--side-text,#c7d3e6);flex:none;display:flex;flex-direction:column;transition:width .22s ease-out;position:sticky;top:0;height:100vh}
/* 折叠态 */
.app.collapsed .side{width:66px}
.app.collapsed .side .brand b,.app.collapsed .side .brand small,.app.collapsed .side .caption{display:none}
.app.collapsed .side .brand{padding:14px 0!important;display:flex!important;justify-content:center!important;width:100%!important;gap:0!important}
.app.collapsed .side .logo{margin:0 auto;flex:none}
.app.collapsed .side .collapse-btn{display:none}
.app.collapsed .side .logo{cursor:pointer}
.app.collapsed .side .nav{justify-content:center;padding:10px 0}
.app.collapsed .side .nav .lbl,.app.collapsed .side .nav .arr{display:none}
.app.collapsed .side .nav .ic{opacity:.9}
.app.collapsed .side .sub{max-height:0!important}
/* 折叠时 tooltip */
.side .nav .tip{position:absolute;left:calc(100% + 10px);top:50%;transform:translateY(-50%);background:var(--panel);border:1px solid var(--line);color:var(--text);font-size:11.5px;padding:5px 9px;border-radius:6px;white-space:nowrap;opacity:0;visibility:hidden;transition:.15s;z-index:50;box-shadow:var(--shadow)}
.app.collapsed .side .nav:hover .tip{opacity:1;visibility:visible}
.side .brand{display:flex;align-items:center;gap:10px;padding:16px 12px;border-bottom:1px solid rgba(255,255,255,.08)}
.side .logo{width:38px;height:38px;border-radius:10px;background:#fff;display:flex;align-items:center;justify-content:center;flex:none;box-shadow:0 2px 8px rgba(0,0,0,.25);overflow:hidden}
.side .logo img{width:28px;height:28px;object-fit:contain}
.side .brand .bt{min-width:0;flex:1;overflow:hidden}
.side .brand .bt b{font-size:17px;color:#fff;display:block;line-height:1.1;white-space:nowrap;font-weight:700}
.side .brand .bt small{font-size:11px;color:#8ba0bf;display:block;white-space:nowrap;letter-spacing:.02em;margin-top:3px}
.foot .collapse-btn{margin-left:auto;width:auto;padding:6px 12px;border:0;background:transparent;color:#8ba0bf;display:flex;align-items:center;gap:6px;border-radius:7px;cursor:pointer;font-size:11px;transition:.16s ease-out}
.foot .collapse-btn:hover{background:rgba(255,255,255,.1);color:#fff}
.foot .collapse-btn .cl{font-size:11px;color:#8ba0bf}
.app.collapsed .foot .collapse-btn .cl{display:none}
.app.collapsed .foot .collapse-btn{transform:rotate(180deg);padding:6px 8px}
.side .scroll{flex:1;overflow-y:auto;overflow-x:hidden;padding:12px 12px 20px}
.app.collapsed .side .scroll{padding:8px 0}
.side .caption{font-size:11px;color:#6f83a3;text-transform:uppercase;letter-spacing:.06em;padding:14px 12px 6px}
.side .nav{display:flex;align-items:center;gap:11px;padding:10px 12px;border-radius:9px;color:#c7d3e6;cursor:pointer;font-size:13.5px;margin:2px 0;position:relative}
.side .nav:hover{background:var(--side-hover);color:#fff;transform:translateX(2px)}
.side .nav.on{background:linear-gradient(90deg,#2563eb,#1d64b8);color:#fff;box-shadow:0 4px 10px rgba(37,99,235,.35)}
.side .nav.on::before{content:"";position:absolute;left:0;top:8px;bottom:8px;width:3px;background:#fff;border-radius:0 3px 3px 0;opacity:.9}
.side .nav{transition:background .18s ease-out,color .18s ease-out,transform .18s ease-out}
.side .nav .ic{width:18px;flex:none;display:flex;justify-content:center}
.side .nav .arr{margin-left:auto;font-size:10px;color:#7f93b1;transition:transform .2s}
.side .nav.open .arr{transform:rotate(90deg)}
.side .sub{overflow:hidden;max-height:0;transition:max-height .25s ease}
.side .sub.open{max-height:400px}
.side .sub .nav{padding-left:34px;font-size:13px}
.side .foot{padding:10px 12px;border-top:1px solid rgba(255,255,255,.08);font-size:11px;color:#7f93b1;display:flex;align-items:center;gap:7px}
.side .foot .lbl{white-space:nowrap;overflow:hidden}
.side .foot .dot{width:8px;height:8px;border-radius:50%;background:#22c55e;box-shadow:0 0 0 3px rgba(34,197,94,.25)}
/* ---- 主区 ---- */
.main{flex:1;min-width:0;display:flex;flex-direction:column}
.topbar{height:60px;background:var(--glass);backdrop-filter:blur(10px);border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;padding:0 24px;position:sticky;top:0;z-index:20}
.topbar .left{display:flex;align-items:center;gap:12px}
.topbar h1{font-size:17px;font-weight:700;color:var(--text)}
.topbar .crumb{font-size:12.5px;color:var(--text3)}
.topbar .right{display:flex;align-items:center;gap:14px}
.topbar .btn-mini{display:flex;align-items:center;gap:6px;padding:7px 12px;border:1px solid var(--line);border-radius:9px;background:var(--soft);color:var(--text2);font-size:12.5px;cursor:pointer}
.topbar .btn-mini.icon{position:relative;padding:7px 9px}
.topbar .btn-mini.icon:hover{border-color:var(--brand);color:var(--brand)}
.topbar .dot-badge{position:absolute;top:-4px;right:-4px;background:var(--bad);color:#fff;font-size:9px;min-width:15px;height:15px;border-radius:99px;display:flex;align-items:center;justify-content:center;padding:0 3px}
.topbar .search{display:flex;align-items:center;gap:6px;background:var(--soft);border:1px solid var(--line);border-radius:9px;padding:6px 10px;color:var(--text3)}
.topbar .search input{border:none;background:transparent;outline:none;padding:0;font-size:12.5px;color:var(--text);width:180px}
.topbar .avatar{position:relative;display:flex;align-items:center;gap:5px;padding:5px 8px;border:1px solid var(--line);border-radius:99px;cursor:pointer;background:var(--soft)}
.topbar .avatar .nm{width:22px;height:22px;border-radius:50%;background:var(--brand);color:#fff;display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:700}
.topbar .user-menu{position:absolute;top:calc(100% + 8px);right:0;background:var(--panel);border:1px solid var(--line);border-radius:10px;box-shadow:var(--shadow-lg);min-width:140px;padding:6px;opacity:0;visibility:hidden;transform:translateY(-6px);transition:.15s;z-index:40}
.topbar .avatar.open .user-menu{opacity:1;visibility:visible;transform:none}
.topbar .user-menu a{display:block;padding:8px 12px;border-radius:7px;color:var(--text2);font-size:13px}
.topbar .user-menu a:hover{background:var(--soft);color:var(--brand)}
.bell-wrap{position:relative;display:inline-block}
.notif-menu{position:absolute;top:calc(100% + 8px);right:-10px;width:340px;background:var(--panel);border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow-lg);opacity:0;visibility:hidden;transform:translateY(-6px);transition:.15s;z-index:45;overflow:hidden}
.set-menu{position:absolute;top:calc(100% + 8px);right:-10px;width:300px;background:var(--panel);border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow-lg);opacity:0;visibility:hidden;transform:translateY(-6px);transition:.15s;z-index:46;overflow:hidden}
.set-menu.open{opacity:1;visibility:visible;transform:none}
.set-menu .nm-head{display:flex;align-items:center;justify-content:space-between;padding:12px 14px;border-bottom:1px solid var(--line2);font-weight:700;color:var(--text)}
.set-body{padding:12px 14px;max-height:340px;overflow:auto}
.set-row{display:flex;align-items:center;justify-content:space-between;padding:9px 0;border-bottom:1px solid var(--line2)}
.set-row .lbl{font-size:13px;color:var(--text2)}
.set-row .sw{width:38px;height:20px;border-radius:10px;background:var(--line2);position:relative;cursor:pointer;transition:.2s}
.set-row .sw::after{content:"";position:absolute;top:2px;left:2px;width:16px;height:16px;border-radius:50%;background:#fff;transition:.2s}
.set-row .sw.on{background:var(--brand)}
.set-row .sw.on::after{left:20px}
.set-color{display:flex;gap:8px;margin:8px 0}
.set-color .c{width:24px;height:24px;border-radius:7px;cursor:pointer;border:2px solid transparent}
.set-color .c.on{border-color:#fff;box-shadow:0 0 0 2px var(--brand)}
.notif-menu.open{opacity:1;visibility:visible;transform:none}
.notif-menu .nm-head{display:flex;align-items:center;justify-content:space-between;padding:12px 14px;border-bottom:1px solid var(--line2);font-weight:700;color:var(--text)}
.notif-menu .nm-list{max-height:320px;overflow:auto}
.nm-item{display:flex;align-items:flex-start;gap:10px;padding:11px 14px;border-bottom:1px solid var(--line2);cursor:pointer}
.nm-item:hover{background:var(--soft)}
.nm-ic{width:30px;height:30px;border-radius:8px;display:flex;align-items:center;justify-content:center;font-size:15px;flex:none}
.nm-ic.lv-bad{background:var(--bad-soft)}.nm-ic.lv-warn{background:var(--warn-soft)}
.nm-t{font-size:12.5px;font-weight:600;color:var(--text)}
.nm-x{font-size:11.5px;color:var(--text2);margin-top:2px}
.nm-time{font-size:11px;color:var(--text3);flex:none}
.nm-empty{padding:24px;text-align:center;color:var(--text3);font-size:12.5px}
.notif-menu .nm-foot{padding:10px 14px;text-align:center;font-size:12.5px;color:var(--brand);cursor:pointer;border-top:1px solid var(--line2)}
.notif-menu .nm-foot:hover{background:var(--soft)}
.content{padding:22px 24px 40px;max-width:1520px;width:100%;margin:0 auto}
#v{animation:pegIn .35s ease}
@keyframes pegIn{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.card{transition:box-shadow .2s ease,transform .2s ease,border-color .2s ease}
.card:hover{box-shadow:var(--shadow-lg);transform:translateY(-2px)}
.btn,.btn-mini,.tab,.pill,.chip{transition:all .15s ease}
.btn:active{transform:scale(.97)}
/* ---- 卡片/网格 ---- */
.grid{display:grid;gap:16px}
.g-kpi{grid-template-columns:repeat(auto-fit,minmax(160px,1fr));margin-bottom:18px;gap:12px}
.g2{grid-template-columns:1fr 1fr}
.g3{grid-template-columns:repeat(3,1fr)}
.g4{grid-template-columns:repeat(4,1fr)}
@media(max-width:960px){.g2,.g3,.g4{grid-template-columns:1fr}}
@media(max-width:900px){
 .side{width:66px}
 .side .brand b,.side .brand small,.side .caption,.side .nav .lab,.side .nav .arr,.side .foot span{display:none}
 .side .nav{justify-content:center;padding:11px}
 .side .brand{padding:16px 10px;justify-content:center}
 .side .sub .nav{padding-left:11px}
 .side .nav .ic{margin:0}
 #v .grid g-kpi{min-width:120px}
}
@media(max-width:640px){
 .app{flex-direction:column}
 .side{width:100%;height:auto;position:static;flex-direction:row;overflow-x:auto;align-items:center}
 .side .scroll{display:flex;flex-direction:row;padding:8px;gap:4px}
 .side .caption,.side .brand{display:none}
 .side .nav{white-space:nowrap;flex-shrink:0;min-width:100px;gap:8px}
 .side .sub{display:none}
 .side .sub.open{display:flex;flex-wrap:wrap}
 .side .scroll{flex-wrap:wrap;overflow-x:visible}
 .side .foot{display:none}
 .main{min-width:0;width:100%}
 .content{padding:14px 12px 30px}
 .topbar{padding:10px 12px;height:auto;flex-wrap:wrap;gap:10px}
 .topbar .left,.topbar .right{width:100%;min-width:0}
 .topbar .left{justify-content:space-between}
 .topbar .crumb{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
 .topbar .right{flex-wrap:wrap;gap:8px}
 .topbar .search{flex:1;min-width:160px}
 .topbar .search input{width:100%}
 .table-wrap{overflow-x:auto}
}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--rad);box-shadow:var(--shadow);overflow:hidden;backdrop-filter:blur(var(--blur,14px))}
[data-theme="dark"] .card{background:linear-gradient(160deg,rgba(22,34,60,.72),rgba(14,22,42,.55));border-color:rgba(120,160,220,.16)}
.card .hd{display:flex;align-items:center;justify-content:space-between;padding:14px 18px;border-bottom:1px solid var(--line2)}
.card .hd h3{font-size:14.5px;font-weight:700;color:var(--text);display:flex;align-items:center;gap:8px}
.card .hd .tag{font-size:11px;color:var(--brand);background:var(--brand-soft);padding:3px 9px;border-radius:99px;font-weight:600}
.card .hd .muted{font-size:12px;color:var(--text3);margin-left:auto}
.card .bd{padding:16px 18px}
/* KPI */
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 14px 12px;box-shadow:var(--shadow);position:relative;overflow:hidden;display:flex;flex-direction:column}
.kpi .row{display:flex;align-items:center;justify-content:space-between;gap:8px}
.kpi .k{font-size:12px;color:var(--text2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1;min-width:0}
.kpi .v{font-size:26px;font-weight:800;color:var(--text);letter-spacing:-.02em;line-height:1.1;margin-top:2px}
.kpi .unit{font-size:12px;color:var(--text3);font-weight:600;margin-left:2px}
.kpi .ic{width:30px;height:30px;border-radius:8px;display:flex;align-items:center;justify-content:center;color:#fff;flex:none}
.kpi .sub{font-size:11px;color:var(--text3);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpi .bar{height:4px;border-radius:2px;background:var(--line2);margin-top:10px;overflow:hidden}
.kpi .bar i{display:block;height:100%;border-radius:2px}
/* BI 数据大屏：紧凑渐变指标卡（替代大白条） */
.bi-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px}
/* 工作台首页 */
.home-head .home-title{font-size:19px;font-weight:700;color:var(--text)}
.hero{position:relative;border-radius:16px;overflow:hidden;min-height:340px;display:flex;flex-direction:column;justify-content:center;border:1px solid var(--line);background:var(--panel)}
.hero .slide{position:absolute;inset:0;display:flex;align-items:center;gap:32px;padding:48px 56px;opacity:0;transition:opacity .5s ease;pointer-events:none}
.hero .slide.on{opacity:1;pointer-events:auto}
.hero .slide .txt{flex:1;min-width:0}
.hero .slide h2{font-size:34px;font-weight:800;color:#fff;margin:0 0 12px;line-height:1.2;text-shadow:0 2px 10px rgba(0,0,0,.35);letter-spacing:-.01em}
.hero .slide p{font-size:15px;color:rgba(255,255,255,.94);max-width:720px;line-height:1.8;margin:0}
.hero .slide .btn{margin-top:26px;width:auto;padding:12px 28px;font-size:14px;font-weight:650}
.hero .art{flex:0 0 40%;max-width:440px;opacity:.95;pointer-events:none;display:flex;align-items:center;justify-content:center}
.hero .art svg{width:100%;height:auto;max-height:230px}
.hero .art .pulse{stroke:rgba(255,255,255,.9);stroke-width:3;fill:none;filter:drop-shadow(0 0 8px rgba(255,255,255,.35))}
.hero .art .dot{fill:rgba(255,255,255,.85)}
.hero .dots{position:absolute;bottom:20px;right:32px;display:flex;gap:7px;z-index:3}
.hero .dots i{width:9px;height:9px;border-radius:50%;background:rgba(255,255,255,.45);cursor:pointer;transition:.2s}
.hero .dots i.on{background:#fff;width:24px;border-radius:6px}
.hero .arr-h{position:absolute;top:50%;transform:translateY(-50%);width:40px;height:40px;border-radius:50%;background:rgba(0,0,0,.32);color:#fff;display:flex;align-items:center;justify-content:center;cursor:pointer;font-size:18px;z-index:3;opacity:0;transition:.2s}
.hero:hover .arr-h{opacity:1}
.hero .arr-h:hover{background:rgba(0,0,0,.55)}
.hero .prev{left:16px}.hero .next{right:16px}
.quick-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}
.quick{display:flex;flex-direction:column;align-items:flex-start;gap:6px;padding:14px 16px;border:1px solid var(--line);border-radius:11px;background:var(--panel);cursor:pointer;text-align:left;transition:.18s ease-out}
.quick:hover{border-color:var(--accent);background:var(--soft)}
.quick .q-ic{width:38px;height:38px;border-radius:9px;background:var(--brand-soft);color:var(--accent);display:flex;align-items:center;justify-content:center;margin-bottom:2px}
.quick .q-ic svg{width:20px;height:20px}
.quick .q-t{font-size:14px;font-weight:650;color:var(--text)}
.quick .q-d{font-size:11.5px;color:var(--text3)}
@media(max-width:1100px){.bi-grid{grid-template-columns:repeat(auto-fill,minmax(130px,1fr))}}
.bi{position:relative;border-radius:14px;padding:14px 16px 12px;color:#fff;overflow:hidden;box-shadow:var(--shadow);min-height:104px;display:flex;flex-direction:column;justify-content:space-between}
.bi::after{content:"";position:absolute;right:-26px;top:-26px;width:90px;height:90px;border-radius:50%;background:rgba(255,255,255,.14);filter:blur(6px)}
.bi .t{font-size:12px;font-weight:600;opacity:.9;display:flex;align-items:center;gap:6px;color:#fff}
.bi .t svg{opacity:.9}
.bi .n{font-size:28px;font-weight:800;letter-spacing:-.02em;line-height:1.05;font-variant-numeric:tabular-nums}
.bi .u{font-size:11px;font-weight:600;opacity:.85;margin-left:2px}
.bi .s{font-size:11px;opacity:.8;margin-top:2px}
.bi .sp{height:3px;border-radius:2px;background:rgba(255,255,255,.25);margin-top:9px;overflow:hidden}
.bi .sp i{display:block;height:100%;border-radius:2px;background:#fff}
/* 图表卡标题下加副说明 */
.chart-hd .sub{margin-left:8px;font-size:11px;color:var(--text3)}
/* 知识图谱交互 */
.kg-node{transition:opacity .18s ease}
.kg-node text{font-family:"Microsoft YaHei",sans-serif;font-weight:700;text-shadow:0 1px 3px rgba(0,0,0,.5);paint-order:stroke;stroke:#0b1220;stroke-width:2px;stroke-linejoin:round}
.kg-anim{opacity:0;animation:kgIn .35s ease forwards}
@keyframes kgIn{from{opacity:0;transform:scale(.6)}to{opacity:1;transform:scale(1)}}
.kg-node:hover circle{fill-opacity:.85}
/* 表格 */
.table-wrap{overflow:auto}
table{width:100%;border-collapse:collapse;font-size:13px}
th{color:var(--text2);font-weight:600;text-align:left;padding:10px 12px;background:var(--panel2);border-bottom:1px solid var(--line);white-space:nowrap;font-size:12px}
td{padding:11px 12px;border-bottom:1px solid var(--line2);color:var(--text);vertical-align:middle}
tbody tr:hover{background:var(--panel2)}
tbody tr:last-child td{border-bottom:none}
.t-blank{text-align:center;color:var(--text3);padding:24px}
/* 徽章 */
.badge{display:inline-flex;align-items:center;gap:4px;padding:3px 10px;border-radius:99px;font-size:11.5px;font-weight:600;line-height:1.4}
.b-ok{background:var(--ok-soft);color:var(--ok)}
.b-warn{background:var(--warn-soft);color:var(--warn)}
.b-bad{background:var(--bad-soft);color:var(--bad)}
.b-brand{background:var(--brand-soft);color:var(--brand)}
.b-gray{background:#eef1f6;color:var(--text2)}
/* 筛选/表单 */
.filters{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;margin-bottom:16px}
.filters .f{display:flex;flex-direction:column;gap:5px}
.filters label{font-size:12px;color:var(--text2)}
input,select,textarea{border:1px solid var(--line);border-radius:8px;padding:8px 11px;font-size:13px;background:var(--soft);color:var(--text);outline:none;transition:border-color .15s,box-shadow .15s}
input:focus,select:focus,textarea:focus{border-color:var(--brand);box-shadow:0 0 0 3px rgba(37,99,235,.12)}
button{font-family:inherit;cursor:pointer}
.btn{display:inline-flex;align-items:center;gap:6px;padding:9px 16px;border:none;border-radius:9px;background:var(--brand);color:#fff;font-size:13px;font-weight:600;transition:.15s}
.btn:hover{background:var(--brand2)}
.btn.ghost{background:var(--soft);border:1px solid var(--line);color:var(--text2)}
.btn.ghost:hover{border-color:var(--brand);color:var(--brand)}
.btn.sm{padding:6px 11px;font-size:12px;border-radius:7px}
.btn.ok{background:var(--ok)}.btn.warn{background:var(--warn)}
/* 提示 */
.alert{border-radius:10px;padding:12px 14px;font-size:13px;margin-bottom:14px;display:flex;gap:10px;align-items:flex-start;border:1px solid}
.alert i{flex:none;margin-top:1px}
.a-info{background:var(--brand-soft);border-color:var(--brand-line);color:var(--brand)}
.a-warn{background:var(--warn-soft);border-color:var(--warn);color:var(--warn)}
.a-ok{background:var(--ok-soft);border-color:var(--ok);color:var(--ok)}
.a-bad{background:var(--bad-soft);border-color:var(--bad);color:var(--bad)}
/* tab */
.tabs{display:flex;gap:3px;background:var(--soft);padding:4px;border-radius:10px;display:inline-flex;margin-bottom:16px}
.tab{padding:7px 15px;border-radius:7px;font-size:13px;color:var(--text2);cursor:pointer;font-weight:600}
.tab.on{background:var(--panel);color:var(--brand);box-shadow:var(--shadow)}
/* stat / md */
.stat{padding:5px 0;color:var(--text2);font-size:13px}
.md{font-size:13.5px;color:var(--text);line-height:1.8}
.md b{color:var(--text)}
.pill{display:inline-flex;align-items:center;gap:5px;padding:5px 11px;background:var(--soft);border:1px solid var(--line2);border-radius:99px;font-size:12px;color:var(--text2);margin:3px}
.pill.on{background:var(--brand-soft);border-color:var(--brand-line);color:var(--brand)}
.pill.g{background:var(--ok-soft);border-color:#c4e7d3;color:var(--ok)}
svg{display:block}
.chart{width:100%;height:auto;overflow:hidden;display:block}
/* 图表布局：撑满卡片、统一高度 */
.donut-wrap{display:flex;align-items:center;gap:16px;min-height:180px;width:100%}
.donut-wrap .chart{width:min(48%,220px);flex:none;height:auto}
.donut-legend{flex:1;font-size:12.5px;color:var(--text2)}
.donut-legend .lg-row{display:flex;align-items:center;gap:7px;margin:7px 0}
.donut-legend .lg-row b{margin-left:auto;color:var(--text)}
.g2 > .card{display:flex;flex-direction:column}
.g2 > .card .bd{flex:1;display:flex;flex-direction:column;justify-content:center}
#kgsvg{overflow:hidden;border-radius:0 0 12px 12px}
.donutSeg{transform-origin:center;transform-box:fill-box;animation:segIn .6s ease backwards;transition:transform .18s ease-out,filter .18s ease-out}
.donutSeg:hover{transform:scale(1.06);filter:brightness(1.12);cursor:pointer}
@keyframes segIn{from{opacity:0;transform:scale(.4) rotate(-30deg)}to{opacity:1;transform:none}}
.barRect{transform-origin:left center;animation:barGrow .6s ease backwards}
.barRect:hover{filter:brightness(1.1)}
.lpt{cursor:pointer}
.lpt:hover circle:last-child{transform:scale(1.6);transform-origin:center;transform-box:fill-box;transition:.15s}
/* KPI 卡 hover + 点击展开 */
.kpi,.bi{transition:transform .18s ease-out,box-shadow .18s ease-out}
.kpi:hover,.bi:hover{transform:translateY(-3px);box-shadow:0 8px 24px rgba(0,0,0,.18)}
/* 数据详情弹窗 */
.m-overlay{position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:90;display:flex;align-items:center;justify-content:center;opacity:0;visibility:hidden;transition:.18s}
.m-overlay.on{opacity:1;visibility:visible}
.m-card{background:var(--panel);border:1px solid var(--line);border-radius:14px;box-shadow:var(--shadow-lg);padding:20px 24px;max-width:560px;width:90%;transform:translateY(8px);transition:.18s}
.m-overlay.on .m-card{transform:none}
.m-card .m-h{display:flex;align-items:center;gap:10px;margin-bottom:12px}
.m-card .m-h .pill{background:var(--brand-soft);color:var(--brand)}
.m-card .m-x{margin-left:auto;border:0;background:transparent;color:var(--text3);width:26px;height:26px;border-radius:6px;cursor:pointer;font-size:16px}
.m-card .m-x:hover{background:var(--soft);color:var(--text)}
@keyframes barGrow{from{transform:scaleX(0)}to{transform:scaleX(1)}}
.chart text{transition:fill .2s}
.muted{color:var(--text3);font-size:12px}
.divider{height:1px;background:var(--line2);margin:14px 0}
.loading{padding:20px;text-align:center;color:var(--text3)}
.spinner{display:inline-block;width:16px;height:16px;border:2px solid var(--brand-line);border-top-color:var(--brand);border-radius:50%;animation:spin .7s linear infinite;vertical-align:-3px;margin-right:6px}
@keyframes spin{to{transform:rotate(360deg)}}
.empty{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;padding:32px 16px;color:var(--text3);text-align:center}
.empty .ei{font-size:34px;line-height:1}
.empty .et{font-size:13px;font-weight:600;color:var(--text2)}
.empty .ed{font-size:12px}
.box{background:var(--soft);border:1px solid var(--line2);border-radius:10px;padding:12px}
.timeline{position:relative;padding-left:26px}
.timeline:before{content:'';position:absolute;left:9px;top:4px;bottom:4px;width:2px;background:linear-gradient(180deg,var(--brand),var(--brand3))}
.tl-item{position:relative;padding-bottom:16px}
.tl-item:last-child{padding-bottom:0}
.tl-dot{position:absolute;left:-26px;top:3px;width:14px;height:14px;border-radius:50%;background:var(--brand);border:3px solid var(--panel);box-shadow:0 0 0 2px var(--brand-line)}
.tl-dot.high{background:var(--bad)}
.tl-date{font-size:12px;font-weight:700;color:var(--text)}
.tl-tags{display:flex;flex-wrap:wrap;gap:6px;margin-top:4px}
.tl-num{font-size:11.5px;color:var(--text2);margin-top:4px}
.tl-num b{color:var(--text)}
/* AI 面板 */
.ai{background:linear-gradient(135deg,#0f2038,#12395b);color:#dbe7f5;border:none}
.ai .hd h3{color:#fff}.ai .hd{background:transparent;border-bottom:1px solid rgba(255,255,255,.1)}
.ai .ai-item{border-left:3px solid;padding:10px 12px;border-radius:8px;background:rgba(255,255,255,.05);margin-bottom:10px}
.ai .ai-item .t{font-weight:700;color:#fff;display:flex;align-items:center;gap:8px;font-size:13.5px}
.ai .ai-item .x{font-size:12.5px;color:#c8d7ea;margin-top:4px}
.ai .ai-item .y{font-size:12px;color:#8fa8c8;margin-top:3px}
.box.ai-item{border-left-width:3px;background:var(--soft)}
.box.ai-item .t{color:var(--text)}
.box.ai-item .x{color:var(--text2)}
.lv-高{border-color:#f87171}.lv-中{border-color:#fbbf24}.lv-低{border-color:#34d399}
.avatar-b{width:20px;height:20px;border-radius:50%;background:#2563eb;color:#fff;font-size:10px;display:inline-flex;align-items:center;justify-content:center}
.toolbar{display:flex;gap:10px;align-items:center}
</style></head><body><div class="app">
<aside class="side">
  <div class="brand"><div class="logo" onclick="toggleSide()" title="折叠/展开">◆</div><div class="bt"><b>医脉经纬</b><small>Chronexus</small></div></div>
  <div class="scroll">
    <div class="caption">WORKSPACE</div>
    <span class="nav on" data-nav="dash"><span class="ic"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 10l9-7 9 7v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><rect x="9" y="14" width="6" height="6"/></svg></span>平台首页</span>
    <span class="nav" data-nav="opdash"><span class="ic"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></svg></span>运营总览</span>
    <div class="caption">CARE DELIVERY</div>
    <span class="nav group" data-group="clin"><span class="ic"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 21S3 15 3 8a4 4 0 0 1 7-2.6A4 4 0 0 1 17 5a4 4 0 0 1 4 4c0 7-9 12-9 12z"/></svg></span>临床管理<span class="arr">▶</span></span>
    <div class="sub" id="sub-clin">
      <span class="nav" data-nav="patient" data-parent="clin"><span class="ic"></span>患者中心</span>
      <span class="nav" data-nav="special" data-parent="clin"><span class="ic"></span>专病管理</span>
      <span class="nav" data-nav="care" data-parent="clin"><span class="ic"></span>用药与干预</span>
      <span class="nav" data-nav="followup" data-parent="clin"><span class="ic"></span>随访任务</span>
      <span class="nav" data-nav="record" data-parent="clin"><span class="ic"></span>病历工作台</span>
    </div>
    <span class="nav group" data-group="eng"><span class="ic"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3l1.5 4.5L18 9l-4.5 1.5L12 15l-1.5-4.5L6 9l4.5-1.5z"/><path d="M18 15l1 3 3 1-3 1-1 3-1-3-3-1 3-1z"/></svg></span>智能引擎<span class="arr">▶</span></span>
    <div class="sub" id="sub-eng">
      <span class="nav" data-nav="kask" data-parent="eng"><span class="ic"></span>知识问答</span>
      <span class="nav" data-nav="sypred" data-parent="eng"><span class="ic"></span>证型预测</span>
      <span class="nav" data-nav="kgraph" data-parent="eng"><span class="ic"></span>双知识图谱</span>
      <span class="nav" data-nav="kcase" data-parent="eng"><span class="ic"></span>辅助写病历</span>
      <span class="nav" data-nav="algo" data-parent="eng"><span class="ic"></span>模型依据</span>
    </div>
    <div class="caption">RESEARCH</div>
    <span class="nav group" data-group="res"><span class="ic"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><path d="M5 4h14M7 4v7a5 5 0 0 0 10 0V4"/><path d="M12 16v4M8 20h8"/></svg></span>研究支持<span class="arr">▶</span></span>
    <div class="sub" id="sub-res">
      <span class="nav" data-nav="research" data-parent="res"><span class="ic"></span>科研统计</span>
      <span class="nav" data-nav="question" data-parent="res"><span class="ic"></span>问卷管理</span>
      <span class="nav" data-nav="doctor" data-parent="res"><span class="ic"></span>专家资源</span>
      <span class="nav" data-nav="quality" data-parent="res"><span class="ic"></span>数据治理</span>
      <span class="nav" data-nav="dish" data-parent="res"><span class="ic"></span>营养资源</span>
    </div>
  </div>
  <div class="foot"><button class="collapse-btn" onclick="toggleSide()" title="折叠/展开"><svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 6h16M4 12h10M4 18h10"/></svg><span class="cl">折叠</span></button></div>
</aside>
<main class="main">
  <div class="topbar">
    <div class="left"><h1 id="title">研究工作台</h1><span class="crumb" id="crumb"></span></div>
    <div class="right">
      <div class="search"><svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="M16 16l4 4"/></svg><input id="gsearch" placeholder="搜索患者 / 病种 / 知识…" onkeydown="if(event.key==='Enter')gsearch()"></div>
      <button class="btn-mini" onclick="toggleTheme()"><svg id="themeIc" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3a9 9 0 1 0 9 9c0-2-4 3-9-3-2-2-2-4-2-6z"/></svg><span id="themeTxt">暗色</span></button>
      <div class="bell-wrap"><button class="btn-mini icon" onclick="toggleNotif(event)"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 8 3 8H3s3-1 3-8"/><path d="M10.3 21a2 2 0 0 0 3.4 0"/></svg><span class="dot-badge" id="notifBadge">0</span></button>
      <div class="notif-menu" id="notifMenu"><div class="nm-head">通知中心<button class="btn sm ghost" onclick="markAllRead()">全部已读</button></div><div class="nm-list" id="notifList"></div><div class="nm-foot" onclick="P.care()">查看待干预清单 →</div></div></div>
      <button class="btn-mini icon" onclick="toggleSettings(event)"><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19 12a7 7 0 0 0-.1-1.2l2-1.5-2-3.4-2.4 1a7 7 0 0 0-2-1.2L14 3.5h-4L9.5 5.7a7 7 0 0 0-2 1.2l-2.4-1-2 3.4 2 1.5A7 7 0 0 0 5 12c0 .4 0 .8.1 1.2l-2 1.5 2 3.4 2.4-1a7 7 0 0 0 2 1.2l.5 2.2h4l.5-2.2a7 7 0 0 0 2-1.2l2.4 1 2-3.4-2-1.5c.1-.4.1-.8.1-1.2z"/></svg></button>
      <div class="avatar" onclick="showUser(this)" tabindex="0">测<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 9l6 6 6-6"/></svg><div class="user-menu" id="usermenu"><a onclick="P.dash()">控制台</a><a onclick="P.profile()">个人中心</a><a onclick="P.value()">项目价值</a><a onclick="openSettings()">主题设置</a><a onclick="location.href='/logout'">退出登录</a></div></div>
      <div class="set-menu" id="setMenu"><div class="nm-head">主题与布局设置<button class="btn sm ghost" onclick="saveSettings()">保存</button></div><div class="set-body" id="setBody"></div></div>
    </div>
  </div>
  <div class="content" id="v"></div>
</main></div>
<script src="/vendor/d3.min.js"></script>
<script>
const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[<>&"']/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;',"'":'&#39;'}[c]));
const el=id=>document.getElementById(id);
async function api(p,b){const o=b?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}:{};
 const controller=new AbortController();const timer=setTimeout(()=>controller.abort(),45000);
 try{const r=await fetch(p,{...o,signal:controller.signal});if(r.status===401){location.href='/login';throw new Error('登录已过期');}const j=await r.json();if(!j.ok)throw new Error(j.error||'请求失败');return j.result;}
 catch(e){if(e.name==='AbortError')throw new Error('请求超时，请稍后重试');throw e;}finally{clearTimeout(timer);}}
const badge=t=>({低风险:'<span class="badge b-ok">低风险</span>',边缘风险:'<span class="badge b-warn">边缘</span>',中风险:'<span class="badge b-warn">中</span>',高风险:'<span class="badge b-bad">高</span>',达标:'<span class="badge b-ok">达标</span>',未达标:'<span class="badge b-bad">未达标</span>'}[t]||`<span class="badge b-gray">${esc(t||'—')}</span>`);
// 主题切换
function applyTheme(t){document.documentElement.setAttribute('data-theme',t);try{localStorage.setItem('ymyz_theme',t);}catch(e){}
 const tn=el('themeTxt');if(tn)tn.textContent=t==='dark'?'暗色':'亮色';}
function toggleTheme(){const cur=document.documentElement.getAttribute('data-theme');applyTheme(cur==='dark'?'light':'dark');}
// Sidebar 折叠/展开
function toggleSide(){const app=document.querySelector('.app');if(!app)return;app.classList.toggle('collapsed');try{localStorage.setItem('ymyz_side',app.classList.contains('collapsed')?'1':'0');}catch(e){}}
(function(){try{if(localStorage.getItem('ymyz_side')==='1')document.querySelector('.app').classList.add('collapsed');}catch(e){}})();
// 侧边栏初始化：nav 文字规整为单个 .lbl，折叠 tooltip 用 .tip（幂等，无重复）
function sideSetup(){document.querySelectorAll('.side .scroll .nav').forEach(n=>{
 const ic=n.querySelector('.ic');const arr=n.querySelector('.arr');
 // 收集裸文本（含 .lbl/.tip 已有时取其内容）
 let text='';
 if(n.querySelector('.lbl')){text=n.querySelector('.lbl').textContent.trim();}
 else{Array.from(n.childNodes).forEach(c=>{if(c.nodeType===3)text+=c.textContent.trim();});}
 // 清空除 .ic/.arr 外的一切（防重复/残留）
 Array.from(n.childNodes).forEach(c=>{if(c!==ic&&c!==arr)c.parentNode.removeChild(c);});
 if(text){var lbl=document.createElement('span');lbl.className='lbl';lbl.textContent=text;if(arr)n.insertBefore(lbl,arr);else n.appendChild(lbl);}
 var tip=document.createElement('span');tip.className='tip';tip.textContent=text;n.appendChild(tip);
 n.setAttribute('title',text);
 });}
sideSetup();
function showUser(t){document.querySelectorAll('.avatar').forEach(a=>a.classList.remove('open'));t.classList.toggle('open');}
// 主题与布局设置
const ALLOWED={'TopNav':false,'Tags-Views':true,'固定Header':false,'显示Logo':true,'动态标题':false};
function renderSetBody(){const b=el('setBody');if(!b)return;const pal=['#2563eb','#0ea5e9','#8b5cf6','#16a34a','#f59e0b','#ef4444','#12b3a8'];
 const colors='<div class="set-row"><span class="lbl">主题颜色</span><div class="set-color">'+pal.map(c=>'<span class="c" style="background:'+c+'" data-c="'+c+'"></span>').join('')+'</div></div>';
 const rows=Object.keys(ALLOWED).map(k=>'<div class="set-row"><span class="lbl">'+esc(k)+'</span><span class="sw" data-k="'+esc(k)+'"></span></div>').join('');
 b.innerHTML='<div class="muted" style="font-size:11px;margin-bottom:6px">主题风格设置</div>'+colors+'<div class="muted" style="font-size:11px;margin:10px 0 4px">系统布局配置</div>'+rows
  +'<div style="margin-top:12px;display:flex;gap:10px"><button class="btn sm" onclick="saveSettings()">保存配置</button><button class="btn sm ghost" onclick="resetSettings()">重置配置</button></div>';
 // 应用已有状态
 document.querySelectorAll('.set-menu .sw').forEach(sw=>{sw.classList.toggle('on',!!st(sw.dataset.k));});
 document.querySelectorAll('.set-color .c').forEach(c=>{c.classList.toggle('on',c.dataset.c===(window._themeColor||'#2563eb'));});}
function st(k){let s={};try{s=JSON.parse(localStorage.getItem('ymyz_layout')||'{}');}catch(e){}(typeof ALLOWED[k]!=='undefined')&&(s[k]=s[k]!==undefined?s[k]:ALLOWED[k]);return s[k];}
function toggleSwitch(sw){const k=sw.dataset.k;let s={};try{s=JSON.parse(localStorage.getItem('ymyz_layout')||'{}');}catch(e){}s[k]=!st(k);localStorage.setItem('ymyz_layout',JSON.stringify(s));sw.classList.toggle('on');applyLayout();}
function applyLayout(){const tl=el('topbar');if(el('logoShow')&&st('显示Logo')){}const side=document.querySelector('.side');if(side)side.style.display=st('显示Logo')?'':'none';const main=document.querySelector('.main');if(main)main.style.marginLeft=st('显示Logo')?'':'0';}
function openSettings(){const m=el('setMenu');if(!m)return;m.classList.add('open');renderSetBody();}
function toggleSettings(e){e&&e.stopPropagation();const m=el('setMenu');if(!m)return;const open=m.classList.contains('open');document.querySelectorAll('.set-menu').forEach(x=>x.classList.remove('open'));document.querySelectorAll('.notif-menu').forEach(x=>x.classList.remove('open'));document.querySelectorAll('.avatar').forEach(a=>a.classList.remove('open'));if(!open){m.classList.add('open');renderSetBody();}}
function setThemeColor(c){window._themeColor=c;applyThemeColor(c);document.querySelectorAll('.set-color .c').forEach(x=>x.classList.toggle('on',x.dataset.c===c));}
function applyThemeColor(c){if(!c)return;document.documentElement.style.setProperty('--brand',c);}
function saveSettings(){const b=el('setBody');if(b)b.innerHTML='<div class="muted" style="padding:8px"><span class="spinner"></span> 已保存布局配置…</div>';setTimeout(()=>renderSetBody(),300);}
function resetSettings(){localStorage.removeItem('ymyz_layout');window._themeColor='#2563eb';applyThemeColor('#2563eb');renderSetBody();}
// 设置面板：委托点击（主题色 / 开关）
document.addEventListener('click',function(e){const c=e.target.closest('#setMenu .set-color .c');if(c&&typeof setThemeColor==='function'){setThemeColor(c.dataset.c);return;}
 const sw=e.target.closest('#setMenu .sw');if(sw&&typeof toggleSwitch==='function'){toggleSwitch(sw);return;}
 if(!e.target.closest('.set-menu')&&!e.target.closest('.btn-mini.icon'))document.querySelectorAll('.set-menu').forEach(x=>x.classList.remove('open'));});
// 通知中心：加载模拟通知
function toggleNotif(e){e&&e.stopPropagation();const m=el('notifMenu');if(!m)return;const open=m.classList.contains('open');document.querySelectorAll('.notif-menu').forEach(x=>x.classList.remove('open'));document.querySelectorAll('.avatar').forEach(a=>a.classList.remove('open'));if(!open){m.classList.add('open');loadNotif();}}
async function loadNotif(){const list=el('notifList');if(!list)return;try{const d=await api('/api/notifications');el('notifBadge').textContent=d.unread;
 list.innerHTML=d.items.length?d.items.map(n=>'<div class="nm-item" data-pid="'+esc(n.pid||'')+'" onclick="notifGo(this)"><span class="nm-ic lv-'+n.level+'">'+n.i+'</span><div><div class="nm-t">'+esc(n.title)+'</div><div class="nm-x">'+esc(n.text)+'</div></div><span class="nm-time">'+esc(n.time||'')+'</span></div>').join(''):'<div class="nm-empty">暂无通知</div>';}catch(e){list.innerHTML='<div class="nm-empty">加载失败</div>';}}
async function notifGo(row){const pid=row.getAttribute('data-pid');if(pid){location.href='/api/export?pid='+pid;}}
function markAllRead(){try{el('notifBadge').textContent='0';}catch(e){}}
document.addEventListener('click',function(e){if(!e.target.closest('.avatar'))document.querySelectorAll('.avatar').forEach(a=>a.classList.remove('open'));if(!e.target.closest('.notif-menu')&&!e.target.closest('.btn-mini.icon'))document.querySelectorAll('.notif-menu').forEach(x=>x.classList.remove('open'));});
function gsearch(){const q=el('gsearch').value.trim();if(!q)return;const t=(document.querySelector('.nav[data-nav="patient"]'));if(t)t.click();setTimeout(()=>{const pf=el('pf');if(pf){pf.value=q;pf.dispatchEvent(new Event('input'));}},400);}
try{const saved=localStorage.getItem('ymyz_theme')||'dark';applyTheme(saved);}catch(e){applyTheme('dark');}
// 简易 markdown：**加粗**、#/#标题、- 列表、> 引用
function md(text){const NL=String.fromCharCode(10);return String(text||'').split(NL).map(l=>{
  if(/^###?\\s/.test(l))return'<h4 style="margin:8px 0 4px">'+esc(l.replace(/^#+\\s*/,''))+'</h4>';
 if(/\\*\\*[^*]+\\*\\*/.test(l))return'<div class="stat" style="padding:3px 0">'+esc(l).replace(/\\*\\*([^*]+)\\*\\*/g,'<b>$1</b>')+'</div>';
 if(/^[-*]\\s+/.test(l))return'<div class="stat" style="padding:2px 0 2px 14px">· '+esc(l.replace(/^[-*]\\s+/,''))+'</div>';
 if(/^>\\s*/.test(l))return'<div class="alert a-warn" style="margin:6px 0">'+esc(l.replace(/^>\\s*/,''))+'</div>';
 if(/^[0-9]+\\.\\s/.test(l))return'<div class="stat" style="padding:2px 0 2px 10px">'+esc(l)+'</div>';
 return'<div class="md">'+esc(l)+'</div>';}).join('');}
const IC={
 bp:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 12h4l2-5 3 9 2-6 2 2h5"/></svg>',
 glu:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3c3 3 5 5 5 9a5 5 0 0 1-10 0c0-4 2-6 5-9z"/></svg>',
 lip:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M6 12a6 6 0 0 0 12 0z"/></svg>',
 ascvd:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 17l5-8 4 4 5-7 4 5"/><path d="M3 21h18"/></svg>',
 heart:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 7a4 4 0 0 0-8 0 4 4 0 0 0-8 0c0 5 8 11 8 11s8-6 8-11z"/></svg>',
 lung:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 4c2 3 3 5 3 9v4a2 2 0 0 1-4 0v-6a2 2 0 0 1 1-2z"/><path d="M20 4c-2 3-3 5-3 9v4a2 2 0 0 0 4 0v-6a2 2 0 0 0-1-2z"/><path d="M9 8h6"/><path d="M9 14h6"/></svg>',
 kidney:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 4a4 4 0 0 1 4 4v6a4 4 0 0 1-8 0V8a4 4 0 0 1 4-4z"/><path d="M16 4a4 4 0 0 0-4 4v6a4 4 0 0 0 8 0V8a4 4 0 0 0-4-4z"/></svg>',
 liver:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 10c2-4 6-5 10-3l2 1a3 3 0 0 1 1 5l-5 4c-2 1-4 0-5-2z"/><path d="M9 8l4 5"/></svg>',
 thyroid:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 4h8"/><path d="M12 4v4"/><path d="M12 8a4 4 0 0 1 0 8 4 4 0 0 1 0-8z"/><path d="M8 16h8"/></svg>',
 joint:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 6h16"/><path d="M4 12h16"/><path d="M4 18h16"/><circle cx="15" cy="6" r="1"/><circle cx="9" cy="12" r="1"/><circle cx="17" cy="18" r="1"/></svg>',
 brain:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 4a3 3 0 0 0-3 3v10a3 3 0 0 0 6 0V7a3 3 0 0 0-3-3z"/><path d="M9 7H6a2 2 0 0 0 0 4h3"/><path d="M15 7h3a2 2 0 0 1 0 4h-3"/><path d="M9 13H5a2 2 0 0 0 0 4h4"/><path d="M15 13h4a2 2 0 0 1 0 4h-4"/></svg>',
 stomach:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 3v8a4 4 0 0 0 4 4h4a4 4 0 0 1 4 4v2"/><path d="M6 3c0 3 3 3 3 6s-3 3-3 6"/></svg>',
 weight:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="14" r="6"/><path d="M9 8l1-3h4l1 3"/><path d="M12 12v3"/></svg>',
 uric:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3c3 3 5 5 5 9a5 5 0 0 1-5 5 5 5 0 0 1-5-5c0-4 2-6 5-9z"/><path d="M9 15h6"/></svg>',
 check:'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 6L9 17l-5-5"/></svg>',
};
// 彩图标集合，供 KPI 用
function ico(k){return IC[k]||IC.check;}
function line(vals,w,h,c){const mn=Math.min.apply(null,vals),mx=Math.max.apply(null,vals),rg=(mx-mn)||1,n=vals.length;
 const pts=vals.map((v,i)=>[i/(Math.max(1,n-1))*(w-10)+5,h-14-((v-mn)/rg)*(h-28)]);
 const area=pts.map((p,i)=>i?'L'+p[0].toFixed(1)+','+p[1].toFixed(1):'M'+p[0].toFixed(1)+','+p[1].toFixed(1)).join(' ')+' L'+(w-5)+','+(h-6)+' L5,'+(h-6)+' Z';
 const poly=pts.map(p=>p[0].toFixed(1)+','+p[1].toFixed(1)).join(' ');
 const dots=pts.map(function(p,i){return '<g class="lpt" data-v="'+vals[i]+'"><title>'+vals[i]+'</title><circle cx="'+p[0].toFixed(1)+'" cy="'+p[1].toFixed(1)+'" r="6" fill="transparent"></circle><circle cx="'+p[0].toFixed(1)+'" cy="'+p[1].toFixed(1)+'" r="2.8" fill="#fff" stroke="'+c+'" stroke-width="2"/></g>';}).join('');
 return '<svg class="chart" viewBox="0 0 '+w+' '+h+'"><path d="'+area+'" fill="'+c+'1a"/><polyline points="'+poly+'" fill="none" stroke="'+c+'" stroke-width="2.5" stroke-linecap="round"/><line x1="5" y1="'+(h-6)+'" x2="'+(w-5)+'" y2="'+(h-6)+'" stroke="#e5e9f2" stroke-width="1"/>'+dots+'</svg>';}
function donut(parts){const tot=parts.reduce((a,b)=>a+b[1],0)||1;const cc=['#2563eb','#12b3a8','#f59e0b','#ef4444','#8b5cf6','#64748b'];
 let a=-Math.PI/2,seg='';const cx=105,cy=105,r=80;
 parts.forEach((p2,i)=>{const an=p2[1]/tot*Math.PI*2;const x1=cx+r*Math.cos(a),y1=cy+r*Math.sin(a),x2=cx+r*Math.cos(a+an),y2=cy+r*Math.sin(a+an);
  const la=(an>Math.PI)?1:0;seg+='<path class="donutSeg" style="animation-delay:'+(i*0.08)+'s" d="M'+cx+','+cy+' L'+x1.toFixed(1)+','+y1.toFixed(1)+' A'+r+','+r+' 0 '+la+' 1 '+x2.toFixed(1)+','+y2.toFixed(1)+' Z" fill="'+cc[i%cc.length]+'" opacity=".92"><title>'+esc(p2[0])+'：'+p2[1]+'</title></path>';a+=an;});
 return '<div class="donut-wrap"><svg class="chart" viewBox="0 0 210 210">'+seg+'</svg>'
  +'<div class="donut-legend">'+parts.map((p2,i)=>'<div class="lg-row"><span style="width:10px;height:10px;border-radius:3px;background:'+cc[i%cc.length]+';flex:none"></span><span>'+esc(p2[0])+'</span><b>'+p2[1]+'</b></div>').join('')+'</div></div>';}
function bars(labels,vals,w,h,c){const mx=Math.max.apply(null,vals.concat([1])),n=vals.length,bh=h/n;
 let s='';for(let i=0;i<n;i++){const bw=(vals[i]/mx)*(w-150);s+='<text x="0" y="'+((i+0.62)*bh)+'" font-size="12" fill="#5b6b83">'+esc(labels[i])+'</text>'
  +'<rect class="barRect" style="animation-delay:'+(i*0.07)+'s" x="120" y="'+((i+0.24)*bh)+'" width="'+bw+'" height="'+(bh*0.5)+'" rx="4" fill="'+c+'"><title>'+esc(labels[i])+'：'+vals[i]+'</title></rect>'
  +'<text x="'+(126+bw)+'" y="'+((i+0.62)*bh)+'" font-size="12" fill="#1a2233">'+vals[i]+'</text>';}
 return '<svg class="chart" viewBox="0 0 '+w+' '+h+'">'+s+'</svg>';}
function kpi(k,v,ic,color,sub,pctv){return '<div class="kpi"><div class="row"><div class="k">'+esc(k)+'</div><div class="ic" style="background:'+(color||'#2563eb')+'">'+(ic||'')+'</div></div><div class="v" data-cv="'+esc(v)+'">'+v+'</div>'
  +(sub?'<div class="sub">'+esc(sub)+'</div>':'')+(pctv!=null?'<div class="bar"><i style="width:'+pctv+'%;background:'+(color||'#2563eb')+'"></i></div>':'')+'</div>';}
// BI 紧凑渐变指标卡（数据大屏专用，替代大白条）
function stat(label,val,icn,color,sub,pctv,unit){const g=color||'#2563eb';
 return '<div class="bi" data-lab="'+esc(label)+'" data-val="'+esc(val)+'" style="background:linear-gradient(135deg,'+g+','+_shade(g)+')">'
  +'<div class="t">'+(icn||'')+' '+esc(label)+'</div>'
  +'<div class="n" data-cv="'+esc(val)+'">'+val+(unit?'<span class="u">'+esc(unit)+'</span>':'')+'</div>'
  +(sub?'<div class="s">'+esc(sub)+'</div>':'')
  +(pctv!=null?'<div class="sp"><i style="width:'+pctv+'%"></i></div>':'')
  +'</div>';}
function _shade(hex){try{const c=hex.replace('#','');const n=parseInt(c,16);const r=Math.min(255,(n>>16)-30),g2=Math.min(255,((n>>8)&255)-30),b=Math.min(255,(n&255)-30);return '#'+[r,g2,b].map(x=>Math.max(0,x).toString(16).padStart(2,'0')).join('');}catch(e){return hex;}}
// BI 图表面板
function biPanel(title,tag,body,sub){return '<div class="card"><div class="hd"><h3>'+title+'</h3>'+(tag?'<span class="tag">'+tag+'</span>':'')+'</div><div class="bd">'+body+(sub?'<div class="muted" style="margin-top:8px;font-size:11px">'+sub+'</div>':'')+'</div></div>';}
// KPI 数字滚动动画
function animateCounts(){document.querySelectorAll('.kpi .v[data-cv],.bi .n[data-cv]').forEach(elm=>{const raw=elm.getAttribute('data-cv');const m=String(raw||'').match(/^([\\d.]+)(.*)$/);if(!m)return;const target=parseFloat(m[1]),suffix=m[2],dec=(target%1?1:0),dur=1000,start=performance.now();
 const step=(t)=>{const p=Math.min(1,(t-start)/dur);const e=1-Math.pow(1-p,3);elm.textContent=(target*e).toFixed(dec)+suffix;if(p<1)requestAnimationFrame(step);};requestAnimationFrame(step);});}
// 雷达图：证候要素评分可视化
function radar(labels,vals,size){const n=labels.length||1;const cx=size/2,cy=size/2,R=size/2-34;
 const pt=(i,r)=>{const a=(Math.PI*2/n)*i-Math.PI/2;return [cx+r*Math.cos(a),cy+r*Math.sin(a)];};
 const max=Math.max.apply(null,vals.concat([1]));
 // 背景网格
 let grid='';const rings=4;
 for(let r2=1;r2<=rings;r2++){const rr=R*r2/rings;const polys=[];for(let i=0;i<n;i++){const p=pt(i,rr);polys.push(p[0].toFixed(1)+','+p[1].toFixed(1));}
   grid+='<polygon points="'+polys.join(' ')+'" fill="none" stroke="#eef1f7"/>';}
 // 轴线+标签
 let axes='';
 for(let i=0;i<n;i++){const p=pt(i,R);axes+='<line x1="'+cx+'" y1="'+cy+'" x2="'+p[0].toFixed(1)+'" y2="'+p[1].toFixed(1)+'" stroke="#eef1f7"/>';
  const lp=pt(i,R+18);axes+='<text x="'+lp[0].toFixed(1)+'" y="'+lp[1].toFixed(1)+'" font-size="10" fill="#5b6b83" text-anchor="middle" dominant-baseline="middle">'+esc(labels[i].slice(0,6))+'</text>';}
 // 数据多边形
 const polys=[];for(let i=0;i<n;i++){const p=pt(i,(vals[i]/max)*R);polys.push(p[0].toFixed(1)+','+p[1].toFixed(1));}
 const dvals=[];for(let i=0;i<n;i++){const p=pt(i,(vals[i]/max)*R);dvals.push('<circle cx="'+p[0].toFixed(1)+'" cy="'+p[1].toFixed(1)+'" r="2.5" fill="#2563eb"/>');}
 return '<svg class="chart" viewBox="0 0 '+size+' '+size+'">'+grid+axes+'<polygon class="donutSeg" points="'+polys.join(' ')+'" fill="#2563eb22" stroke="#2563eb" stroke-width="2"/>'+dvals.join('')+'</svg>';}

function openStat(lab,val){var m=el('mOv');if(!m){m=document.createElement('div');m.id='mOv';m.className='m-overlay';m.innerHTML='<div class="m-card"><div class="m-h"><span class="pill">指标</span><b class="m-t"></b><button class="m-x" onclick="closeStat()">×</button></div><div class="m-b"></div></div>';document.body.appendChild(m);}
 var t=m.querySelector('.m-t'),bd=m.querySelector('.m-b');t.textContent=lab+'：'+val;bd.innerHTML='<p class="muted" style="line-height:1.8">该指标来自当前合成数据和公开规则的演示计算，不代表真实人群结果或临床有效性。</p><button class="btn" data-nav="dash" onclick="closeStat()">返回工作台</button>';m.classList.add('on');}
function closeStat(){var m=el('mOv');if(m)m.classList.remove('on');}
const P={};

P.opdash=async()=>{const d=await api('/api/dashboard');el('title').textContent='运营总览';el('crumb').textContent='运营侧 · 管理驾驶舱';
 const ddx=d.d_dx||{};const K=d.kpi||[];
 const C=['#2f6fae','#16a34a','#d97706','#dc2626','#7c3aed','#0ea5e9'];
 // 更多 KPI（含数字滚动 data-cv）
 const byk={};(d.kpi||[]).forEach(k=>byk[k.k]=k.v);const mk=[['合成患者',K[0]?K[0].v:0],['覆盖病种',Object.keys(ddx).length+' 类'],['合成就诊记录',(d.trend||[]).reduce((a,b)=>a+(b.n||0),0)+' 条'],['ASCVD高风险',((d.ascvd_dist&&d.ascvd_dist['高风险'])||0)+''],['血压控制率',byk['血压控制率']||'—'],['血压≥140',byk['血压≥140']||0]];
 const statHtml=mk.map((m,i)=>stat(m[0],m[1],ico(['ascvd','check','stomach','heart','lip','bp'][i%6]),C[i%6],'','',null)).join('');
 // 图表
 let ch='';
 if(d.ascvd_dist&&Object.values(d.ascvd_dist).some(x=>x>0)) ch+=biPanel('10年 ASCVD 风险分层','PCE',donut([['低',d.ascvd_dist['低风险']||0],['边缘',d.ascvd_dist['边缘风险']||0],['中',d.ascvd_dist['中风险']||0],['高',d.ascvd_dist['高风险']||0]]));
 if(d.grades&&Object.values(d.grades).some(x=>x>0)) ch+=biPanel('风险/控制分布','',donut(Object.entries(d.grades).filter(e=>e[1]>0)));
 if(d.drug&&d.drug.length) ch+=biPanel('用药类别覆盖','',donut(d.drug.map(x=>[x.cat,x.n])));
 if(d.trend&&d.trend.length) ch+=biPanel('近 7 日随访','',line(d.trend.map(x=>x.n),520,170,'#2f6fae'),d.trend.map(x=>esc(x.d)+' '+x.n).join(' · '));
 if(!ch) ch=biPanel('数据总览','','<div class="muted">待补充</div>');
 // top 病种榜
 const topDx=Object.entries(ddx).sort((a,b)=>b[1]-a[1]).slice(0,8);
 const maxv=topDx.length?topDx[0][1]:1;
 const cc=['#4f7cff','#3b82f6','#2563eb','#0ea5e9','#12b3a8','#16a34a','#d97706','#dc2626'];const dxbar=topDx.map(([n,v],i)=>'<div style="display:flex;align-items:center;gap:10px;margin-bottom:9px"><span style="width:18px;text-align:center;color:'+(i<3?'#dc2626':'var(--text3)')+';font-weight:'+(i<3?'800':'500')+';font-size:13px">'+(i+1)+'</span><div style="flex:1;min-width:0"><div style="display:flex;justify-content:space-between;font-size:12.5px;margin-bottom:3px"><span style="font-weight:'+(i===0?'700':'500')+'">'+esc(n)+'</span><b style="color:var(--text)">'+esc(v)+'</b></div><div style="height:9px;border-radius:5px;background:var(--line2);overflow:hidden"><i style="display:block;height:100%;width:'+Math.round(v/maxv*100)+'%;background:linear-gradient(90deg,'+cc[i%cc.length]+',#12b3a8);border-radius:5px"></i></div></div></div>').join('');
 // 系统状态
 const status=[['数据来源','合成演示','warn'],['外部 AI','按配置启用，未作可用性检测','warn'],['知识库','本地条目，需医学审核','warn'],['随访闭环','本地模拟，未接患者端','warn'],['预测模型','现有规则演示','warn'],['临床合规','尚未完成评估','warn']].map(s=>'<div class="stat" style="padding:7px 0;border-bottom:1px solid var(--line2)"><b>'+esc(s[0])+'</b><span class="pill" style="margin-left:8px">'+esc(s[1])+'</span></div>').join('');
 el('v').innerHTML='<div class="bi-grid">'+statHtml+'</div>'
  +'<div class="grid g2" style="margin-top:16px">'+ch+'</div>'
  +'<div class="grid g2" style="margin-top:16px"><div class="card"><div class="hd"><h3>病种 TOP 榜</h3></div><div class="bd">'+dxbar+'</div></div>'
  +'<div class="card"><div class="hd"><h3>系统状态</h3></div><div class="bd">'+status+'</div></div></div>'
  +'<div class="card" style="margin-top:16px"><div class="hd"><h3>规则与知识依据 <span class="tag">公开来源</span></h3></div><div class="bd table-wrap"><table><thead><tr><th>规则/模型</th><th>来源</th><th>演示用途</th></tr></thead><tbody>'
  +(d.algo_ref||[]).map(a=>'<tr><td>'+esc(a.name)+'</td><td>'+esc(a.model)+'</td><td>'+esc(a.use)+'</td></tr>').join('')||'<tr><td colspan="3" class="t-blank">暂无</td></tr>'
  +'</tbody></table></div></div>';
 setTimeout(()=>{if(typeof animateCounts==='function')animateCounts();},60);};
window.goNav=function(nav){activateNav(nav);};
// 统一导航激活：高亮侧边栏当前项 + 自动展开父组 + 渲染页面
window.activateNav=function(nav){const n=document.querySelector('.nav[data-nav="'+nav+'"]');
 document.querySelectorAll('.nav[data-nav]').forEach(x=>x.classList.remove('on'));
 if(n){n.classList.add('on');if(n.dataset.parent)openGroup(n.dataset.parent);}
 else{const g=document.querySelector('.nav[data-group="'+nav+'"]');}
 if(P[nav]!==undefined){P[nav]();const v=document.getElementById('v');if(v){v.style.animation='none';void v.offsetWidth;v.style.animation='';}}
};
let _heroI=0,_heroTimer=null;
window.heroInit=function(){const h=el('hero');if(!h)return;const slides=Array.from(h.querySelectorAll('.slide'));const dots=el('heroDots');if(!dots)return;dots.innerHTML=slides.map(function(_,i){return '<i data-h="'+i+'"'+(i===0?' class="on"':'')+'></i>';}).join('');
 Array.from(dots.querySelectorAll('i')).forEach(function(d){d.onclick=function(){heroGo(+d.dataset.h);};});
 if(_heroTimer)clearInterval(_heroTimer);_heroTimer=setInterval(heroNext,5000);};
window.heroGo=function(i){const h=el('hero');if(!h)return;const slides=Array.from(h.querySelectorAll('.slide'));const dots=el('heroDots');if(!dots)return;_heroI=(i+slides.length)%slides.length;
 slides.forEach(function(s,k){s.classList.toggle('on',k===_heroI);});Array.from(dots.querySelectorAll('i')).forEach(function(d,k){d.classList.toggle('on',k===_heroI);});};
window.heroPrev=function(){heroGo(_heroI-1);};
window.heroNext=function(){heroGo(_heroI+1);};

// ============ 患者管理 ============
P.patient=async()=>{const d=await api('/api/patients');el('title').textContent='患者管理';el('crumb').textContent='共 '+d.total+' 位（合成演示）';
 el('v').innerHTML=
  '<div class="card" style="margin-bottom:16px"><div class="hd"><h3>规则风险筛选 <span class="tag">合成数据演示</span></h3></div><div class="bd">'
  +'<div class="toolbar"><button class="btn" onclick="screenAI()">运行规则筛选</button>'
  +'<span class="muted" style="font-size:12px">按 ASCVD(PCE)/血压/血糖/LDL/肾功能演示阈值标记待核查记录</span></div>'
  +'<div id="screenOut"><div class="muted" style="margin-top:10px">点击上方按钮扫描合成队列；结果不代表临床诊断或已验证模型性能。</div></div></div></div>'
  +'<div class="filters"><div class="f"><label>搜索</label><input id="pf" placeholder="姓名/编号/病种" style="width:200px"></div>'
  +'<div class="f"><label>风险</label><select id="pr"><option value="">全部</option><option>低风险</option><option>边缘风险</option><option>中风险</option><option>高风险</option></select></div>'
  +'<div class="f"><label>性别</label><select id="pg"><option value="">全部</option><option>男</option><option>女</option></select></div>'
  +'<div class="f"><label>每页</label><select id="pp"><option value="10">10</option><option value="20">20</option><option value="50">50</option></select></div></div>'
  +'<div class="card"><div class="hd"><h3>患者列表</h3><div class="toolbar"><span class="muted" id="pn"></span><label class="sel" style="display:flex;align-items:center;gap:5px;font-size:12px;color:var(--text2)"><input type="checkbox" id="selAll" style="width:auto">全选</label><span class="muted" id="selInfo">已选 0</span></div></div><div class="bd table-wrap"><table><thead><tr><th style="width:30px"></th><th>编号</th><th>姓名</th><th>性别</th><th>年龄</th><th>病种</th><th>血压分级</th><th>HbA1c</th><th>LDL</th><th>ASCVD</th><th></th></tr></thead><tbody id="pb"></tbody></table></div><div class="bd" style="padding:10px 18px"><div class="toolbar"><button class="btn sm ghost" onclick="exportSel(this)">导出所选</button><button class="btn sm ghost" onclick="markSel(this)">标记重点随访</button><span class="muted">已合并选中行，可导出报告</span></div><div id="pgBar" style="margin-top:10px;display:flex;align-items:center;justify-content:space-between"></div></div></div>';
 let cur=1,per=10;
 const render=r=>'<tr><td><input type="checkbox" class="rowsel" value="'+esc(r.patient_id)+'" style="width:auto"></td><td>'+esc(r.patient_id)+'</td><td><b>'+esc(r.name)+'</b></td><td>'+esc(r.gender)+'</td><td>'+r.age+'</td><td>'+esc((r.dx||[]).join('、'))+'</td><td>'+esc(r.htn_grade)+'</td><td>'+(r.hba1c??'-')+'</td><td>'+r.ldl+'</td><td>'+badge(r.ascvd_tier)+'</td><td><button class="btn sm ghost" data-p="'+r.patient_id+'" data-act="detail">详情</button></td></tr>';
 const apply=()=>{const f=(el('pf').value||'').toLowerCase(),rr=el('pr').value,gg=el('pg').value;
  const all=d.rows.filter(r=>(!f||(r.patient_id+' '+r.name+' '+(r.dx||[]).join('')).toLowerCase().includes(f))&&(!rr||r.ascvd_tier===rr)&&(!gg||r.gender===gg));
  const total=all.length;const pages=Math.max(1,Math.ceil(total/per));if(cur>pages)cur=pages;
  const rows=all.slice((cur-1)*per,cur*per);
  el('pb').innerHTML=rows.map(render).join('');el('pn').textContent='共 '+total+' 位';
  el('selAll').checked=rows.length&&rows.every(x=>!isSel(x.patient_id));
  el('pgBar').innerHTML='<div class="muted">第 '+cur+' / '+pages+' 页</div><div class="toolbar">'
   +'<button class="btn sm ghost" onclick="pgGo('+(cur-1)+')" '+(cur<=1?'disabled':'')+'>上一页</button>'
   +'<span class="muted" style="margin:0 6px">'+cur+'</span>'
   +'<button class="btn sm ghost" onclick="pgGo('+(cur+1)+')" '+(cur>=pages?'disabled':'')+'>下一页</button></div>';};
 function isSel(id){return (window._sel||[]).includes(id);}
 window.pgGo=(p)=>{cur=p;apply();};
 let _pf=el('pf'); if(_pf)_pf.oninput=()=>{cur=1;apply();};
 let _pr=el('pr'); if(_pr)_pr.onchange=()=>{cur=1;apply();};
 let _pg=el('pg'); if(_pg)_pg.onchange=()=>{cur=1;apply();};
 let _pp=el('pp'); if(_pp)_pp.onchange=()=>{per=+_pp.value;cur=1;apply();};
 window.updateSel=function(){const s=window._sel||[];document.querySelectorAll('.rowsel').forEach(c=>c.checked=s.includes(c.value));el('selInfo').textContent='已选 '+s.length;};
 el('pb').addEventListener('change',function(e){const c=e.target;if(!c.classList.contains('rowsel'))return;const id=c.value;const s=window._sel||[];if(c.checked){if(!s.includes(id))s.push(id);}else{const i=s.indexOf(id);if(i>=0)s.splice(i,1);}window._sel=s;window.updateSel();});
 el('selAll').onchange=()=>{const ids=[...document.querySelectorAll('.rowsel')].map(x=>x.value);window._sel=el('selAll').checked?ids:[];window.updateSel();};
 apply();};
window.exportSel=function(){const ids=window._sel||[];if(!ids.length){alert('请先勾选患者');return;}location.href='/api/export?pid='+ids[0];};
window.markSel=function(){const ids=window._sel||[];if(!ids.length){alert('请先勾选患者');return;}const i=el('selInfo');i.dataset.s=ids.join(',');i.textContent='已标记 '+ids.length+' 位重点随访';};
// AI 智能筛查
async function screenAI(){const box=el('screenOut');if(box)box.innerHTML='<div class="muted" style="margin-top:10px"><span class="spinner"></span> AI 正在扫描全队列…</div>';
 try{const r=await api('/api/ai/screen');
  const rows=r.high.slice(0,12).map(x=>'<tr><td>'+esc(x.pid)+'</td><td><b>'+esc(x.name)+'</b></td><td>'+esc(x.gender)+'</td><td>'+x.age+'</td><td><span class="badge b-bad">'+esc(x.risk)+'</span></td><td>'+x.flags.map(f=>'<span class="pill" style="margin:1px">'+esc(f)+'</span>').join('')+'</td><td>'+esc((x.dx||[]).slice(0,2).join('、'))+'</td></tr>').join('');
  if(box)box.innerHTML='<div class="alert a-info" style="margin-top:10px"><i>🤖</i><div>'+md(r.narrative)+'<div class="muted" style="font-size:11px;margin-top:4px">'+esc(r.rule)+'</div></div></div>'
   +'<div class="stat" style="margin:8px 0 4px">AI 识别高风险患者（'+r.high.length+' 位）</div>'
   +'<div class="table-wrap"><table><thead><tr><th>编号</th><th>姓名</th><th>性别</th><th>年龄</th><th>风险</th><th>风险因素</th><th>合并</th></tr></thead><tbody>'+rows+'</tbody></table></div>';
 }catch(e){if(box)box.innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}


// ============ 患者详情（含 AI 智能管理方案） ============
async function detail(pid){
 const d=await api('/api/patient/'+pid);
 const p=d.patient,c=d.care,ac=c.ascvd,series=d.series;
 const isDB=typeof p.egfr_grade==='string'&&p.egfr_grade!=='—';
 el('title').textContent='患者详情 · '+p.name;el('crumb').textContent=isDB?('eGFR '+p.egfr_grade+' · '+p.hemo_level):(c.bp_grade+' · ASCVD '+ac.tier);
 let topR, trends='', timelineHtml, diagHtml='';
 if(isDB){
  topR='<div class="card"><div class="hd"><h3>肾功能 <span class="tag">KDIGO/eGFR</span></h3></div><div class="bd"><div class="kpi"><div class="row"><div class="k">估算eGFR</div><div class="ic" style="background:#2563eb">'+ico('kidney')+'</div></div><div class="v">'+(p.egfr??'—')+'<span class="unit">mL/min</span></div><div class="sub">'+esc(p.egfr_grade)+'</div></div>'
   +'<div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px;margin-top:10px">'
   +'<div class="stat"><span>血肌酐</span><b>'+(p.crea_level||'—')+'</b></div>'
   +'<div class="stat"><span>尿蛋白</span><b>'+(p.up??'—')+' g/L</b></div>'
   +'<div class="stat"><span>血红蛋白</span><b>'+(p.hemo_level||'—')+'</b></div></div>'
   +'<div class="alert '+(p.egfr<60?'a-warn':'a-ok')+'" style="margin-top:10px"><i>'+(p.egfr<60?'⚠':'✓')+'</i><div>'+(p.egfr<60?'eGFR<60：肾功能受损，建议肾内科随访、避免肾毒性药物':'肾功能尚可，规律随访')+'</div></div></div></div>';
  trends='<div class="card"><div class="hd"><h3>eGFR 趋势</h3></div><div class="bd">'+line(series.map(v=>v.egfr),340,150,'#2563eb')+'<div class="stat">'+esc(p.egfr_grade)+'</div></div></div>'
   +'<div class="card"><div class="hd"><h3>血肌酐趋势</h3></div><div class="bd">'+line(series.map(v=>v.crea),340,150,'#f59e0b')+'<div class="stat">'+esc(p.crea_level)+'</div></div></div>'
   +'<div class="card"><div class="hd"><h3>血红蛋白趋势</h3></div><div class="bd">'+line(series.map(v=>v.hemo),340,150,'#ef4444')+'<div class="stat">'+esc(p.hemo_level)+'</div></div></div>';
  // 诊断/时间轴
  const diags=(d.diagnoses||[]);
  const groups={};diags.forEach(x=>{const k=(x.visit_date||'')+' '+x.department;groups[k]=groups[k]||[];});
  const tlitems=diags.map(x=>'<div class="tl-item"><div class="tl-dot" style="background:'+(x.diagnosis_system==='中医'?'#16a34a':'#2563eb')+'"></div><div class="tl-date">'+esc(x.visit_date)+'</div><div class="tl-tags"><span class="pill" style="background:'+(x.diagnosis_system==='中医'?'var(--ok-soft)':'var(--brand-soft)')+'">'+esc(x.diagnosis_system)+'</span><span class="pill">'+esc(x.department)+'</span></div><div class="tl-num">'+esc(x.diagnosis_name)+'　'+(x.lab_item?esc(x.lab_item)+' '+(x.result_value??'')+esc(x.unit||''):'')+'</div></div>');
  timelineHtml='<div class="tl-item"><div class="tl-num"></div></div>';
  el('timeline')&&(el('timeline').innerHTML='<div class="timeline">'+tlitems.join('')+'</div>');
  diagHtml='<div class="card" style="margin-top:16px"><div class="hd"><h3>诊疗时间轴 <span class="tag">'+diags.length+' 条记录</span></h3></div><div class="bd" id="timeline2"></div></div>';
  setTimeout(()=>{const t=el('timeline2');if(t)t.innerHTML='<div class="timeline">'+tlitems.join('')+'</div>';},50);
 }else{
  topR='<div class="card"><div class="hd"><h3>10 年 ASCVD 风险 <span class="tag">PCE</span></h3></div><div class="bd"><div class="kpi"><div class="row"><div class="k">10 年 ASCVD</div><div class="ic" style="background:#ef4444">'+IC.ascvd+'</div></div><div class="v">'+ac.risk_pct+'<span class="unit">%</span></div><div class="sub">'+esc(ac.tier)+' · S0='+ac.S0+'</div></div>'
   +'<div class="alert '+(ac.risk_pct>=7.5?'a-warn':'a-ok')+'" style="margin-top:10px"><i>'+(ac.risk_pct>=7.5?'⚠':'✓')+'</i><div>'+(ac.risk_pct>=7.5?'≥7.5%：进入专业人员核对队列；不根据此分值自动调整药物':'<7.5%：仍需核对方程输入与适用性')+'</div></div></div></div>';
  trends='<div class="card"><div class="hd"><h3>血压趋势</h3></div><div class="bd">'+line(series.map(v=>v.sbp),340,150,'#0ea5e9')+'<div class="stat">分级：'+esc(c.bp_grade)+'</div></div></div>'
   +'<div class="card"><div class="hd"><h3>HbA1c 趋势</h3></div><div class="bd">'+line(series.map(v=>v.hba1c),340,150,'#8b5cf6')+'<div class="stat">'+esc(c.dm_target)+'</div></div></div>'
   +'<div class="card"><div class="hd"><h3>LDL-C 趋势</h3></div><div class="bd">'+line(series.map(v=>v.ldl),340,150,'#f59e0b')+'<div class="stat">当前 '+c.ldl_now+' · 演示目标<'+c.ldl_goal+' '+(c.ldl_met?'<span class="badge b-ok">符合阈值</span>':'<span class="badge b-bad">待核对</span>')+'</div></div></div>';
  timelineHtml='<div class="card" style="margin-top:16px"><div class="hd"><h3>患者级纵向病程时间轴 <span class="tag">'+series.length+' 次随访</span></h3></div><div class="bd" id="timeline"></div></div>';
  diagHtml='';
 }
 el('v').innerHTML=
  '<div class="grid g2">'
  +'<div class="card"><div class="hd"><h3>基本信息</h3></div><div class="bd md">编号 '+p.patient_id+'　·　<b>'+esc(p.name)+'</b>　'+p.gender+'　'+p.age+'岁<br>合并症：'+esc((p.dx||[]).join('、'))+'　随访 '+p.visits_n+' 次<br><span class="muted" style="font-size:11px">中医体质（辅助·不参与西医决策）：'+esc(p.constitution)+'　'+esc(p.food_advice||'')+'</span></div></div>'
  +topR+'</div>'
  +'<div class="grid g3" style="margin-top:16px">'+trends+'</div>'
  +timelineHtml+diagHtml
  +'<div class="grid g2" style="margin-top:16px">'
  +'<div class="card"><div class="hd"><h3>用药记录（合成演示）</h3><button class="btn sm ghost" data-p="'+p.patient_id+'" data-act="meds">查看记录说明</button></div><div class="bd" id="medBox">'+c.meds.map(m=>'<div class="stat" style="padding:7px 0;border-bottom:1px solid #eef1f7"><b>'+esc(m.cat)+'</b> · '+esc(m.name)+'<div class="muted">'+esc(m.note)+'</div></div>').join('')+'<div class="muted" style="margin-top:8px">点击右上查看数据结构与安全说明</div></div></div>'
  +'<div class="card"><div class="hd"><h3>生活方式记录提示</h3></div><div class="bd">'+c.life.map(x=>'<div class="stat">· '+esc(x)+'</div>').join('')+'<div class="muted" style="margin-top:8px">来自演示规则，用于检查信息是否齐全，非个体化医嘱。</div></div></div>'
  +'</div>'
  +'<div class="card" style="margin-top:16px"><div class="hd"><h3>饮食方案（一日食谱）<span class="tag" id="recTag">未配置</span></h3></div><div class="bd" id="recBox"><div class="muted">可在「菜品库 → 为患者配置食谱」生成该患者的一日食谱。</div></div></div>'
  +'<div class="card ai" style="margin-top:16px"><div class="hd"><h3>规则与知识待核对提示 <span class="tag" style="background:#2563eb;color:#fff">人工审核前</span></h3></div><div class="bd" id="aiBox"><div class="muted" style="padding:6px 0"><span class="spinner"></span> 正在整理演示规则与依据…</div></div></div>'
  +'<div class="toolbar" style="margin-top:16px"><button class="btn ghost" data-p="'+p.patient_id+'" data-act="detail">刷新</button><a href="/api/export?pid='+p.patient_id+'"><button class="btn">导出报告(MD)</button></a><button class="btn ghost" onclick="P.patient()">返回列表</button></div>';
 if(!isDB)buildTimeline(series);
 loadPatientRecipe(p.patient_id);
 loadAI(pid);}
// AI 智能管理方案（异步，不阻塞患者详情渲染）
// 用药完整方案（可点入）
async function openMeds(pid){const box=el('medBox');if(!box)return;box.innerHTML='<div class="muted"><span class="spinner"></span> 加载用药方案…</div>';
 try{const d=await api('/api/patient/'+pid);const meds=(d.care&&d.care.meds)||[];
  box.innerHTML='<div class="alert a-info"><i>💊</i><div>合成病例的演示用药记录，仅用于展示数据结构与审核界面；平台不自动处方或调整用药。</div></div>'
   +(meds.length?meds.map(m=>'<div class="stat" style="padding:8px 0;border-bottom:1px solid var(--line2)"><div style="display:flex;align-items:center;gap:8px"><span class="pill" style="background:var(--brand-soft);color:var(--brand)">'+esc(m.cat)+'</span><b style="font-size:13px">'+esc(m.name)+'</b></div><div class="muted" style="font-size:12px;margin-top:3px">'+esc(m.note||'按医嘱')+'</div></div>').join('')
    :'<div class="muted">该患者暂无用药记录</div>');}catch(e){if(box)box.innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}

async function loadAI(pid){const box=el('aiBox');if(!box)return; // 超时兜底：8 秒未返回给提示（避免一直转圈），后端 本地知识 慢时也保证页面可用
 let done=false;
 const timer=setTimeout(()=>{if(!done){const nb=el('aiBox');if(nb)nb.innerHTML='<div class="alert a-warn"><i>⏳</i><div>依据整理超时；其他病程内容不受影响，可稍后重试。</div></div>';}},8000);
 try{const ai=await api('/api/ai/patient?pid='+encodeURIComponent(pid));
  done=true;clearTimeout(timer);
  const nb=el('aiBox');if(!nb)return;
  const items=ai.items.map(it=>'<div class="ai-item lv-'+it.level+'"><div class="t"><span class="avatar-b">规</span>'+esc(it.title)+' <span class="badge '+(it.level==='高'?'b-bad':(it.level==='中'?'b-warn':'b-ok'))+'">'+esc(it.level)+'</span></div><div class="x">'+esc(it.text)+'</div><div class="y">依据：'+esc(it.why)+'</div><div class="y">待核对：'+esc(it.act)+'</div></div>').join('');
  nb.innerHTML=items+(ai.narrative?'<div style="background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.12);border-radius:10px;padding:12px;margin-top:10px">'+md(ai.narrative.text)+(ai.narrative.ref?'<div class="muted" style="color:#8fa8c8;margin-top:6px">'+esc(ai.narrative.ref)+'</div>':'')+'</div>':'')
   +'<div class="muted" style="color:#8fa8c8;margin-top:8px">'+esc(ai.disclaimer)+'</div>';
 }catch(e){done=true;clearTimeout(timer);const nb=el('aiBox');if(nb)nb.innerHTML='<div class="alert a-bad">待核对提示加载失败，请稍后重试</div>';}}
// 纵向病程时间轴：把多次随访串成时间线
function buildTimeline(series){const t=el('timeline');if(!t)return;
 const items=series.map((v,i)=>{const prev=i>0?series[i-1]:null;
  const dV=(cur,pr,n=1)=>{if(pr==null)return'';const d=cur-pr;const arrow=d>0.1?'↑':(d<-0.1?'↓':'→');return '<span style="color:'+(d>0.1?'var(--bad)':(d<-0.1?'var(--ok)':'var(--text3)'))+'">'+arrow+'</span>';};
  const risk=((v.sbp>=140||v.hba1c>=7||v.ldl>=3.4)?'high':'');
  return '<div class="tl-item"><div class="tl-dot '+risk+'"></div><div class="tl-date">'+esc(v.date)+'</div>'
   +'<div class="tl-tags"><span class="pill">血压 '+v.sbp+'/'+v.dbp+'</span><span class="pill">HbA1c '+v.hba1c+'</span><span class="pill">LDL '+v.ldl+'</span><span class="pill">eGFR '+v.egfr+'</span><span class="pill">BMI '+v.bmi+'</span></div>'
   +'<div class="tl-num">'+(prev?('较上次：血压 '+dV(v.sbp,prev.sbp)+'　HbA1c '+dV(v.hba1c,prev.hba1c)+'　LDL '+dV(v.ldl,prev.ldl)+'　eGFR '+dV(v.egfr,prev.egfr)):'首次建档基线')+'</div></div>';});
 t.innerHTML='<div class="timeline">'+items.join('')+'</div>';}

// ============ 患者饮食方案 ============
async function loadPatientRecipe(pid){const box=el('recBox');const tag=el('recTag');if(!box)return;
 try{const r=await api('/api/recipe/get?pid='+encodeURIComponent(pid));
  if(!r.items||!r.items.length){if(tag)tag.textContent='未配置';box.innerHTML='<div class="muted">尚未配置一日食谱。可在「营养·菜品 → 为患者配置食谱」生成并保存，将自动同步回此处。</div>';return;}
  if(tag)tag.textContent=r.items.length+' 餐';
  const items=r.items.map(it=>'<div style="display:flex;align-items:center;gap:10px;padding:7px 0;border-bottom:1px solid var(--line2)"><span class="pill on">'+esc(it.slot)+'</span><b style="font-size:13px">'+esc(it.dish)+'</b><span class="muted">'+it.kcal+' kcal</span><span class="muted" style="margin-left:auto">'+esc((it.tags||[]).join('、'))+'</span></div>').join('');
  box.innerHTML='<div class="stat">合计 <b>'+r.total_kcal+' kcal</b></div>'+items;
 }catch(e){box.innerHTML='<div class="muted">饮食方案读取失败</div>';}}

// ============ 专病管理 ============
function specPage(title,gold,key){return async()=>{const d=await api('/api/patients');el('title').textContent=title;el('crumb').textContent=gold;
 const rows=d.rows.filter(r=>(r.dx||[]).includes(key));
 el('v').innerHTML='<div class="card"><div class="hd"><h3>'+title+'（'+rows.length+'例）</h3></div><div class="bd table-wrap"><table><thead><tr><th>编号</th><th>姓名</th><th>性别</th><th>年龄</th><th>合并症</th><th>血压分级</th><th>HbA1c</th><th>LDL</th><th>ASCVD</th><th></th></tr></thead><tbody id="pb"></tbody></table></div></div>';
 const render=r=>'<tr><td>'+r.patient_id+'</td><td><b>'+esc(r.name)+'</b></td><td>'+r.gender+'</td><td>'+r.age+'</td><td style="font-size:12px">'+esc((r.dx||[]).join('、'))+'</td><td>'+esc(r.htn_grade)+'</td><td>'+(r.hba1c??'-')+'</td><td>'+r.ldl+'</td><td>'+badge(r.ascvd_tier)+'</td><td><button class="btn sm ghost" data-p="'+r.patient_id+'" data-act="detail">详情</button></td></tr>';
 el('pb').innerHTML=rows.map(render).join('');};}
// 专病概览：动态列出所有慢病病种
P.special=async()=>{const [d,ds]=await Promise.all([api('/api/patients'),api('/api/diseases')]);
 el('title').textContent='专病管理';el('crumb').textContent='覆盖 '+ds.total+' 类常见慢病 · Chronexus 医脉经纬';
 const bg={};d.rows.forEach(r=>(r.dx||[]).forEach(x=>{bg[x]=(bg[x]||0)+1}));
 const cards=ds.list.map(cat=>{const n=bg[cat.name]||0;
  return '<div class="card" style="margin-bottom:12px"><div class="bd" style="display:flex;gap:14px;align-items:center">'
  +'<div style="width:40px;height:40px;border-radius:10px;background:var(--brand-soft);display:flex;align-items:center;justify-content:center;font-size:19px;flex:none">'+esc(cat.system[0])+'</div>'
  +'<div style="flex:1;min-width:0"><div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap"><b>'+esc(cat.name)+'</b><span class="pill">'+esc(cat.system)+'</span><span class="muted" style="font-size:12px">核心指标 '+esc(cat.marker)+'</span></div>'
  +'<div class="muted" style="font-size:12px;margin-top:3px">'+esc(cat.focus)+'　·　常用 '+esc(cat.meds)+'</div></div>'
  +'<span style="font-size:26px;font-weight:800;color:var(--brand)">'+n+'</span><span class="muted">例</span>'
  +'<button class="btn sm ghost" data-d="'+esc(cat.name)+'" data-act="spec">查看</button></div></div>';}).join('');
 el('v').innerHTML=cards;};
// 专病子页（高血压/糖尿病/血脂异常）——修复子菜单点不进去
P.htn=specPage('高血压专病','2017 ACC/AHA 分级','高血压');
P.dm=specPage('糖尿病专病','ADA 控糖目标','2型糖尿病');
P.lip=specPage('血脂异常专病','2019 ESC/EAS 目标','血脂异常');

// ============ 用药·管理 ============
P.care=async()=>{const d=await api('/api/patients');const unmet=await api('/api/unmet');
 el('title').textContent='用药 · 管理';el('crumb').textContent='未达标 '+unmet.total+' 例';
 const grp={};d.rows.forEach(r=>(r.dx||[]).forEach(x=>{grp[x]=(grp[x]||0)+1}));
 el('v').innerHTML='<div class="card" style="margin-bottom:16px"><div class="hd"><h3>按病种用药覆盖</h3></div><div class="bd">'
  +Object.entries(grp).map(([k,v])=>'<span class="pill on">'+esc(k)+' · '+v+'例</span>').join('')
  +'<div class="alert a-info" style="margin-top:12px"><i>💊</i><div>用药为规范化推荐（PCE 风险 + 病种自动匹配），实际以执业医师医嘱为准。</div></div></div></div>'
  +'<div class="card"><div class="hd"><h3>待干预清单 <span class="tag">LDL 未达标 或 ASCVD 高风险</span></h3></div><div class="bd table-wrap"><table><thead><tr><th>编号</th><th>姓名</th><th>风险</th><th>ASCVD</th><th>LDL(现/目标)</th><th></th></tr></thead><tbody>'
  +unmet.rows.map(r=>'<tr><td>'+r.patient_id+'</td><td><b>'+esc(r.name)+'</b></td><td>'+esc(r.risk)+'</td><td>'+badge(r.ascvd_tier)+'</td><td>'+r.ldl+' / '+r.ldl_goal+'</td><td><button class="btn sm ghost" data-p="'+r.patient_id+'" data-act="detail">方案</button></td></tr>').join('')+'</tbody></table></div></div>';};

// ============ 随访 ============
P.followup=async()=>{const o=await api('/api/followup');const s=await api('/api/patients');
 el('title').textContent='随访管理';el('crumb').textContent='合成任务模拟 · 完成 '+o.done_tasks+'/'+o.total_tasks;
 const hk=Object.entries(o.by_kind).map(([k,v])=>'<tr><td>'+esc(k)+'</td><td>'+v.total+'</td><td>'+v.done+'</td><td>'+Math.round(v.done/(v.total||1)*100)+'%</td><td><div class="bar-wrap"><div class="bar" style="width:'+(v.done/(v.total||1)*100)+'%"></div></div></td></tr>').join('');
 const hp=o.high_risk.map(r=>'<tr><td>'+r.patient_id+'</td><td><b>'+esc(r.name)+'</b></td><td>'+r.age+'</td><td>'+esc(r.htn_grade)+'</td><td>'+badge(r.ascvd_tier)+'</td></tr>').join('');
 el('v').innerHTML='<div class="grid g2">'
  +'<div class="card"><div class="hd"><h3>合成随访任务完成情况</h3></div><div class="bd table-wrap"><table><thead><tr><th>类型</th><th>总数</th><th>完成</th><th>完成率</th><th>进度</th></tr></thead><tbody>'+hk+'</tbody></table></div></div>'
  +'<div class="card"><div class="hd"><h3>随访节奏（按风险）</h3></div><div class="bd"><label class="muted">患者编号</label><select id="fp">'+s.rows.map(r=>'<option>'+r.patient_id+'</option>').join('')+'</select><button class="btn" onclick="plan()" style="margin-top:10px">生成随访计划</button><div id="pp"><div class="empty"><div class="ei">▶</div><div class="et">生成随访计划</div><div class="ed">点击上方按钮生成结果</div></div></div></div></div>'
  +'</div>'
  +'<div class="card" style="margin-top:16px"><div class="hd"><h3>高风险患者（需优先随访）</h3></div><div class="bd table-wrap"><table><thead><tr><th>编号</th><th>姓名</th><th>年龄</th><th>血压分级</th><th>ASCVD</th></tr></thead><tbody>'+hp+'</tbody></table></div></div>'
  +'<div class="card" style="margin-top:16px"><div class="hd"><h3>审核与反馈</h3></div><div class="bd"><p class="muted">单账号模拟：草案 → 审核 → 执行反馈。记录仅存于内存，重启即清空，尚未接通患者端。</p><div id="workflow"></div></div></div>';await loadWorkflow();};
async function loadWorkflow(){const d=await api('/api/followup/workflow');const labels={draft:'待审核',approved:'已审核',rejected:'已拒绝',completed:'已反馈'};
 el('workflow').innerHTML=d.tasks.length?d.tasks.map(t=>'<div class="box" style="margin-top:10px"><b>'+esc(t.patient_id)+' · '+labels[t.status]+'</b><p>'+esc(t.remind)+'</p><div class="muted">'+esc(t.evidence)+' · '+t.audit.length+' 条操作记录</div>'+(t.status==='draft'?'<button class="btn sm" data-task="'+t.id+'" data-decision="approved" onclick="reviewTask(this.dataset.task,this.dataset.decision)">模拟审核通过</button> <button class="btn sm ghost" data-task="'+t.id+'" data-decision="rejected" onclick="reviewTask(this.dataset.task,this.dataset.decision)">拒绝</button>':t.status==='approved'?'<button class="btn sm" data-task="'+t.id+'" onclick="completeTask(this.dataset.task)">记录执行反馈</button>':'')+(t.feedback?'<p>'+esc(t.feedback)+'</p>':'')+'</div>').join(''):'<div class="muted">暂无审核任务，请先生成随访草案。</div>';}
async function reviewTask(id,decision){const note=prompt('填写审核意见（演示，不代表临床审核）');if(note===null)return;try{await api('/api/followup/review',{id,decision,note});await loadWorkflow();}catch(e){alert(e.message);}}
async function completeTask(id){const feedback=prompt('填写执行反馈');if(!feedback)return;try{await api('/api/followup/complete',{id,feedback});await loadWorkflow();}catch(e){alert(e.message);}}
async function plan(){try{const r=await api('/api/followup/plan',{patient_id:el('fp').value});
 el('pp').innerHTML='<div class="alert a-warn"><div><b>随访草案 · 待审核</b><p>'+esc(r.remind)+'</p></div></div>'+r.questions.map(q=>'<div class="stat">· '+esc(q)+'</div>').join('');await loadWorkflow();}catch(e){el('pp').textContent=e.message;}}

// ============ 病历书写（西医 SOAP） ============
P.record=async()=>{el('title').textContent='病历书写 · 西医';el('crumb').textContent='SOAP 结构化 · 自动预填 · 可保存';
 const ps=await api('/api/patients');
 el('v').innerHTML='<div class="grid g2">'
  +'<div class="card"><div class="hd"><h3>新建病历 <span class="tag">SOAP</span></h3></div><div class="bd">'
  +'<div class="filters"><div class="f"><label>患者</label><select id="rcPat">'+ps.rows.map(r=>'<option value="'+esc(r.patient_id)+'">'+esc(r.patient_id)+' · '+esc(r.name)+'</option>').join('')+'</select></div>'
  +'<button class="btn" onclick="prefillRec()">自动预填（读检验）</button></div>'
  +'<label>S · 主观（主诉/病史）</label><textarea id="rcS" rows="3"></textarea>'
  +'<label>O · 客观（体格/检验）</label><textarea id="rcO" rows="3"></textarea>'
  +'<label>A · 评估（诊断/分期/风险）</label><textarea id="rcA" rows="2"></textarea>'
  +'<label>P · 计划（用药/随访/处置）</label><textarea id="rcP" rows="2"></textarea>'
  +'<button class="btn" style="margin-top:10px" onclick="saveRec()">保存病历</button><div id="rcOut"></div></div></div>'
  +'<div class="card"><div class="hd"><h3>病历列表 <span class="tag" id="rcN">0</span></h3></div><div class="bd" id="rcList"><div class="muted">保存后在此查看</div></div></div>'
  +'</div>';};
(function(){let tries=0;const t=setInterval(()=>{const x=el('rcPat');if(x&&x.options&&x.options.length>0&&!x.dataset.bound){x.dataset.bound='1';x.onchange=()=>prefillRec();if(x.value)prefillRec();clearInterval(t);}else if(++tries>30){clearInterval(t);}},250);})();
async function prefillRec(){try{const pid=el('rcPat').value;const d=await api('/api/patient/'+pid);const c=d.care;const pd=d.patient;const la=d.series&&d.series.length?d.series[d.series.length-1]:{};
 const NL=String.fromCharCode(10);
 const dx=(pd.dx||[]).join('、')||'慢性病';
 const meds=((c.meds||[]).map(m=>m.name).join('、'))||'——';
 const sbp=la.sbp,dbp=la.dbp,hba1c=la.hba1c,ldl=la.ldl,egfr=la.egfr;
 const symptom=(sbp&&sbp>=160)?'头晕头痛，血压明显升高':((sbp&&sbp>=140)?'偶有头晕，血压偏高':'无明显不适');
 const recent=((hba1c&&hba1c>=8)?'3个月空腹血糖波动':'近期血压波动');
 // S 主观：主诉/现病史/既往史
 el('rcS').value='【主诉】因'+dx+'，反复头晕/乏力'+((pd.age||'')+'')+'年，近 '+(1+((pd.age||60)%7))+' 周加重。'+NL
  +'【现病史】患者'+pd.age+'岁，'+(pd.gender||'')+'，因'+dx+'复诊。近'+recent+'，'+(symptom)+'。'+NL
  +'【既往史】既往'+dx+'病史'+((pd.age&&pd.age-10)||'')+'年，长期口服降糖/降压/调脂药物；'+((pd.egfr_grade&&pd.egfr_grade.indexOf('G3')>=0)?'肾功能减退史':'无肾病史')+'；否认药物及食物过敏史。';
 // O 客观：体格+辅助检查
 el('rcO').value='【体格检查】T 36.5℃，P 76 次/分，R 18 次/分，BP '+(sbp&&dbp?(sbp+'/'+dbp+' mmHg'):'——')+'。神清，双肺呼吸音清，心律齐，无杂音，双下肢无水肿。'+NL
  +'【辅助检查】HbA1c '+(hba1c??'—')+'%（参考4.0-6.0%）；LDL-C '+(ldl??'—')+' mmol/L（参考<2.6）；eGFR '+(egfr??'—')+' mL/min/1.73m²'+((pd.egfr_grade)?'（'+pd.egfr_grade+'）':'')+'；尿蛋白 '+(pd.up??'—')+' g/L。';
 // A 评估：诊断/分型/风险
 el('rcA').value='【问题列表（待人工审核）】1. '+dx.replace(/、/g,'；')+'；'+(c.bp_grade?('2. 血压规则分级 '+c.bp_grade+'；'):'')+NL
  +'【评估】血脂'+(c.ldl_met?'达标':'未达标')+'；肾功能 '+(pd.egfr_grade||'——')+'；ASCVD '+(c.ascvd&&c.ascvd.risk_pct?(c.ascvd.risk_pct+'%（'+(c.ascvd.tier||'')+'）'):'——')+'。';
 // P 计划：处置
 el('rcP').value='【计划草案（待人工审核）】1. 核对既有用药记录：'+meds+'；2. 核对生活方式与居家监测记录；3. 根据实际病情由医生确认复查项目与时间；4. 如实记录审核修改和后续反馈。';
 el('rcOut').innerHTML='<div class="alert a-ok"><i>✓</i><div>已按最新检验自动预填（SOAP 结构化），可编辑后保存；演示方案供科研教学，非临床处方。</div></div>';}catch(e){el('rcOut').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}
async function saveRec(){try{const r=await api('/api/record/save',{patient_id:el('rcPat').value,S:el('rcS').value,O:el('rcO').value,A:el('rcA').value,P:el('rcP').value});
 el('rcOut').innerHTML='<div class="alert a-ok"><i>✅</i><div>已保存 '+esc(r.record.id)+'　'+esc(r.hint)+'</div></div>';loadRecList(el('rcPat').value);}catch(e){el('rcOut').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}
async function loadRecList(pid){try{const d=await api('/api/record?pid='+encodeURIComponent(pid));const tag=el('rcN');if(tag)tag.textContent=d.records.length;
 const list=el('rcList');if(!list)return;
 list.innerHTML=d.records.length?d.records.map(r=>'<div class="box" style="margin-bottom:10px"><div style="display:flex;justify-content:space-between"><b>'+esc(r.id)+'</b><span class="muted">'+esc(r.date)+'</span></div><div class="stat">S：'+esc(r.S)+'</div><div class="stat">O：'+esc(r.O)+'</div><div class="stat">A：'+esc(r.A)+'</div><div class="stat">P：'+esc(r.P)+'</div></div>').join(''):'<div class="muted">暂无病历</div>';}catch(e){el('rcList').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}

// ============ 问卷管理 ============
let QN_CACHE=[], QB_CACHE=[];
P.question=async()=>{const d=await api('/api/question');QN_CACHE=d.questionnaires;QB_CACHE=d.bank;
 el('title').textContent='问卷管理';el('crumb').textContent='规则组卷 · 试题库 · 演示量表 · 答题记录';
 // 规则组卷卡片
 const grp='<div class="card" style="margin-bottom:16px"><div class="hd"><h3>规则组卷 <span class="tag">按病种/标签筛选</span></h3></div><div class="bd">'
  +'<div class="filters"><div class="f"><label>目标病种</label><select id="gdis"><option value="">自动</option><option>高血压</option><option>糖尿病</option><option>血脂异常</option></select></div>'
  +'<div class="f"><label>题量</label><select id="gn"><option value="5">5 题</option><option value="8">8 题</option><option value="10">10 题</option></select></div>'
  +'<div class="f"><label>对象</label><input id="gpat" value="C0001" style="width:100px"></div>'
  +'</div><button class="btn" onclick="genQ()">按规则生成问卷</button><div id="gqout"><div class="empty"><div class="ei">📋</div><div class="et">规则组卷</div><div class="ed">选择病种与题量，按本地题库规则生成一套演示问卷</div></div></div></div></div>';
 const tags=d.tags.map(t=>'<div class="kpi" style="padding:14px"><div class="row"><div class="k">'+esc(t.name)+'</div><div class="muted" style="font-size:12px">'+t.n+' 题</div></div><div class="sub">'+esc(t.desc)+'</div></div>').join('');
 el('v').innerHTML=grp
  +'<div class="card" style="margin-bottom:16px"><div class="hd"><h3>量表标签 <span class="tag">'+d.tags.length+'</span></h3></div><div class="bd"><div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:12px">'+tags+'</div></div></div>'
  +'<div class="grid g2">'
  +'<div class="card"><div class="hd"><h3>试题库 <span class="tag">'+d.bank_n+' 题</span></h3></div><div class="bd table-wrap"><table><thead><tr><th>编号</th><th>题目</th><th>标签</th><th>标准</th></tr></thead><tbody>'
  +d.bank.map(b=>'<tr><td>'+esc(b.code)+'</td><td>'+esc(b.stem)+'</td><td><span class="pill on">'+esc(b.tag)+'</span></td><td>'+esc(b.stand)+'</td></tr>').join('')+'</tbody></table></div></div>'
  +'<div class="card"><div class="hd"><h3>问卷库 <span class="tag">'+d.q_n+'</span></h3></div><div class="bd table-wrap"><table><thead><tr><th>问卷</th><th>题数</th><th>频次</th><th>对象</th><th></th></tr></thead><tbody>'
  +d.questionnaires.map(q=>'<tr><td><b>'+esc(q.name)+'</b><div class="muted">'+esc((q.tags||[]).join('、'))+'</div></td><td>'+q.n+'</td><td>'+esc(q.freq)+'</td><td>'+esc(q.target)+'</td><td><button class="btn sm" data-q="'+esc(q.code)+'" data-act="answer">下发·答题</button></td></tr>').join('')+'</tbody></table></div></div>'
  +'</div>'
  +'<div class="grid g2" style="margin-top:16px">'
  +'<div class="card"><div class="hd"><h3>演示问卷作答 <span class="tag">规则计分</span></h3></div><div class="bd"><div id="qa"></div><div class="muted">这些题目为功能演示，不是标准临床量表。</div></div></div>'
  +'<div class="card"><div class="hd"><h3>答题记录 · 管理端 <span class="tag">'+d.answers_n+' 份</span></h3></div><div class="bd table-wrap"><table><thead><tr><th>记录</th><th>患者</th><th>问卷</th><th>得分</th><th>时间</th><th>状态</th></tr></thead><tbody>'
  +(d.answers.length?d.answers.map(a=>'<tr><td>'+esc(a.id)+'</td><td>'+esc(a.patient_id)+'</td><td>'+esc(a.question)+'</td><td>'+esc(String(a.score)||'—')+'</td><td>'+esc(a.submitted_at||'')+'</td><td><span class="badge b-ok">'+esc(a.status||'已提交')+'</span></td></tr>').join(''):'<tr><td colspan="6" class="t-blank">暂无答题记录</td></tr>')
  +'</tbody></table></div></div>'
  +'</div>';};

// 打开某问卷的答题表单
function openAnswer(qcode){const q=(QN_CACHE||[]).find(x=>x.code===qcode)||{name:qcode,n:8};
 const bank=(QB_CACHE||[]).slice(0,Math.min(q.n||8,8));
 const form='<label class="muted">患者编号</label><input id="aqP" placeholder="如 C0001" value="C0001">'
  +bank.map((b,i)=>'<div style="padding:8px 0;border-bottom:1px solid #eef1f7"><div class="stat"><b>'+esc(b.code)+'</b> '+esc(b.stem)+'</div><div style="display:flex;gap:6px;margin-top:6px">'
  +('<span class="pill" data-ok="1" onclick="pickAns(this)">达标</span><span class="pill" onclick="pickAns(this)">未达标</span><span class="pill" onclick="pickAns(this)">不确定</span>')
  +'</div><input type="hidden" class="ans" data-code="'+esc(b.code)+'" value=""></div>').join('')
  +'<button class="btn" onclick="submitAns()" style="margin-top:10px">提交</button><div id="aqOut"></div>';
 el('qa').setAttribute('data-q',qcode);
 el('qa').innerHTML='<div class="box" style="margin-bottom:8px"><b>'+esc(q.name)+'</b>　<span class="muted">'+bank.length+' 题 · 自编演示问卷，非标准临床量表</span></div>'+form+'<div class="alert a-info" style="margin-top:8px"><i>📋</i><div>逐题作答后保存到本地；得分仅供功能演示。</div></div>';}
function pickAns(elx){elx.parentNode.querySelectorAll('.pill').forEach(p=>p.classList.remove('on'));elx.classList.add('on');
 elx.parentNode.parentNode.querySelector('.ans').value=elx.dataset.ok==='1'?'1':(elx.textContent==='未达标'?'0':'0.5');}
async function submitAns(){try{
 if([...document.querySelectorAll('.ans')].some(a=>a.value===''))throw new Error('请完成全部题目后提交');
 const answers=[...document.querySelectorAll('.ans')].map(a=>({code:a.dataset.code,score:parseFloat(a.value||'0')}));
 const r=await api('/api/question/submit',{patient_id:el('aqP').value,question:el('qa').getAttribute('data-q')||'',answers});
 el('aqOut').innerHTML='<div class="alert a-ok" style="margin-top:10px"><i>✅</i><div>已提交：'+esc(r.record.id)+'，得分 '+esc(String(r.record.score))+'　'+esc(r.hint)+'</div></div>';
 setTimeout(()=>P.question(),1200);
}catch(e){el('aqOut').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}
// 规则组卷：按病种/标签从题库抽题，生成可答题表单
function genQ(){const dis=el('gdis').value;const n=+el('gn').value;const pat=el('gpat').value||'C0001';
 const bank=(QB_CACHE||[]).slice();
 // 按病种映射标签优先级
 const tagMap={'高血压':['高血压','睡眠','情绪'],'糖尿病':['糖尿病','情绪','睡眠'],'血脂异常':['血脂','情绪','睡眠']};
 const pref=tagMap[dis]||[];
 // A 1：优先命中病种标签
 let picked=[];
 pref.forEach(tag=>{const hit=bank.find(b=>b.tag===tag&&!picked.includes(b));if(hit)picked.push(hit);});
 // A2：按病种关键词匹配题干
 if(dis){bank.forEach(b=>{if(picked.length>=n)return;if(!picked.includes(b)&&b.stand.includes(dis))picked.push(b);});}
 // A3：补齐
 bank.forEach(b=>{if(picked.length>=n)return;if(!picked.includes(b))picked.push(b);});
 picked=picked.slice(0,n);
 const form='<label class="muted">患者编号</label><input id="aqP" value="'+esc(pat)+'">'
  +picked.map(b=>'<div style="padding:8px 0;border-bottom:1px solid var(--line2)"><div class="stat"><b>'+esc(b.code)+'</b> '+esc(b.stem)+'</div><div style="display:flex;gap:6px;margin-top:6px">'
  +'<span class="pill" data-ok="1" onclick="pickAns(this)">达标</span><span class="pill" onclick="pickAns(this)">未达标</span><span class="pill" onclick="pickAns(this)">不确定</span></div>'
  +'<input type="hidden" class="ans" data-code="'+esc(b.code)+'" value=""></div>').join('')
  +'<button class="btn" onclick="submitAns()" style="margin-top:10px">提交评分</button><div id="aqOut"></div>';
 el('qa').setAttribute('data-q','RULE-'+dis);
 el('gqout').innerHTML='<div class="box" style="margin-top:10px"><b>已按规则生成一套「'+(dis||'通用')+'」演示问卷（'+picked.length+' 题）</b><div class="muted">可在当前页面继续完成功能演示</div></div></div>';
 // 渲染到答题区
 el('qa').innerHTML='<div class="box" style="margin-bottom:8px"><b>AI 问卷 · '+(dis||'通用')+'</b>　<span class="muted">'+picked.length+' 题</span></div>'+form
  +'<div class="alert a-info" style="margin-top:8px"><i>🤖</i><div>由 AI 按病种/标签从量表库自动组卷，作答后自动评分进入答题记录。</div></div>';
}

// ============ 菜品管理 ============
P.dish=async()=>{const d=await api('/api/dishes');el('title').textContent='营养·菜品库';el('crumb').textContent=d.total+' 款 · 多维筛选';
 el('v').innerHTML=
  '<div class="card" style="margin-bottom:16px"><div class="bd"><div class="filters" style="margin-bottom:0">'
  +'<div style="font-size:14px;font-weight:700;color:var(--text);margin-bottom:4px">为患者配置食谱</div><div class="f"><label>选择患者</label><select id="rpat" style="width:180px"></select></div><button class="btn" onclick="genRecipe()">按病种智能配餐</button></div>'
  +'<div id="recipeOut"><div class="empty"><div class="ei">🍱</div><div class="et">为患者配置一日食谱</div><div class="ed">选择患者，自动生成早/午/晚/加餐</div></div></div></div></div>'
  +'<div class="card" style="margin-bottom:16px"><div class="hd"><h3>营养库筛选</h3></div><div class="bd">'
  +'<div class="filters">'
  +'<div class="f"><label>搜索</label><input id="dkw" placeholder="菜品名/功效/分类"></div>'
  +'<div class="f"><label>适宜病种</label><select id="ddis"><option value="">全部</option><option>高血压</option><option>糖尿病</option><option>血脂异常</option><option>肾脏病</option></select></div>'
  +'<div class="f"><label>热量上限</label><select id="dkcal"><option value="">不限</option><option value="80">≤80</option><option value="120">≤120</option><option value="160">≤160</option></select></div>'
  +'<div class="f"><label>钠上限(mg)</label><select id="dna"><option value="">不限</option><option value="100">≤100</option><option value="150">≤150</option></select></div>'
  +'</div>'
  +'<div class="stat" style="margin:4px 0 8px">营养标签（可多选）</div><div id="dtags"></div>'
  +'<div class="muted" id="dcnt" style="margin-top:10px"></div></div></div>'
  +'<div class="card"><div class="hd"><h3>菜品库</h3></div><div class="bd"><div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px" id="db"></div></div></div>';
 const all=d.items;
 let tagSel=new Set();
 // 标签选择
 el('dtags').innerHTML=d.tags.map(t=>'<span class="pill'+(tagSel.has(t)?' on':'')+'" data-t="'+esc(t)+'">'+esc(t)+'</span>').join('');
 document.querySelectorAll('#dtags .pill').forEach(p=>p.onclick=()=>{const t=p.dataset.t;if(tagSel.has(t))tagSel.delete(t);else tagSel.add(t);p.classList.toggle('on');apply();});
 const render=x=>'<div class="kpi" style="padding:14px;cursor:default"><div class="row"><div class="k">'+esc(x.name)+'</div></div><div class="sub">'+esc(x.desc)+'</div><div class="divider"></div>'
  +'<div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:4px">'+x.tags.map(t=>'<span class="pill" style="margin:1px;font-size:11px">'+esc(t)+'</span>').join('')+'</div>'
  +'<div style="margin-top:8px;font-size:12px;color:var(--text2)">热量 <b>'+x.kcal+'</b> · 蛋白 <b>'+x.protein+'</b>g · 脂肪 '+x.fat+'g<br>碳水 '+x.carb+'g · 钠 '+x.sodium+'mg</div>'
  +'<div class="muted" style="margin-top:6px">适宜：'+esc(x.suitable)+'</div></div>';
 function apply(){const kw=(el('dkw').value||'').toLowerCase(),dis=el('ddis').value,kcal=el('dkcal').value,na=el('dna').value;
  const rows=all.filter(x=>{
   if(kw && !(x.name+' '+x.desc+' '+x.tags.join()).toLowerCase().includes(kw))return false;
   if(dis && !(x.suitable||'').includes(dis))return false;
   if(kcal && x.kcal>+kcal)return false;
   if(na && x.sodium>+na)return false;
   if(tagSel.size && ![...tagSel].every(t=>x.tags.includes(t)))return false;
   return true;});
  el('db').innerHTML=rows.map(render).join('')||'<div class="empty"><div class="ei">🍽</div><div class="et">无匹配菜品</div><div class="ed">调整筛选条件再试</div></div>';
  el('dcnt').textContent='共 '+rows.length+' 款 / '+d.total+' 款';}
 el('dkw').oninput=apply;el('ddis').onchange=apply;el('dkcal').onchange=apply;el('dna').onchange=apply;
 apply();
 // 填充患者下拉
 try{const ps=await api('/api/patients');const sel=el('rpat');if(sel&&ps.rows){sel.innerHTML=ps.rows.map(r=>'<option value="'+esc(r.patient_id)+'">'+esc(r.patient_id)+' · '+esc(r.name)+'</option>').join('');}}catch(e){}};
// 为患者生成食谱（按病种）
async function genRecipe(){const sel=el('rpat');const pid=sel?sel.value:'';if(!pid){alert('请先选择患者');return;}
 el('recipeOut').innerHTML='<div class="muted"><span class="spinner"></span>AI 正在按病种配餐…</div>';
 try{const r=await api('/api/recipe?pid='+encodeURIComponent(pid));
  const items=r.items.map((it,i)=>{const tags=(it.tags||[]).map(t=>'<span class="pill" style="margin:1px;font-size:11px">'+esc(t)+'</span>').join('');return '<div class="kpi" data-ridx="'+i+'" style="padding:12px;position:relative"><div style="display:flex;justify-content:space-between;align-items:center"><span class="pill" style="font-size:11px">'+esc(it.slot)+'</span><button class="btn sm ghost" style="padding:2px 8px;font-size:11px" onclick="rmMeal('+i+')">删除</button></div>'
   +'<input class="meal-dish" data-ridx="'+i+'" value="'+esc(it.dish)+'" style="width:100%;margin:6px 0 3px;padding:6px 8px;font-size:13px" placeholder="菜名">'
   +'<div style="display:flex;align-items:center;gap:6px;font-size:12px"><span class="muted">热量</span><input class="meal-kcal" data-ridx="'+i+'" type="number" value="'+(it.kcal||0)+'" style="width:70px;padding:4px 6px;font-size:12px"><span class="muted">kcal</span></div>'
   +'<div class="muted" style="font-size:11.5px;margin-top:4px">'+esc(it.desc||'')+'</div>'
   +'<div style="display:flex;flex-wrap:wrap;gap:3px;margin-top:5px">'+tags+'</div></div>';}).join('');
  el('recipeOut').innerHTML='<div class="muted" style="margin:8px 0">患者 '+esc(r.name)+'（'+esc(r.patient_id)+'）· 合并：'+esc(r.dx.join('、'))+'　合计 <b id="rcTotal">'+r.total_kcal+'</b> kcal</div>'
   +'<div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:10px">'+items+'</div>'
   +'<div class="toolbar" style="margin-top:10px"><button class="btn sm" onclick="addMeal()">+ 添加餐次</button><button class="btn" data-save="'+esc(r.patient_id)+'">保存配餐</button><span class="muted">可编辑后保存，將同步到患者详情</span></div>'
   +'<div class="alert a-info" style="margin-top:8px"><i>🍱</i><div>'+esc(r.tip)+'</div></div>';window._recItems=r.items;}catch(e){el('recipeOut').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}
window.rmMeal=function(i){if(!window._recItems)return;window._recItems.splice(i,1);genRecipeReRender();};
window.addMeal=function(){if(!window._recItems)return;window._recItems.push({slot:'加餐',dish:'',kcal:0,desc:'',tags:[]});genRecipeReRender();};
function genRecipeReRender(){var items=(window._recItems||[]).map((it,i)=>{var tags=(it.tags||[]).map(t=>'<span class="pill" style="margin:1px;font-size:11px">'+esc(t)+'</span>').join('');return '<div class="kpi" data-ridx="'+i+'" style="padding:12px"><div style="display:flex;justify-content:space-between;align-items:center"><span class="pill" style="font-size:11px">'+esc(it.slot)+'</span><button class="btn sm ghost" style="padding:2px 8px;font-size:11px" onclick="rmMeal('+i+')">删除</button></div><input class="meal-dish" data-ridx="'+i+'" value="'+esc(it.dish)+'" style="width:100%;margin:6px 0 3px;padding:6px 8px;font-size:13px" placeholder="菜名"><div style="display:flex;align-items:center;gap:6px;font-size:12px"><span class="muted">热量</span><input class="meal-kcal" data-ridx="'+i+'" type="number" value="'+(it.kcal||0)+'" style="width:70px;padding:4px 6px;font-size:12px"><span class="muted">kcal</span></div><div class="muted" style="font-size:11.5px;margin-top:4px">'+esc(it.desc||'')+'</div><div style="display:flex;flex-wrap:wrap;gap:3px;margin-top:5px">'+tags+'</div></div>';}).join('');
 var box=el('recipeOut');if(!box)return;var head=box.querySelector('.grid')?box.querySelector('.grid').previousSibling:null;
 var grid=box.querySelector('.grid');if(grid)grid.innerHTML=items;var tot=(window._recItems||[]).reduce((a,x)=>a+(+x.kcal||0),0);var tc=el('rcTotal');if(tc)tc.textContent=tot;}
async function saveRecipe(pid){if(!window._recItems)return;var items=(window._recItems||[]).map(function(x,i){var d=document.querySelector('.meal-dish[data-ridx="'+i+'"]');var k=document.querySelector('.meal-kcal[data-ridx="'+i+'"]');return {slot:x.slot,dish:d?d.value:x.dish,kcal:k?(+k.value||0):x.kcal,desc:x.desc,tags:x.tags};});
 var r=await api('/api/recipe/save',{patient_id:pid,items:items,total_kcal:items.reduce((a,x)=>a+(+x.kcal||0),0)});alert(r.hint||'已保存');}

// ============ 中医调养 ============
P.tcm=async()=>{const pc=await api('/api/patients');el('title').textContent='中医调养';el('crumb').textContent='辅助 · 不参与风险与用药决策';
 const dist={};pc.rows.forEach(r=>{const c=r.constitution||'未知';dist[c]=(dist[c]||0)+1;});
 el('v').innerHTML='<div class="card" style="margin-bottom:16px"><div class="hd"><h3>人群体质分布</h3></div><div class="bd">'+donut(Object.entries(dist))+'</div></div>'
  +'<div class="card"><div class="hd"><h3>体质调理</h3></div><div class="bd table-wrap"><table><thead><tr><th>体质</th><th>人数</th><th>食疗建议</th></tr></thead><tbody>'
  +Object.entries(dist).map(([c,n])=>'<tr><td><b>'+esc(c)+'</b></td><td>'+n+'</td><td>'+esc(({痰湿质:"清淡少油，多食冬瓜、薏米、荷叶，少甜腻",阳虚质:"温补助阳，适量羊肉、生姜、桂圆",阴虚质:"滋阴润燥，百合、银耳、枸杞",气虚质:"健脾益气，山药、南瓜、小米",血瘀质:"活血化瘀，山楂、黑木耳、桃仁",湿热质:"清热利湿，绿豆、冬瓜、赤小豆",平和质:"饮食均衡"})[c]||'饮食均衡')+'</td></tr>').join('')+'</tbody></table>'
  +'<div class="alert a-info" style="margin-top:12px"><i>🌿</i><div>中医体质为人群分布模拟，正式版需对接体质辨识量表；中医仅辅助，不用于风险与用药判断。</div></div></div></div>';};

// ============ AI 综合 ============
P.ai=async()=>{el('title').textContent='AI 综合';el('crumb').textContent='患者方案 / 问答 / 队列洞察';
 const ins=await api('/api/ai/insights');
 const s=await api('/api/patients');
 const insightCards=ins.insights.map(i=>'<div class="ai-item lv-'+i.level+'"><div class="t"><span class="avatar-b">AI</span>'+esc(i.title)+' <span class="badge '+(i.level==='高'?'b-bad':(i.level==='中'?'b-warn':'b-ok'))+'">'+esc(i.level)+'</span></div><div class="x">'+esc(i.text)+'</div><div class="y">依据：'+esc(i.basis)+'</div></div>').join('');
 el('v').innerHTML=
  '<div class="card ai" style="margin-bottom:16px"><div class="hd"><h3>队列 AI 洞察 <span class="tag" style="background:#2563eb;color:#fff">'+(ins.n)+' 位患者</span></h3></div><div class="bd">'+insightCards+'<div class="muted" style="color:#8fa8c8;margin-top:8px">'+esc(ins.disclaimer)+'</div></div></div>'
  +'<div class="grid g2">'
  +'<div class="card"><div class="hd"><h3>患者智能管理方案</h3></div><div class="bd"><label class="muted">患者</label><select id="ap">'+s.rows.map(r=>'<option>'+r.patient_id+'</option>').join('')+'</select><button class="btn" style="margin-top:10px" onclick="aiPatient()">生成方案</button><div id="apout"><div class="empty"><div class="ei">▶</div><div class="et">生成患者管理方案</div><div class="ed">点击上方按钮生成结果</div></div></div></div></div>'
  +'<div class="card"><div class="hd"><h3>AI 知识问答</h3></div><div class="bd"><input id="aq" placeholder="问：高血压限盐多少？LDL目标？"><button class="btn" style="margin-top:10px" onclick="aiAsk()">提问</button><div id="aqout"><div class="empty"><div class="ei">▶</div><div class="et">AI 知识问答</div><div class="ed">点击上方按钮生成结果</div></div></div></div></div>'
  +'</div>';};
async function aiPatient(){try{el('apout').innerHTML='<div class="muted"><span class="spinner"></span>AI 正在生成…</div>';const r=await api('/api/ai/patient?pid='+el('ap').value);
 let html='<div class="alert a-info" style="margin-top:8px"><i>AI</i><div>'+esc(r.summary)+'</div></div>'+r.items.map(it=>'<div class="stat"><b>'+esc(it.title)+'</b>：'+esc(it.act)+'</div>').join('');
 if(r.narrative)html+='<div class="divider"></div><div class="box" style="margin-top:10px">'+md(r.narrative.text)+(r.narrative.ref?'<div class="muted" style="margin-top:6px">'+esc(r.narrative.ref)+'</div>':'')+'</div>';
 html+='<div class="muted" style="margin-top:6px">'+esc(r.disclaimer)+'</div>';
 el('apout').innerHTML=html;}catch(e){el('apout').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}
async function aiAsk(){try{el('aqout').innerHTML='<div class="muted"><span class="spinner"></span>AI 正在生成…</div>';const r=await api('/api/ai/ask?q='+encodeURIComponent(el('aq').value));
 el('aqout').innerHTML='<div class="box" style="margin-top:8px">'+md(r.answer)+(r.ref?'<div class="muted" style="margin-top:6px">来源：'+esc(r.ref)+'</div>':'')+'</div><div class="muted" style="margin-top:4px">'+esc(r.disclaimer)+'</div>';}catch(e){el('aqout').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}

// ============ 科研统计 ============
P.research=async()=>{el('title').textContent='科研统计';el('crumb').textContent='队列与检验 · 问卷聚合';
 const sv=await api('/api/research/survey');
 el('v').innerHTML='<div class="card"><div class="hd"><h3>队列筛选</h3></div><div class="bd"><div class="filters">'
  +'<div class="f"><label>性别</label><select id="stg"><option value="">全部</option><option>男</option><option>女</option></select></div>'
  +'<div class="f"><label>病种</label><select id="stdx"><option value="">全部</option><option>高血压</option><option>2型糖尿病</option><option>血脂异常</option><option>高尿酸血症</option></select></div>'
  +'<div class="f"><label>风险</label><select id="str"><option value="">全部</option><option>低</option><option>中</option><option>高</option></select></div>'
  +'</div><button class="btn" onclick="runStats()">执行统计</button><div id="so"><div class="empty"><div class="ei">▶</div><div class="et">执行统计</div><div class="ed">点击上方按钮生成结果</div></div></div>'
  +'<div class="divider"></div><div class="stat">队列统计图（随筛选实时刷新）</div><img id="cohortPlot" src="/api/research/cohort_plot" style="width:100%;border-radius:8px;margin-top:8px" alt="队列统计图"></div></div>'
  +'<div class="card" style="margin-top:16px"><div class="hd"><h3>问卷答题聚合 <span class="tag">'+sv.total+' 份</span></h3></div><div class="bd">'
  +(sv.empty?'<div class="muted"><div class="empty"><div class="ei">📋</div><div class="et">暂无问卷答题</div><div class="ed">请先到「问卷管理」下发并答题，提交后此处自动聚合统计。</div></div></div>'
   :'<div class="grid g2"><div class="table-wrap"><table><thead><tr><th>问卷</th><th>份数</th><th>均分</th><th>得分比例（非临床达标率）</th></tr></thead><tbody>'
    +sv.by_question.map(r=>'<tr><td>'+esc(r.question)+'</td><td>'+r.n+'</td><td>'+r.avg_score+'</td><td>'+r.pass_rate+'%</td></tr>').join('')+'</tbody></table></div>'
    +'<div><div class="stat">总均分：<b>'+sv.overall_avg+'</b></div>'
    +(sv.total?('<img src="/api/research/survey_plot?v='+sv.total+'" style="width:100%;border-radius:8px" alt="问卷统计图">'):'')
    +'</div></div>')
  +'</div></div>';};
async function runStats(){try{const s=await api('/api/stats?gender='+encodeURIComponent(el('stg').value)+'&dx='+encodeURIComponent(el('stdx').value)+'&risk='+encodeURIComponent(el('str').value));
 const box=(t,o)=>o&&o.n?'<div class="stat"><b>'+esc(t)+'</b>　n='+o.n+'　均值 '+o.mean+'　中位 '+o.median+'　std '+o.std+'</div>':'';
 let g='<div class="card" style="margin-top:14px"><div class="hd"><h3>样本 n='+s.n+'</h3></div><div class="bd">'+box('收缩压',s.describe_sbp)+box('HbA1c',s.describe_hba1c)+box('LDL-C',s.describe_ldl)+'</div></div>';
 if(s.group_compare&&s.group_compare.t!==undefined)g+='<div class="card" style="margin-top:14px"><div class="hd"><h3>组间比较（男 vs 女血压）</h3></div><div class="bd"><div class="alert a-info">'+esc(s.group_compare.method||'Welch t')+'</div><div class="stat">t='+s.group_compare.t+'　p='+s.group_compare.p+'</div></div></div>';
 if(s.chi2&&s.chi2.chi2!==undefined)g+='<div class="card" style="margin-top:14px"><div class="hd"><h3>卡方独立性（血压≥140 × LDL未达标）</h3></div><div class="bd"><div class="stat">χ²='+s.chi2.chi2+'　p='+s.chi2.p+'</div></div></div>';
 el('so').innerHTML=g||'<div class="muted">无样本</div>';const cp=document.getElementById('cohortPlot');if(cp){cp.src='/api/research/cohort_plot?gender='+encodeURIComponent(el('stg').value)+'&dx='+encodeURIComponent(el('stdx').value)+'&risk='+encodeURIComponent(el('str').value)+'&t='+Date.now();}}catch(e){el('so').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}

// ============ 算法依据 ============
P.algo=async()=>{const g=await api('/api/guidelines');el('title').textContent='规则与文献依据';el('crumb').textContent='公开方程和指南 · 适用范围待核验';
 el('v').innerHTML='<div class="card" style="margin-bottom:16px"><div class="hd"><h3>本平台采用的验证模型</h3></div><div class="bd">'+g.map(a=>'<div class="alert a-info"><i>📐</i><div><b>'+esc(a.name)+'</b>（'+esc(a.model)+'）<br><span class="muted">'+esc(a.ref)+'</span><br>用途：'+esc(a.use)+'</div></div>').join('')+'</div></div>'
  +'<div class="card"><div class="hd"><h3>PCE 计算器（交互）</h3></div><div class="bd"><div class="filters">'
  +'<div class="f"><label>年龄</label><input id="ca" type="number" value="55"></div>'
  +'<div class="f"><label>性别</label><select id="cs"><option value="M">男</option><option value="F">女</option></select></div>'
  +'<div class="f"><label>种族</label><select id="cr"><option value="B">非裔</option><option value="W">白/其他</option></select></div>'
  +'<div class="f"><label>总胆固醇</label><input id="ct" type="number" value="213"></div>'
  +'<div class="f"><label>HDL</label><input id="ch" type="number" value="50"></div>'
  +'<div class="f"><label>收缩压</label><input id="csb" type="number" value="120"></div>'
  +'<div class="f"><label>治疗</label><select id="ctr"><option value="0">未治疗</option><option value="1">已治疗</option></select></div>'
  +'<div class="f"><label>吸烟</label><select id="csm"><option value="0">否</option><option value="1">是</option></select></div>'
  +'<div class="f"><label>糖尿病</label><select id="cda"><option value="0">否</option><option value="1">是</option></select></div>'
  +'</div><button class="btn" onclick="calc()">计算 ASCVD</button><div id="co"><div class="empty"><div class="ei">▶</div><div class="et">计算 ASCVD</div><div class="ed">点击上方按钮生成结果</div></div></div></div></div>';};
async function calc(){try{const r=await api('/api/ascvd',{age:el('ca').value,sex:el('cs').value,race:el('cr').value,tc:el('ct').value,hdl:el('ch').value,sbp:el('csb').value,treated:el('ctr').value==='1',smoker:el('csm').value==='1',diabetic:el('cda').value==='1'});
 el('co').innerHTML='<div class="kpi"><div class="top"><div><div class="k">10年 ASCVD</div><div class="v">'+r.risk_pct+'<span class="unit">%</span></div></div><div class="ic" style="background:#ef4444">'+IC.ascvd+'</div></div><div class="sub">'+esc(r.tier)+'</div></div>'
  +'<div class="alert '+(r.risk_pct>=7.5?'a-warn':'a-ok')+'"><i>'+(r.risk_pct>=7.5?'⚠':'✓')+'</i><div>'+(r.valid_age?'':'年龄超出40-79，结果仅科研参考；')+esc(r.note)+'</div></div>'
  +'<div class="muted">S0='+r.S0+' · 线性预测子 '+r.linear_predictor+'</div>';}catch(e){el('co').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}

// ============ 数字资产：知识库 ============
P.knowledge=async()=>{const d=await api('/api/knowledge/cats');el('title').textContent='数字资产 · 知识库';el('crumb').textContent='分类检索';
 const tabs=d.map((c,i)=>'<span class="tab'+(i===0?' on':'')+'" data-i="'+i+'">'+esc(c.cat)+'</span>').join('');
 el('v').innerHTML='<div class="card"><div class="hd"><h3>知识分类</h3></div><div class="bd"><div class="tabs">'+tabs+'</div><div id="kb"></div>'
  +'<div class="divider"></div><h3 style="font-size:14px;margin:6px 0">知识检索</h3><div class="toolbar"><input id="kq" placeholder="输入关键词检索知识条目" style="width:300px"><button class="btn sm" onclick="ksearch()">检索</button></div><div id="ko" style="margin-top:10px"></div></div></div>';
 const show=i=>{const c=d[i];el('kb').innerHTML='<div class="muted" style="margin-bottom:8px">'+esc(c.cat)+' · '+c.items.length+' 项</div><div>'+c.items.map(x=>'<span class="pill">'+esc(x)+'</span>').join('')+'</div>';};
 show(0);document.querySelectorAll('#v .tab').forEach(t=>t.onclick=()=>{document.querySelectorAll('#v .tab').forEach(x=>x.classList.remove('on'));t.classList.add('on');show(+t.dataset.i);});};
async function ksearch(){try{const s=await api('/api/knowledge/search?q='+encodeURIComponent(el('kq').value));
 el('ko').innerHTML=s.hits.length?s.hits.map(h=>'<div class="stat" style="padding:6px 0;border-bottom:1px solid #eef1f7"><span class="pill on">'+esc(h.category)+'</span> '+esc(h.text)+'</div>').join(''):'<div class="muted">无匹配</div>';}catch(e){el('ko').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}

// ============ 数字资产：中西医知识图谱（交互式） ============
let KG=null, KGSIM=null, KGEXPANDED=new Set();
P.kgraph=async()=>{const g=await api('/api/knowledge/graph');KG=g;el('title').textContent='数字资产 · 中西医知识图谱';el('crumb').textContent='点击证型逐层展开 · 滚轮缩放/平移 · '+g.stats.nodes+' 节点 / '+g.stats.edges+' 边';
 const cc={'证型':'#2563eb','方剂':'#0ea5e9','治法':'#8b5cf6','症状':'#16a34a','舌象':'#f59e0b','脉象':'#ef4444','西医诊断':'#0ea5e9','检查':'#14b8a6','治则':'#d97706'};
 el('v').innerHTML='<div class="grid" style="grid-template-columns:2.2fr 1fr;gap:16px">'
  +'<div class="card"><div class="hd"><h3>中西医知识图谱 <span class="tag">完整图谱 · 点击聚焦</span><div style="margin-left:auto;display:flex;gap:6px"><button class="btn sm ghost" id="kgModeBtn" onclick="kgToggleMode()">🔍 聚焦</button><button class="btn sm ghost" onclick="kgReset()">重置</button></div></h3></div>'
  +'<div class="bd" style="padding:0;overflow:hidden;border-radius:0 0 12px 12px;position:relative">'
  +'<div style="position:absolute;top:12px;right:12px;z-index:5;display:flex;gap:6px">'
  +'<button class="btn sm ghost" onclick="kgZoom(1.3)">＋</button><button class="btn sm ghost" onclick="kgZoom(0.7)">－</button><button class="btn sm ghost" onclick="kgFit()">适合</button></div>'
  +'<div class="muted" style="position:absolute;bottom:10px;left:12px;z-index:5;font-size:11px;color:var(--text3)">🔍 滚轮缩放 · 拖拽平移 · 点击证型展开其关联 · 拖动节点可微调</div>'
  +'<svg id="kgsvg" viewBox="0 0 1200 620" preserveAspectRatio="xMidYMid meet" style="width:100%;height:600px;cursor:grab;background:var(--soft)"></svg></div></div>'
  +'<div class="card"><div class="hd"><h3>关联详情</h3></div><div class="bd" id="kgdetail"><div class="muted">点击图中证型节点，逐层展开它的方剂/治法/要素关联。</div>'
  +'<div class="divider"></div><div class="muted">图谱构成</div>'+donut(Object.entries(g.stats.nodes_by_type))+'</div></div>'
  +'</div>';
 buildKGSvg(g, cc);};
// 知识图谱悬浮标签
const kgTip=()=>{let t=document.getElementById('kgtip');if(!t){t=document.createElement('div');t.id='kgtip';t.style.cssText='position:fixed;pointer-events:none;z-index:9999;background:rgba(15,23,42,.95);color:#eef2fc;border:1px solid rgba(130,170,230,.35);border-radius:8px;padding:6px 10px;font-size:12px;box-shadow:0 8px 24px rgba(0,0,0,.4);transform:translate(-50%,-115%);white-space:nowrap';document.body.appendChild(t);}return t;};
function showKgTip(ev,d){const t=kgTip();const deg=(window.KGADJ&&window.KGADJ[d.id]||[]).length;t.innerHTML='<b>'+esc(d.label)+'</b> <span style="color:#8fb0e8">'+esc(d.type)+'</span>'+(deg?' · '+deg+' 关联':'');t.style.left=ev.clientX+'px';t.style.top=ev.clientY+'px';t.style.display='block';}
function moveKgTip(ev){const t=kgTip();t.style.left=ev.clientX+'px';t.style.top=ev.clientY+'px';}
function hideKgTip(){const t=document.getElementById('kgtip');if(t)t.style.display='none';}
function buildKGSvg(g, cc){const svg=d3.select('#kgsvg');svg.selectAll('*').remove();
 const w=svg.node().getBoundingClientRect().width||1200; const h=svg.node().getBoundingClientRect().height||620;
 const allNodes=g.nodes.map(n=>({id:n.id,label:n.label,type:n.type,cc:cc[n.type]||'#64748b',r:n.type==='证型'?27:(n.type==='方剂'?15:11)}));
 const byId={}; allNodes.forEach(n=>byId[n.id]=n);
 const adj=g.adj||{};
 // 默认中心 = 连通度最高的证型
 let centerId=allNodes[0].id,maxDeg=-1;allNodes.forEach(n=>{if(n.type==='证型'){const d=(adj[n.id]||[]).length;if(d>maxDeg){maxDeg=d;centerId=n.id;}}});
 let expanded={}; // centerId -> depth 已展开
 // 邻居
 function neighbors(id){return (adj[id]||[]).map(r=>r.to);}
 function bfsSet(root,depth){const seen=new Set([root]);let f=[root];for(let d=0;d<depth;d++){const nx=[];f.forEach(id=>neighbors(id).forEach(t=>{if(byId[t]&&!seen.has(t)){seen.add(t);nx.push(t);}}));f=nx;}return seen;}
 function drawServerSet(root,depth){ // 计算要显示的节点集
  const set=bfsSet(root,depth);return set;}
 function draw(root,depth){const set=(depth>=99)?new Set(allNodes.map(n=>n.id)):drawServerSet(root,depth);
  const nodes=allNodes.filter(n=>set.has(n.id));
  const links=g.edges.filter(e=>set.has(e.from)&&set.has(e.to)).map(e=>({source:e.from,target:e.to,rel:e.rel}));
  svg.selectAll('*').remove();
  const gpos=svg.append('g');
  const defs=svg.append('defs');
  defs.append('marker').attr('id','kgArr').attr('viewBox','0 -5 10 10').attr('refX',26).attr('refY',0).attr('markerWidth',7).attr('markerHeight',7).attr('orient','auto').append('path').attr('d','M0,-5L10,0L0,5').attr('fill','#94a3b8');
  defs.append('filter').attr('id','kgGlow').attr('x','-80%').attr('y','-80%').attr('width','260%').attr('height','260%').append('feDropShadow').attr('dx',0).attr('dy',2).attr('stdDeviation',6).attr('flood-color','#2563eb').attr('flood-opacity',.5);
  const link=gpos.append('g').selectAll('line').data(links).join('line').attr('stroke','#cbd5e1').attr('stroke-width',1.2).attr('marker-end','url(#kgArr)');
  const node=gpos.append('g').selectAll('g').data(nodes,d=>d.id).join('g').attr('class','kg-node').attr('cursor','pointer');
  node.append('title').text(d=>d.type+'：'+d.label);
  node.append('circle').attr('r',d=>(window.kgFocusedId&&d.id===window.kgFocusedId)?(d.r*1.4):d.r).attr('fill',d=>d.cc).attr('filter','url(#kgGlow)');
  node.append('text').attr('dy',d=>d.r+13).attr('text-anchor','middle').attr('font-size',d=>((window.kgFocusedId&&d.id===window.kgFocusedId)?14:(d.type==='证型'?12:10))).attr('fill',d=>d.cc).attr('stroke','rgba(255,255,255,.9)').attr('stroke-width',2.5).attr('font-weight',700).attr('paint-order','stroke').attr('pointer-events','none').text(d=>d.label);
  const sim=d3.forceSimulation(nodes)
   .force('link',d3.forceLink(links).id(d=>d.id).distance(d=>d.type==='证型'?140:80).strength(.7))
   .force('charge',d3.forceManyBody().strength(d=>d.type==='证型'?-320:-200).distanceMax(900))
   .force('collide',d3.forceCollide().radius(d=>d.r+16).iterations(2))
   .force('center',d3.forceCenter(w/2,h/2))
   .force('x',d3.forceX(w/2).strength(.05)).force('y',d3.forceY(h/2).strength(.05))
   .alphaDecay(0.03).velocityDecay(0.45);
  sim.on('tick',()=>{link.attr('x1',d=>d.source.x).attr('y1',d=>d.source.y).attr('x2',d=>d.target.x).attr('y2',d=>d.target.y);node.attr('transform',d=>'translate('+d.x+','+d.y+')');if(sim.alpha()<0.02)sim.stop();});
  const zoom=d3.zoom().scaleExtent([0.3,5]).on('zoom',ev=>gpos.attr('transform',ev.transform));svg.call(zoom).on('dblclick.zoom',null);
  window._kgZoom=zoom;window._kggpos=gpos;
  // 拖拽（用 pointer 转图内坐标，兼容 zoom 变换；不改透明度）
  node.call(d3.drag()
   .container(function(){return gpos.node();})
   .subject(d=>d)
   .on('start',(ev,d)=>{if(ev.sourceEvent&&ev.sourceEvent.button!==0)return;d.fx=d.x;d.fy=d.y;if(window._kgZoom)window._kgZoom.stop();})
   .on('drag',(ev,d)=>{if(ev.sourceEvent&&ev.sourceEvent.button!==0)return;d.fx=ev.x;d.fy=ev.y;})
   .on('end',(ev,d)=>{if(ev.sourceEvent&&ev.sourceEvent.button!==0)return;if(!window.kgFocusedId){d.fx=null;d.fy=null;}}));
  // 悬浮提示 + hover 高亮（仅非展开态）
  node.on('mouseover',(ev,d)=>{showKgTip(ev,d);if(!window.kgExpanded||window.kgExpanded.size===0){node.attr('opacity',n=>n.id===d.id?1:.45);link.attr('opacity',l=>l.source.id===d.id||l.target.id===d.id?1:.2);}var c=d3.select(ev.currentTarget).select('circle');c.transition().duration(160).attr('r',d.r*1.35).attr('stroke','#fff').attr('stroke-width',2);})
   .on('mousemove',(ev,d)=>moveKgTip(ev))
   .on('mouseout',(ev,d)=>{hideKgTip(ev);if(!window.kgExpanded||window.kgExpanded.size===0){node.attr('opacity',1);link.attr('opacity',1);}var c=d3.select(ev.currentTarget).select('circle');c.transition().duration(160).attr('r',d.r).attr('stroke',null).attr('stroke-width',0);});
  // 单击：展开/收回（纯 toggle，不依赖 opacity）
  node.on('click',(ev,d)=>{ev.stopPropagation();kgNodeTap(d.id);});
  kgDetail(root);}
 // 点击：聚焦该证型+关联的小群落；再点收回完整图
 window.kgMode='full'; window.kgExpanded=new Set(); window.kgFocusedId=null;
 function _resetStyle(){svg.selectAll('g.kg-node').attr('opacity',1).attr('stroke',null).attr('stroke-width',null).attr('filter',null);svg.selectAll('line').attr('opacity',1).attr('stroke','#cbd5e1');}
 function _applyExpand(id){const nb=new Set([id]);(neighbors(id)||[]).forEach(t=>nb.add(t));
  const sel=svg.selectAll('g.kg-node');
  sel.attr('opacity',n=>nb.has(n.id)?1:.18).attr('stroke',n=>n.id===id?'#111827':null).attr('stroke-width',n=>n.id===id?2:null);
  svg.selectAll('line').attr('opacity',l=>nb.has(l.source.id)&&nb.has(l.target.id)?1:.07).attr('stroke',l=>nb.has(l.source.id)&&nb.has(l.target.id)?'#2563eb':'#cbd5e1');}
 window.kgNodeTap=function(id){
  if(window.kgFocusedId===id){ // 收回：回完整图
   window.kgFocusedId=null;draw(99,99);const b=el('kgModeBtn');if(b)b.textContent='🔍 聚焦';
  }else{ // 聚焦：重绘为该证型+直接关联的小群落
   window.kgFocusedId=id;draw(id,2);const b=el('kgModeBtn');if(b)b.textContent='↺ 返回全图';
  }
  kgDetail(id);};
 window.kgSetModeBtn=function(){const b=el('kgModeBtn');if(b)b.textContent='↺ 返回全图';};
 window.kgToggleMode=function(){window.kgFocusedId=null;draw(99,99);const b=el('kgModeBtn');if(b)b.textContent='🔍 聚焦';};
 window.kgZoom=function(f){if(window._kgZoom){window._kgZoom.scaleBy.call(null,d3.select('#kgsvg').transition().duration(200),f);}};
 window.kgFit=function(){if(window._kgZoom){svg.transition().duration(300).call(window._kgZoom.transform,d3.zoomIdentity);}};
 window.kgReset=function(){window.kgFocusedId=null;window.kgExpanded.clear();const b=el('kgModeBtn');if(b)b.textContent='🔍 聚焦';centerId=allNodes[0].id;maxDeg=-1;allNodes.forEach(n=>{if(n.type==='证型'){const d=(adj[n.id]||[]).length;if(d>maxDeg){maxDeg=d;centerId=n.id;}}});expanded={};draw(99,99);if(window._kgZoom){svg.transition().duration(300).call(window._kgZoom.transform,d3.zoomIdentity);}kgDetail(centerId);};
 function kgDetail(id){const node=g.nodes.find(n=>n.id===id);if(!node)return;const rels=(adj[id]||[])||[];const attrs=(g.attrs&&g.attrs[id])||{};
  const relHtml=rels.map(r=>{const t=g.nodes.find(n=>n.id===r.to);return '<div class="stat" style="padding:6px 0;border-bottom:1px solid var(--line2)"><span class="pill on">'+esc(r.rel)+'</span> → <b>'+esc(t?t.label:r.to)+'</b></div>';}).join('');
  let attrHtml='';if(attrs.treatment||attrs.formula){attrHtml='<div class="alert a-info"><i>📖</i><div><b>'+esc(attrs.treatment||'')+'</b>　'+esc(attrs.formula||'')+(attrs.elements?'<br>要素：'+esc(attrs.elements.join('、')):'')+'</div></div>';}
  const isCenter=id===centerId;
  el('kgdetail').innerHTML='<div style="display:flex;align-items:center;gap:10px;margin-bottom:10px"><div style="width:26px;height:26px;border-radius:8px;background:'+(node.cc||'#2563eb')+';flex:none"></div><b>'+esc(node.label)+'</b><span class="pill">'+esc(node.type)+'</span>'+(isCenter?'<span class="tag">当前中心</span>':'')+'</div>'
   +attrHtml+'<div class="muted" style="margin:10px 0 6px">关联（'+rels.length+'）· 点击节点展开/收回</div>'+(relHtml||'<div class="muted">无更多关联</div>')+'<div class="muted" style="margin-top:8px">点击图中任一节点展开其关联，再次点击收回；可拖拽/缩放。</div>';}
 window.kgDetail=kgDetail;
 draw(99,99);kgDetail(centerId);}

// ============ 数字资产：证型预测 ============
P.sypred=async()=>{el('title').textContent='知识规则 · 证候要素演示';el('crumb').textContent='规则匹配结果 · 需中医师审核';
 el('v').innerHTML='<div class="card"><div class="hd"><h3>中西医结合证型预测</h3></div><div class="bd">'
  +'<div class="filters"><div class="f" style="flex:2"><label>症状</label><input id="sys" value="乏力,水肿,畏寒,腰膝酸软"></div>'
  +'<div class="f"><label>舌象</label><input id="syT" value="舌淡胖,苔白"></div>'
  +'<div class="f"><label>脉象</label><input id="syP" value="脉沉迟"></div></div>'
  +'<button class="btn" onclick="sy()">证型预测</button><div id="syout"><div class="empty"><div class="ei">▶</div><div class="et">证型预测</div><div class="ed">点击上方按钮生成结果</div></div></div></div></div>';};
async function sy(){try{const r=await api('/api/syndrome',{symptoms:el('sys').value,tongue:el('syT').value,pulse:el('syP').value});
 const pl=r.payload;const elm=pl.elements||[];
 const cards=elm.map(e=>'<div class="kpi"><div class="row"><div class="k">'+esc(e.element)+'</div><div class="ic" style="background:#2563eb">'+IC.ascvd+'</div></div><div class="v">'+(e.score||0).toFixed(1)+'</div><div class="sub">'+esc(e.kind||'要素')+'</div></div>').join('');
 const radarHtml=elm.length>=3?radar(elm.map(e=>e.element),elm.map(e=>e.score),300):'';
 const syc=(pl.syndromes||[]).map(x=>'<div class="stat" style="padding:5px 0"><b>'+esc(x.syndrome)+'</b><span class="muted">　'+esc(x.treatment||'')+' · '+esc(x.formula||'')+'</span></div>').join('');
 el('syout').innerHTML='<div class="grid" style="grid-template-columns:'+(radarHtml?'1fr 1fr':'1fr')+';gap:16px;margin-top:12px">'
  +(radarHtml?'<div class="card"><div class="hd"><h3>证候要素雷达</h3></div><div class="bd">'+radarHtml+'</div></div>':'')
  +'<div><div class="grid g-kpi">'+cards+'</div><div class="stat" style="margin-top:8px"><b>候选证型</b></div>'+syc+'</div></div>'
  +'<div class="alert a-warn" style="margin-top:8px">'+esc(r.disclaimer)+'</div>';}catch(e){el('syout').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}

// ============ 数字资产：AI 问答 ============
P.kask=async()=>{el('title').textContent='中西医知识问答';el('crumb').textContent='智能引擎 · AI 综合助手';
 const hot=['高血压如何控制？','糖尿病饮食注意什么？','肾功能不好怎么保养？','血脂高如何调理？','什么是 ASCVD 风险？','高血压患者能喝酒吗？'];
 const kb=['PCE 风险模型','2017 ACC/AHA 高血压指南','ADA 糖尿病标准','2019 ESC/EAS'];
 el('v').innerHTML='<div class="grid" style="grid-template-columns:2fr 1fr;gap:16px;align-items:start">'
  +'<div class="card"><div class="hd"><h3>中西医知识问答</h3><span class="tag">本地知识</span></div><div class="bd">'
  +'<div class="toolbar"><input id="kaq" placeholder="输入中医 / 慢病相关问题…" value="高血压患者如何调整饮食？" style="flex:1"><button class="btn" onclick="ka()">提问</button></div>'
  +'<div style="margin:10px 0 4px" class="muted">热门问题</div>'
  +'<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px">'+hot.map(q=>'<button class="btn sm ghost" data-hot="'+esc(q)+'">'+esc(q)+'</button>').join('')+'</div>'
  +'<div id="kaout"></div></div></div>'
  +'<div style="display:flex;flex-direction:column;gap:16px">'
  +'<div class="card"><div class="hd"><h3>知识库与模型</h3></div><div class="bd">'
  +'<div class="muted" style="margin-bottom:8px">本问答检索以下本地知识条目与公开依据，内容仍需专业人员核对：</div>'
  +kb.map(k=>'<div class="stat" style="padding:6px 0;border-bottom:1px solid var(--line2)"><b style="color:var(--accent)">'+esc(k)+'</b></div>').join('')
  +'<div class="muted" style="margin:12px 0 6px">最近提问</div><div id="kaRecent" class="muted" style="font-size:12.5px">暂无记录，去左侧提问吧。</div>'
  +'</div></div>'
  +'<div class="card"><div class="hd"><h3>AI 能力说明</h3></div><div class="bd">'
  +'<p class="muted">默认使用本地知识。显式启用外部模型后，问题和匹配条目将发送至 DeepSeek。请勿输入个人信息。非诊疗建议。</p>'
  +'</div></div>'
  +'</div>'
  +'</div>';;};async function ka(){try{const q=el('kaq').value;el('kaout').innerHTML='<div class="muted"><span class="spinner"></span>AI 正在生成…</div>';const r=await api('/api/ai/ask?q='+encodeURIComponent(q));
 el('kaout').innerHTML='<div class="box">'+md(r.answer)+(r.ref?'<div class="muted" style="margin-top:6px">来源：'+esc(r.ref)+'</div>':'')+'</div><div class="muted" style="margin-top:4px">'+esc(r.disclaimer)+'</div>';
 try{var rec=el('kaRecent');if(rec&&q){var old=rec.getAttribute('data-n')||'0';rec.dataset.n=String((+old)+1);rec.innerHTML=(+old===0?'':'<span style="color:var(--text3)">· </span>')+esc(q)+'<span class="muted" style="margin-left:6px">已提问</span>';}}catch(_){}}catch(e){el('kaout').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}
window.kaskQ=function(q){if(el('kaq'))el('kaq').value=q;ka();};

// ============ 数字资产：辅助写病历 ============
P.kcase=async()=>{el('title').textContent='数字资产 · 辅助写病历';el('crumb').textContent='AI 辅助（可编辑）';
 el('v').innerHTML='<div class="card"><div class="hd"><h3>按关键词生成规范病案</h3></div><div class="bd">'
  +'<div class="filters"><div class="f" style="flex:2"><label>关键词（症状/舌/脉）</label><input id="ckw" value="水肿,乏力,舌淡胖,脉沉迟"></div>'
  +'<div class="f"><label>患者</label><input id="ckp" value="演示患者"></div>'
  +'<div class="f"><label>年龄</label><input id="cka" type="number" value="52"></div>'
  +'<div class="f"><label>性别</label><select id="ckg"><option>男</option><option>女</option></select></div></div>'
  +'<button class="btn" onclick="kc()">生成病案</button><div id="kcout" style="margin-top:12px"></div></div></div>';};
async function kc(){try{const r=await api('/api/casegen',{keywords:el('ckw').value,patient_id:el('ckp').value,age:el('cka').value,gender:el('ckg').value});
 el('kcout').innerHTML='<div class="card"><div class="hd"><h3>规范病案</h3><button class="btn sm ghost" onclick="copyCase()">复制</button></div><div class="bd"><div id="kmd"></div></div></div>';var NL=String.fromCharCode(10);el('kmd').innerHTML=r.markdown.split(NL).map(l=>{if(/^#\\s/.test(l))return'<h3 style="margin:6px 0">'+esc(l.replace(/^#\\s+/,''))+'</h3>';if(/^\\*\\*[^*]+\\*\\*/.test(l))return'<div class="stat" style="padding:6px 0">'+esc(l)+'</div>';if(/^>\\s*/.test(l))return'<div class="alert a-warn" style="margin:6px 0">'+esc(l.replace(/^>\\s*/,''))+'</div>';return'<div class="md">'+esc(l)+'</div>';}).join('');}catch(e){el('kcout').innerHTML='<div class="alert a-bad">'+esc(e.message)+'</div>';}}
function copyCase(){const t=el('kcout').innerText||'';if(navigator.clipboard)navigator.clipboard.writeText(t);}

// ============ 数据治理 / AI 清洗 ============
P.quality=async()=>{const q=await api('/api/quality/insight');el('title').textContent='数据质量检查';el('crumb').textContent='基于当前合成数据实时计算 · 不自动改写记录';
 el('v').innerHTML='<div class="grid g2">'
  +'<div class="card"><div class="hd"><h3>字段质量</h3></div><div class="bd table-wrap"><table><thead><tr><th>字段</th><th>缺失</th><th>重复</th><th>类型</th></tr></thead><tbody>'
  +q.columns.map(c=>'<tr><td><b>'+esc(c.name)+'</b></td><td>'+c.missing+'</td><td>'+(c.dup===null?'不适用':c.dup)+'</td><td>'+esc(c.type)+'</td></tr>').join('')+'</tbody></table>'
  +'<div class="alert a-ok" style="margin-top:10px"><i>✅</i><div>'+esc(q.summary)+'</div></div></div></div>'
  +'<div class="card"><div class="hd"><h3>异常识别</h3></div><div class="bd">'+q.anomalies.map(a=>'<div class="stat" style="padding:7px 0;border-bottom:1px solid #eef1f7"><b>'+esc(a.field)+'</b><span class="muted">　'+esc(a.rule)+'</span><span class="badge b-warn" style="margin-left:8px">'+a.n+' 例</span></div>').join('')+'</div></div>'
  +'</div>';};

// ============ 个人中心 ============
P.profile=async()=>{el('title').textContent='个人中心';el('crumb').textContent='账户资料与设置';
 el('v').innerHTML='<div class="grid g2">'
  +'<div class="card"><div class="hd"><h3>个人信息</h3></div><div class="bd" style="text-align:center;padding:24px">'
  +'<div style="width:84px;height:84px;border-radius:50%;background:linear-gradient(135deg,#2f6fae,#22d3aa);display:flex;align-items:center;justify-content:center;font-size:32px;font-weight:800;color:#fff;margin:0 auto 14px">测</div>'
  +'<div class="muted" style="margin-bottom:14px">系统管理员 · 演示账号</div>'
  +'<div class="stat" style="text-align:left;padding:7px 0"><b>用户名称</b><span class="muted" style="float:right">demo</span></div>'
  +'<div class="stat" style="text-align:left;padding:7px 0"><b>用户角色</b><span class="muted" style="float:right">管理员</span></div>'
  +'<div class="stat" style="text-align:left;padding:7px 0"><b>所属部门</b><span class="muted" style="float:right">慢病管理中心</span></div>'
  +'<div class="stat" style="text-align:left;padding:7px 0"><b>创建日期</b><span class="muted" style="float:right">2026-09-07</span></div>'
  +'<div class="stat" style="text-align:left;padding:7px 0"><b>数据权限</b><span class="muted" style="float:right">全量（合成演示）</span></div>'
  +'</div></div>'
  +'<div class="card"><div class="hd"><h3>账户设置 <span class="tag">演示资料</span></h3></div><div class="bd">'
  +'<div class="set-row" style="border:none;padding:4px 0"><span class="lbl" style="color:var(--brand);border-bottom:2px solid var(--brand)">基本资料</span></div>'
  +'<div class="f" style="margin:10px 0"><label>用户昵称</label><input value="demo (Chronexus 医脉经纬)" style="width:100%"></div>'
  +'<div class="set-row" style="border:none;padding-top:8px"><button class="btn" data-act="pfsave">保存</button><button class="btn ghost" onclick="P.dash()">返回</button></div>'
  +'</div></div>'
  +'</div>';};

// ============ 名医专列 ============
P.doctor=async()=>{el('title').textContent='名医专列';el('crumb').textContent='中西医结合专家团队（演示）';
 const docs=[
  {n:"演示团队",t:"教学示例",s:"综合管理",d:"虚拟角色，不提供预约或诊疗。",tag:"合成演示"}
 ];
 const cards=docs.map(d=>'<div class="card" style="margin-bottom:12px"><div class="bd" style="display:flex;gap:14px;align-items:center">'
  +'<div style="width:56px;height:56px;border-radius:50%;background:linear-gradient(135deg,#2f6fae,#22d3aa);display:flex;align-items:center;justify-content:center;font-size:22px;font-weight:800;color:#fff;flex:none">'+esc(d.n[0])+'</div>'
  +'<div style="flex:1;min-width:0"><div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap"><b style="font-size:15px">'+esc(d.n)+'</b><span class="pill" style="background:var(--brand-soft);color:var(--brand)">'+esc(d.t)+'</span><span class="pill">'+esc(d.s)+'</span></div>'
  +'<div class="muted" style="font-size:12px;margin-top:4px">'+esc(d.d)+'</div>'
  +'<div class="toolbar" style="margin-top:8px"><button class="btn sm ghost" data-d="'+esc(d.n)+'" data-act="doc">预约咨询</button><span class="muted" style="font-size:11px">'+esc(d.tag)+'</span></div></div>'
  +'</div></div>').join('');
 el('v').innerHTML='<div class="alert a-info" style="margin-bottom:16px"><i>👨‍⚕️</i><div>名医团队为演示内容，供科研教学参考，不构成真实预约或诊疗。</div></div>'+cards;};
window.docBook=function(name){alert('已登记对 '+name+' 的预约意向（演示）。正式版对接日程系统。');};
// ============ 创新价值 · 为什么选我们 ============
P.value=async()=>{el('title').textContent='创新价值 · 为什么选我们';el('crumb').textContent='差异化定位（对齐国赛终稿）';
 el('v').innerHTML='<div class="alert a-info" style="margin-bottom:16px"><i>💡</i><div>此处为平台差异化与创新叙事的可视化呈现（对齐国赛商业计划书），内容为项目定位说明。</div></div>';
 const innov=[
  {icon:'🕸️',title:'中西医双知识图谱·关联而非并列',claim:'①',desc:'把西医指标与中医证候、治法、方剂、症状、舌象、脉象建成同构网络并做关联（而非两套独立体系并列），跨域检索与推理。'},
  {icon:'⏱️',title:'患者级纵向时间轴 + 多标签预测',claim:'②',desc:'统一多次检查的时间/术语/单位与时间对齐，把缺失与冲突显式化，再做纵向风险分层与复查提示。'},
  {icon:'🧠',title:'神经符号校验 · 不确定性/拒答',claim:'③',desc:'规则校验+知识约束共同限制预测；信息不足或高风险时给出不确定性并拒答，而非强行给结论。'},
  {icon:'✅',title:'医生审核闭环',claim:'④',desc:'所有高风险结论由医生确认/修改/拒绝后再回流随访；不把未经审核的结论直接展示给患者。'},
 ];
 const layers=[
  {n:'数据治理',d:'多源清洗、缺失标记、异常检测、术语标准化、单位换算、时间对齐，保留原始值与规则版本'},
  {n:'知识融合',d:'中西医双知识图谱，把西医指标与中医证候做跨域关联，为每类知识保留来源、审核人与版本'},
  {n:'智能分析',d:'纵向异常趋势、风险变化、信息缺口识别，输出带证据与不确定性提示'},
  {n:'管理闭环',d:'诊前-诊中-诊后-院外-复诊五段任务状态与责任人，医生审核后患者执行并回流下一轮评估'},
 ];
 el('v').innerHTML='<div class="grid g2">'
  +'<div class="card"><div class="hd"><h3>四项可辩护创新主张</h3></div><div class="bd">'+innov.map(i=>'<div class="ai-item lv-高 box"><div class="t">'+i.claim+' '+i.icon+' '+esc(i.title)+'</div><div class="x">'+esc(i.desc)+'</div></div>').join('')+'</div></div>'
  +'<div class="card"><div class="hd"><h3>四层技术体系</h3></div><div class="bd">'+layers.map((l,i)=>'<div style="display:flex;gap:12px;margin-bottom:12px"><div class="kpi" style="min-width:90px;text-align:center;padding:12px"><div class="v" style="font-size:20px">'+l.n.slice(0,2)+'</div><div class="k">'+esc(l.n)+'</div></div><div class="stat" style="padding-top:12px">'+esc(l.d)+'</div></div>').join('')+'</div></div>'
  +'</div>'
  +'<div class="card" style="margin-top:16px"><div class="hd"><h3>为什么选择我们？<span class="tag">差异化</span></h3></div><div class="bd md">'
  +'<b>· 技术主线一句话：</b>把分散数据【治理成同一条时间线】→ 用双知识图谱【把西医指标与中医证候关联起来】→ 用可解释模型【给出带证据与不确定性的风险分层】→ 最后【全部交由医生审核后进入随访】。<br><br>'
  +'<b>· 与主流 HIS 的差别：</b>HIS 多在单次就诊展示数据，跨次检查单位与时间不一需人工重建；我们统一时间/术语/单位，并把缺失、冲突显式化后再做纵向风险预测。<br><br>'
  +'<b>· 比起大厂选小切口：</b>腾讯、阿里云、平安已覆盖辅助诊疗/图谱/预测/慢病，但大厂不易优先满足的小切口——专病深度、科室共创速度、轻量实施——是我们首期优势，而非在模型规模/全院交付上正面竞争。<br><br>'
  +'<b>· 可信而非黑箱：</b>每个结论标注模型/出处（PCE·ACC/AHA·ADA·ESC）、证据等级与不确定性，可交互复算；高风险可拒答。<br><br>'
  +'<b>· 政策契合：</b>响应《国民健康“十五五”规划》全方位全周期整合型健康服务体系、数智化与中西医协同，及“人工智能+医疗卫生”实施意见。<br><br>'
  +'<b>· 红线承诺：</b>AI 输出均为待医生审核的辅助提示与随访草案，不自动诊断、不自动调整处方、不把未经审核的高风险结论直接展示给患者。</div></div>';};

// ============ 导航 ============
function openGroup(name){document.querySelectorAll('.sub').forEach(s=>s.classList.remove('open'));document.querySelectorAll('.nav[data-group]').forEach(g=>g.classList.remove('open'));
 const sub=document.getElementById('sub-'+name);const g=document.querySelector('.nav[data-group="'+name+'"]');
 if(sub)sub.classList.add('open');if(g)g.classList.add('open');}
document.querySelectorAll('.nav[data-nav]').forEach(n=>n.onclick=()=>{
 if(n.dataset.group)return;
 document.querySelectorAll('.nav[data-nav]').forEach(x=>x.classList.remove('on'));n.classList.add('on');
 if(n.dataset.parent)openGroup(n.dataset.parent);
 if(P[n.dataset.nav]!==undefined)P[n.dataset.nav]();
 const v=document.getElementById('v');if(v){v.style.animation='none';void v.offsetWidth;v.style.animation='';}
});
document.querySelectorAll('.nav[data-group]').forEach(g=>g.onclick=()=>{
 const id='sub-'+g.dataset.group;const sub=document.getElementById(id);
 const isOpen=sub.classList.contains('open');
 document.querySelectorAll('.sub').forEach(s=>s.classList.remove('open'));document.querySelectorAll('.nav[data-group]').forEach(x=>x.classList.remove('open'));
 if(!isOpen){sub.classList.add('open');g.classList.add('open');}
});
document.addEventListener('click',function(e){const sv=e.target.closest('[data-save]');if(sv&&typeof saveRecipe==='function'){saveRecipe(sv.dataset.save);return;}const kk=e.target.closest('.bi[data-lab],.kpi[data-lab]');if(kk&&typeof openStat==='function'){openStat(kk.dataset.lab,kk.dataset.val);return;}const hot=e.target.closest('[data-hot]');if(hot&&typeof kaskQ==='function'){kaskQ(hot.dataset.hot);return;}const gn=e.target.closest('[data-nav].quick,[data-nav].home-head .btn,[data-nav].hero .btn');if(gn){if(typeof goNav==='function')goNav(gn.dataset.nav);return;}const t=e.target.closest('[data-act]');if(!t){const g=e.target.closest('[data-node]');if(g&&typeof kgClick==='function'){kgClick(g.dataset.node);}return;}
 if(t.dataset.act==='detail'){detail(t.dataset.p);}
 if(t.dataset.act==='meds'){openMeds(t.dataset.p);}
 if(t.dataset.act==='doc'){docBook(t.dataset.d);}
 if(t.dataset.act==='pfsave'){alert('个人中心为演示配置，已保存');}
 if(t.dataset.act==='spec'){specPage(t.dataset.d+' 专病','按病种 · '+t.dataset.d,t.dataset.d)();}
 if(t.dataset.act==='answer'){el('qa')&&el('qa').setAttribute('data-q',t.dataset.q||'');if(typeof openAnswer==='function')openAnswer(t.dataset.q);}});
</script><script src="/assets/workbench.js"></script></body></html>"""

def main():
    class S(ThreadingHTTPServer): daemon_threads = True
    srv = S(("127.0.0.1", PORT), H)
    print(f"[ok] Chronexus 医脉经纬：http://127.0.0.1:{PORT}/login  (本地演示账号)")
    try: srv.serve_forever()
    except KeyboardInterrupt: print("已停止")

if __name__ == "__main__":
    main()
