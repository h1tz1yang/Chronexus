"""Optional knowledge Q&A only. No file-based credentials."""
import json
import os
import urllib.request

DISCLAIMER = "合成数据研究演示，非诊疗建议。"
DEEPSEEK_BASE = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-chat"


def chat(messages, max_tokens=600, temperature=0.3, timeout=20) -> str | None:
    """调用 DeepSeek 生成文本；失败返回 None。"""
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        return None
    url = DEEPSEEK_BASE.rstrip("/") + "/chat/completions"
    body = {"model": DEEPSEEK_MODEL, "messages": messages,
            "max_tokens": max_tokens, "temperature": temperature}
    req = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
        return d["choices"][0]["message"]["content"]
    except Exception:
        return None


def ask(question: str, context: str = "") -> dict:
    """面向用户问题的 AI 问答：给定背景知识 context，让模型基于它回答。

    返回包含 answer / ref / mode / disclaimer；失败时 mode='fallback' 交由调用方兜底。
    """
    if not question.strip():
        return {"answer": "请输入问题。", "ref": "", "mode": "empty", "disclaimer": DISCLAIMER}
    sys_p = ("你是三高（高血压/糖尿病/血脂异常）与慢病全周期管理平台的 AI 健康助手。"
             "请基于提供的背景知识回答，用简洁、易懂的中文，先给结论再给依据。"
             "只回答与本平台慢病范围相关的问题；超出范围或医疗急症请明确说明需就医。"
             "不虚构数据，不提供诊断或处方。")
    user = f"背景知识：\n{context}\n\n用户问题：{question}"
    try:
        ans = chat([{"role": "system", "content": sys_p},
                    {"role": "user", "content": user}])
    except Exception:
        ans = None
    if ans:
        return {"answer": ans.strip(), "ref": "DeepSeek（背景知识+生成）",
                "mode": "llm", "disclaimer": DISCLAIMER}
    return {"answer": None, "ref": "", "mode": "fallback", "disclaimer": DISCLAIMER}
