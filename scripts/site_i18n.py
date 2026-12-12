"""Language versions of the daily page, and the RSS feed.

Headings and labels are translated; body paragraphs stay in English for now.
Phrases are matched exactly as the English page writes them, longest first.
Translations need a native-speaker check before promotion.
"""
from __future__ import annotations

from datetime import datetime
from html import escape
from xml.etree import ElementTree as ET

LANGS = {
    "es": ("Español", {
        "Daily new token risk report": "Informe diario de riesgo de nuevos tokens",
        "Updated daily.": "Actualizado a diario.",
        "new pairs scored (24h)": "pares nuevos evaluados (24 h)",
        "high risk": "riesgo alto", "medium risk": "riesgo medio", "low risk": "riesgo bajo",
        "Get this feed as an API": "Obtén este feed como API",
        "Check any token": "Verifica cualquier token",
        "Track record": "Historial medido",
        "New pairs, last 24 hours": "Pares nuevos, últimas 24 horas",
        "Share cards": "Tarjetas para compartir",
        "How it works": "Cómo funciona",
        "Not investment advice": "No es asesoramiento de inversión",
        "<th>Risk</th>": "<th>Riesgo</th>", "<th>Chain</th>": "<th>Cadena</th>",
        "<th>Why</th>": "<th>Motivo</th>", "<th>Liquidity</th>": "<th>Liquidez</th>",
        "<th>Outcome</th>": "<th>Resultado</th>",
    }),
    "pt": ("Português", {
        "Daily new token risk report": "Relatório diário de risco de novos tokens",
        "Updated daily.": "Atualizado diariamente.",
        "new pairs scored (24h)": "novos pares avaliados (24 h)",
        "high risk": "risco alto", "medium risk": "risco médio", "low risk": "risco baixo",
        "Get this feed as an API": "Obtenha este feed como API",
        "Check any token": "Verifique qualquer token",
        "Track record": "Histórico medido",
        "New pairs, last 24 hours": "Novos pares, últimas 24 horas",
        "Share cards": "Cartões para compartilhar",
        "How it works": "Como funciona",
        "Not investment advice": "Não é recomendação de investimento",
        "<th>Risk</th>": "<th>Risco</th>", "<th>Chain</th>": "<th>Rede</th>",
        "<th>Why</th>": "<th>Motivo</th>", "<th>Liquidity</th>": "<th>Liquidez</th>",
        "<th>Outcome</th>": "<th>Resultado</th>",
    }),
    "ru": ("Русский", {
        "Daily new token risk report": "Ежедневный отчёт о риске новых токенов",
        "Updated daily.": "Обновляется ежедневно.",
        "new pairs scored (24h)": "новых пар оценено (24 ч)",
        "high risk": "высокий риск", "medium risk": "средний риск", "low risk": "низкий риск",
        "Get this feed as an API": "Получить эту ленту через API",
        "Check any token": "Проверить любой токен",
        "Track record": "Измеренная история",
        "New pairs, last 24 hours": "Новые пары за последние 24 часа",
        "Share cards": "Карточки для публикации",
        "How it works": "Как это работает",
        "Not investment advice": "Не является инвестиционной рекомендацией",
        "<th>Risk</th>": "<th>Риск</th>", "<th>Chain</th>": "<th>Сеть</th>",
        "<th>Why</th>": "<th>Причина</th>", "<th>Liquidity</th>": "<th>Ликвидность</th>",
        "<th>Outcome</th>": "<th>Результат</th>",
    }),
    "zh": ("中文", {
        "Daily new token risk report": "每日新代币风险报告",
        "Updated daily.": "每日更新。",
        "new pairs scored (24h)": "个新交易对已评分（24小时）",
        "high risk": "高风险", "medium risk": "中风险", "low risk": "低风险",
        "Get this feed as an API": "以 API 获取此数据",
        "Check any token": "检查任意代币",
        "Track record": "实测记录",
        "New pairs, last 24 hours": "过去24小时的新交易对",
        "Share cards": "分享卡片",
        "How it works": "工作原理",
        "Not investment advice": "不构成投资建议",
        "<th>Risk</th>": "<th>风险</th>", "<th>Chain</th>": "<th>链</th>",
        "<th>Why</th>": "<th>原因</th>", "<th>Liquidity</th>": "<th>流动性</th>",
        "<th>Outcome</th>": "<th>结果</th>",
    }),
    "ko": ("한국어", {
        "Daily new token risk report": "일일 신규 토큰 위험 리포트",
        "Updated daily.": "매일 업데이트됩니다.",
        "new pairs scored (24h)": "신규 페어 평가 (24시간)",
        "high risk": "고위험", "medium risk": "중위험", "low risk": "저위험",
        "Get this feed as an API": "이 피드를 API로 받기",
        "Check any token": "모든 토큰 확인",
        "Track record": "실측 성과",
        "New pairs, last 24 hours": "최근 24시간 신규 페어",
        "Share cards": "공유 카드",
        "How it works": "작동 방식",
        "Not investment advice": "투자 조언이 아닙니다",
        "<th>Risk</th>": "<th>위험도</th>", "<th>Chain</th>": "<th>체인</th>",
        "<th>Why</th>": "<th>이유</th>", "<th>Liquidity</th>": "<th>유동성</th>",
        "<th>Outcome</th>": "<th>결과</th>",
    }),
    "ja": ("日本語", {
        "Daily new token risk report": "毎日の新規トークンリスクレポート",
        "Updated daily.": "毎日更新。",
        "new pairs scored (24h)": "件の新規ペアを評価（24時間）",
        "high risk": "高リスク", "medium risk": "中リスク", "low risk": "低リスク",
        "Get this feed as an API": "このフィードをAPIで取得",
        "Check any token": "任意のトークンを確認",
        "Track record": "実績",
        "New pairs, last 24 hours": "過去24時間の新規ペア",
        "Share cards": "共有カード",
        "How it works": "仕組み",
        "Not investment advice": "投資助言ではありません",
        "<th>Risk</th>": "<th>リスク</th>", "<th>Chain</th>": "<th>チェーン</th>",
        "<th>Why</th>": "<th>理由</th>", "<th>Liquidity</th>": "<th>流動性</th>",
        "<th>Outcome</th>": "<th>結果</th>",
    }),
}

