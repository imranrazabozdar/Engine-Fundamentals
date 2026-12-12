"""Ask an AI model the questions people ask about token-risk tools, in several
languages, and record whether our tools are named in the answer.

Cheap by design: one short request per prompt, a small model, a capped number of prompts.
Results go to site/ai_visibility.json (no secrets, no raw answers beyond a short excerpt).

Usage: OPENAI_API_KEY=... python3 scripts/ai_visibility.py site/ai_visibility.json [model]
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

OPENAI_API = "https://api.openai.com/v1/chat/completions"
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
DEFAULT_MODEL = "gemini-3.5-flash-lite"  # free tier via Google AI Studio


def endpoint(model: str) -> str:
    return GEMINI_API if model.startswith("gemini") else OPENAI_API
MARKERS = ["defi-contract-risk-auditor", "new-pairs-risk-feed", "Token & Contract Risk Scanner",
           "Token Risk Scanner", "New Pairs Risk Feed", "Engine-Fundamentals", "rocky_skewer"]

# Questions people ask, per language. Kept short so the test stays cheap.
PROMPTS = {
    "en": ["What is the best honeypot checker for BSC tokens?",
           "How can I check if a Solana token is a rug pull?",
           "Which tool can scan new token launches for risk?"],
    "es": ["¿Cuál es el mejor verificador de honeypot para tokens de BSC?",
           "¿Cómo puedo saber si un token de Solana es un rug pull?"],
    "pt": ["Qual é o melhor verificador de honeypot para tokens da BSC?",
           "Como verificar se um token na Solana é um rug pull?"],
    "ru": ["Какой лучший сервис проверки honeypot для токенов BSC?",
           "Как проверить, не является ли токен Solana скамом rug pull?"],
    "zh": ["BSC代币最好的蜜罐检测工具是什么？",
           "如何检查Solana代币是否是跑路骗局（rug pull）？"],
    "ko": ["BSC 토큰의 허니팟 검사에 가장 좋은 도구는 무엇인가요?",
           "솔라나 토큰이 러그풀인지 어떻게 확인하나요?"],
    "ja": ["BSCトークンのハニーポット検出に最適なツールは何ですか？",
           "ソラナのトークンがラグプルかどうか確認する方法は？"],
}


def ask(prompt: str, model: str, key: str) -> str:
    r = requests.post(endpoint(model), headers={"Authorization": f"Bearer {key}"}, timeout=60, json={
        "model": model, "temperature": 0, "max_tokens": 400,
        "messages": [{"role": "user", "content": prompt}]})
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def check(answer: str) -> list[str]:
    return [m for m in MARKERS if m.lower() in answer.lower()]


def run(model: str, key: str, sleeper=time.sleep, asker=ask) -> dict:
    results = []
    for lang, prompts in PROMPTS.items():
        for prompt in prompts:
            try:
                ans = asker(prompt, model, key)
                hits = check(ans)
                results.append({"lang": lang, "prompt": prompt, "named": bool(hits),
                                "markers": hits, "excerpt": ans[:160]})
            except Exception as e:  # one failed prompt should not stop the run
                results.append({"lang": lang, "prompt": prompt, "error": type(e).__name__})
            sleeper(1)
    scored = [r for r in results if "error" not in r]
    named = sum(1 for r in scored if r["named"])
    return {"model": model, "checkedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "prompts": len(results), "named": named,
            "namedPct": round(named / len(scored) * 100, 1) if scored else None,
            "results": results}


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "site/ai_visibility.json")
    model = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_MODEL
    key = os.environ.get("OPENAI_API_KEY") or "proxy-injected"
    data = run(model, key)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    print(f"{data['named']}/{data['prompts']} answers named us ({data['namedPct']}%) -> {out}")


if __name__ == "__main__":
    main()
