"""Every sample question must route the way its tag says (UI shows the expectation)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "router"))
from classifier import classify  # noqa: E402

SAMPLES = json.loads((Path(__file__).resolve().parent.parent / "ui" / "samples.json").read_text())


def test_fifty_samples_half_and_half():
    assert len(SAMPLES) == 50
    assert sum(s["expect"] == "open" for s in SAMPLES) == 25
    assert len({s["q"] for s in SAMPLES}) == 50   # no duplicates


def test_samples_route_as_tagged():
    wrong = [(s["expect"], classify(s["q"]).tier, classify(s["q"]).score, s["q"][:40]) for s in SAMPLES
             if classify(s["q"]).tier != s["expect"]]
    assert not wrong, wrong