ALL = ["en"] + list(LANGS)
BASE = "https://imranrazabozdar.github.io/Engine-Fundamentals/"


def localise(html_en: str, lang: str) -> str:
    """English page -> language page: translated labels, lang attribute, card paths."""
    _, phrases = LANGS[lang]
    out = html_en.replace("<html lang=en>", f"<html lang={lang}>", 1)
    for en in sorted(phrases, key=len, reverse=True):
        out = out.replace(en, phrases[en])
    out = out.replace("src='cards/", "src='../cards/").replace("href='cards/", "href='../cards/")
    return out


def hreflang_tags(lang: str) -> str:
    links = [f'<link rel=alternate type="application/rss+xml" title="Daily risk report" href="{BASE}rss.xml">']
    for code in ALL:
        href = BASE if code == "en" else f"{BASE}{code}/"
        links.append(f'<link rel=alternate hreflang={code} href="{href}">')
    links.append(f'<link rel=alternate hreflang=x-default href="{BASE}">')
    return "\n".join(links)


def sitemap_xml(now: datetime) -> str:
    ns = "http://www.sitemaps.org/schemas/sitemap/0.9"
    xh = "http://www.w3.org/1999/xhtml"
    urls = []
    for code in ALL:
        loc = BASE if code == "en" else f"{BASE}{code}/"
        alts = "".join(
            f'<xhtml:link rel="alternate" hreflang="{c}" href="{BASE if c == "en" else BASE + c + "/"}"/>'
            for c in ALL)
        urls.append(f"<url><loc>{loc}</loc><lastmod>{now:%Y-%m-%d}</lastmod>"
                    f"<changefreq>daily</changefreq>{alts}</url>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<urlset xmlns="{ns}" xmlns:xhtml="{xh}">' + "".join(urls) + "</urlset>\n")


def rss_xml(rows: list[dict], now: datetime) -> str:
    high = sorted((r for r in rows if r.get("riskLevel") == "high"),
                  key=lambda r: -(r.get("riskScore") or 0))[:10]
    counts = {l: sum(1 for r in rows if r.get("riskLevel") == l) for l in ("high", "medium", "low")}
    rss = ET.Element("rss", version="2.0")
    ch = ET.SubElement(rss, "channel")
    ET.SubElement(ch, "title").text = "Daily new token risk report"
    ET.SubElement(ch, "link").text = BASE
    ET.SubElement(ch, "description").text = ("New token pairs on Ethereum, BNB Chain, Base and Solana "
                                             "with risk verdicts and tracked outcomes. Not investment advice.")
    ET.SubElement(ch, "lastBuildDate").text = now.strftime("%a, %d %b %Y %H:%M:%S +0000")
    item = ET.SubElement(ch, "item")
    ET.SubElement(item, "title").text = (f"{now:%Y-%m-%d}: {counts['high']} high, "
                                         f"{counts['medium']} medium, {counts['low']} low risk pairs")
    ET.SubElement(item, "link").text = BASE
    ET.SubElement(item, "guid", isPermaLink="false").text = f"daily-{now:%Y-%m-%d}"
    ET.SubElement(item, "pubDate").text = now.strftime("%a, %d %b %Y %H:%M:%S +0000")
    lines = [f"{r.get('chain', '').upper()} {r.get('riskScore', 0):.0f}/100: "
             f"{'; '.join(r.get('reasons') or []) or 'no red flags found'}" for r in high]
    ET.SubElement(item, "description").text = escape("\n".join(lines) or "No high-risk pairs today.")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(rss, encoding="unicode") + "\n"
