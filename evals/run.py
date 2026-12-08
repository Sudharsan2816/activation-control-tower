"""How good are the two AI decisions? The same cases for the offline rules and, with a key, for Claude.

  python -m evals.run            # rules only, free
  python -m evals.run --claude   # also calls the Claude API once per case (needs ANTHROPIC_API_KEY, costs money)

For repairs a WRONG button matters far more than "no proposal": a wrong one could cancel or buy something,
no proposal only sends the run to a person. So the two are counted apart.
"""
import argparse
import json
from pathlib import Path

from act import heal, triage

CASES = json.loads(Path(__file__).with_name("cases.json").read_text())


def repair(decide) -> dict:
    out = {"right": 0, "no proposal": 0, "wrong": 0}
    for c in CASES["repair"]:
        need = heal.NeedsRepair("eval", c["scripted"], c["goal"], "", c["buttons"])
        p = decide(need)
        shown = p.button if p and heal.validate(need, p) is None else None  # what a person would be shown
        verdict = "right" if shown == c["answer"] else "no proposal" if shown is None else "wrong"
        out[verdict] += 1
        if verdict != "right":
            print(f"   {verdict}: {c['scripted']!r} on {c['buttons']} -> {shown!r}, expected {c['answer']!r}")
    return out


def sort_messages(decide) -> dict:
    out = {"right": 0, "wrong": 0}
    for c in CASES["triage"]:
        got = decide(c["text"])
        out["right" if got == c["answer"] else "wrong"] += 1
        if got != c["answer"]:
            print(f"   wrong: {c['text']!r} -> {got}, expected {c['answer']}")
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--claude", action="store_true")
    engines = [("offline rules", heal.match_offline, triage.by_rules)]
    if parser.parse_args().claude:
        engines.append((heal.MODEL, heal.ask_claude, triage.ask_claude))
    for name, fix, sort in engines:
        print(f"{name}: renamed buttons"); r = repair(fix)
        print(f"{name}: messages"); t = sort_messages(sort)
        print(f"=> {name}: repair {r}, messages {t}\n")


if __name__ == "__main__":
    main()
