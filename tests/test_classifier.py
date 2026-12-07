import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "router"))
from classifier import classify  # noqa: E402


def test_greeting_goes_to_open_model():
    assert classify("こんにちは").tier == "open"


def test_simple_definition_goes_to_open_model():
    assert classify("Kubernetesとは何ですか？").tier == "open"


def test_code_and_design_goes_to_frontier():
    q = ("次のコードのバグを直して、設計のトレードオフも比較検討して。\n"
         "```python\ndef f(x):\n    return x/0\n```")
    d = classify(q)
    assert d.tier == "frontier" and d.score >= 40


def test_math_proof_goes_to_frontier():
    assert classify("√2が無理数であることを段階的に証明してください。根拠も示して。").tier == "frontier"


def test_threshold_is_respected():
    q = "この文章を要約して"
    assert classify(q, threshold=0).tier == "frontier"
    assert classify(q, threshold=100).tier == "open"
