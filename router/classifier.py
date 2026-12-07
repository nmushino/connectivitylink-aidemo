"""Prompt difficulty classifier.

Pure-Python heuristic so the demo needs no extra model. Returns a 0-100 score
and the human-readable reasons behind it, which the UI shows to the audience.
Swap `classify()` for an LLM/embedding based judge without touching the router.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# (pattern, points, reason). Patterns are case-insensitive, EN + JA.
_SIGNALS: list[tuple[re.Pattern, int, str]] = [
    (re.compile(r"```|\bdef \w+\(|\bclass \w+|\bfunction\s*\w*\(|SELECT .+ FROM|Traceback|stack ?trace|スタックトレース", re.I),
     25, "コード/スタックトレースを含む"),
    (re.compile(r"実装|リファクタ|デバッグ|バグ|implement|refactor|debug|optimi[sz]e|最適化", re.I),
     15, "実装・デバッグ系の依頼"),
    (re.compile(r"設計|アーキテクチャ|トレードオフ|比較検討|design|architecture|trade-?off", re.I),
     20, "設計・トレードオフの検討"),
    (re.compile(r"証明|導出|積分|微分|方程式|行列|prove|derive|integral|theorem|equation", re.I),
     25, "数学的な推論"),
    (re.compile(r"step[- ]by[- ]step|段階的|順を追って|根拠|なぜ.*(か|ですか)|分析|考察|analy[sz]e|reasoning", re.I),
     15, "多段階の推論・分析を要求"),
    (re.compile(r"法的|契約|規約|診断|税務|legal|contract|diagnos", re.I),
     10, "専門領域(法務・医療・税務など)"),
]

# Signals that pull the score down.
_EASY: list[tuple[re.Pattern, int, str]] = [
    (re.compile(r"^(hi|hello|hey|こんにちは|こんばんは|おはよう|ありがとう|thanks?)\b", re.I),
     -30, "あいさつ・雑談"),
    (re.compile(r"翻訳|translate|言い換え|要約して|summari[sz]e|誤字|typo|とは[?？]?$|what is|とは何", re.I),
     -15, "翻訳・要約・用語説明など定型タスク"),
]


@dataclass
class Difficulty:
    score: int
    tier: str  # "frontier" | "open"
    reasons: list[str] = field(default_factory=list)


def classify(text: str, threshold: int = 40) -> Difficulty:
    score = 0
    reasons: list[str] = []

    n = len(text)
    if n > 1500:
        score += 25
        reasons.append(f"長い入力({n}文字)")
    elif n > 400:
        score += 12
        reasons.append(f"やや長い入力({n}文字)")

    hard_hits = 0
    for pat, pts, why in _SIGNALS + _EASY:
        if pat.search(text):
            score += pts
            reasons.append(why)
            hard_hits += pts > 0

    # A short prompt is only "easy" when nothing else says it is hard.
    if n < 40 and not hard_hits:
        score -= 10
        reasons.append("短い入力")

    # Several distinct asks in one prompt.
    asks = len(re.findall(r"[?？]", text)) + len(re.findall(r"^\s*(?:\d+[.)]|[-*・])\s", text, re.M))
    if asks >= 3:
        score += 15
        reasons.append(f"複数の依頼({asks}件)")

    score = max(0, min(100, score))
    tier = "frontier" if score >= threshold else "open"
    if not reasons:
        reasons.append("特筆すべき難易度シグナルなし")
    return Difficulty(score=score, tier=tier, reasons=reasons)
