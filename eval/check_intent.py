"""整句意图评测：能不能放行、放行后的条件是不是用户要的那一组。

和 ``run_eval.py`` 的区别：那边按片段打分，片段对了但整句被拦下、或者多出一条没人要的条件，
都可能算通过；这里只看用户最终会得到什么。标注规则见 ``eval/LABELING.md``。

每条用例有四种结局：

* ``ok``           符合标注；
* ``misread``      放行了，但条件和标注不一致，或者本该拦截。**最严重**，用户会拿到一份错的名单；
* ``false_block``  本来能执行，却被拦下。安全，但不好用；
* ``wrong_reason`` 该拦且拦住了，但给的原因代码不对。

用法::

    .venv/bin/python eval/check_intent.py                          # 开发集 + 全部盲测集
    .venv/bin/python eval/check_intent.py --cases eval/intent_cases.json --verbose
    .venv/bin/python eval/check_intent.py --package-root /path/to/old/checkout   # 用旧版代码跑同一批题
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTCOMES = ("ok", "misread", "false_block", "wrong_reason")
RUN_KEYS = {"conditions", "concepts", "universe", "industries", "excluded_industries", "exclude_bj",
            "min_listed_days"}


def default_files() -> list[Path]:
    return [ROOT / "eval/intent_cases.json", ROOT / "eval/natural_cases.json", *sorted((ROOT / "eval/blind").glob("*.json"))]


def load_cases(path: Path) -> list[dict]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    cases = raw["cases"] if isinstance(raw, dict) else raw
    seen: set[str] = set()
    for c in cases:
        if ("run" in c) == ("block" in c):
            raise ValueError(f"{path.name} {c.get('id')}：run 和 block 必须恰好写一个")
        if c["id"] in seen:
            raise ValueError(f"{path.name} 编号重复：{c['id']}")
        seen.add(c["id"])
        for alt in [c.get("run"), *c.get("alt", [])]:
            if alt is not None and not set(alt) <= RUN_KEYS:
                raise ValueError(f"{path.name} {c['id']}：不认识的键 {set(alt) - RUN_KEYS}")
    return cases


def canonical(conditions: list[tuple]) -> tuple:
    """同一指标的绝对条件合并成一个区间，所以“≥10 且 ≤20”和 between [10, 20] 相等。相对基准逐条比较。"""
    box: dict[str, tuple[float, bool, float, bool]] = {}
    relative = set()
    for metric, op, value, basis in conditions:
        if basis != "absolute":
            relative.add((metric, op, round(float(value), 6), basis))
            continue
        lo, lo_in, hi, hi_in = box.get(metric, (-math.inf, False, math.inf, False))
        if op == "between":
            bounds = [(">=", value[0]), ("<=", value[1])]
        else:
            bounds = [(op, value)]
        for o, v in bounds:
            v = round(float(v), 6)
            if o in (">", ">="):
                inc = o == ">="
                if v > lo or (v == lo and not inc):
                    lo, lo_in = v, inc
            else:
                inc = o == "<="
                if v < hi or (v == hi and not inc):
                    hi, hi_in = v, inc
        box[metric] = (lo, lo_in, hi, hi_in)
    return tuple(sorted(box.items())), tuple(sorted(relative))


def still_dropped(kept: list[str], dropped: list[str]) -> list[str]:
    """写了“只看银行”，再写剔除保险不改变结果，标不标都算对；和保留项冲突的那部分照样比较。"""
    return sorted(set(dropped) & set(kept) if kept else dropped)


class Judge:
    """把标注和解析结果都化成同一种可比较的形状。只依赖公开的数据结构，旧版代码也能跑。"""

    def __init__(self) -> None:
        from mingshai.compile import compile_strategy
        from mingshai.guard import check_segment, check_strategy
        from mingshai.parse_rules import parse
        from mingshai.registry import CONCEPTS_BY_ID
        from mingshai.store import load_demo
        self.ds = load_demo()
        self.names = {code: name for name, code in self.ds.industries.items()}
        self.compile, self.check_segment, self.check = compile_strategy, check_segment, check_strategy
        self.parse, self.concepts = parse, CONCEPTS_BY_ID

    def want(self, run: dict) -> dict:
        conds = [(c[0], c[1], c[2], c[3] if len(c) > 3 else "absolute") for c in run.get("conditions", [])]
        for ref in run.get("concepts", []):
            cid, _, oid = ref.partition(":")
            concept = self.concepts[cid]
            option = concept.option(oid) if oid else concept.default_option
            conds += [(t.metric, t.op, list(t.value) if isinstance(t.value, tuple) else t.value, t.basis)
                      for t in option.conds]
        return {"conditions": canonical(conds), "universe": run.get("universe", "all_a"),
                "industries": sorted(run.get("industries", [])),
                "excluded_industries": still_dropped(run.get("industries", []), run.get("excluded_industries", [])),
                "exclude_bj": bool(run.get("exclude_bj", False)),
                "min_listed_days": run.get("min_listed_days", 365), "exclude_st": True}

    def got(self, query: str) -> tuple[dict, list[dict]]:
        segs = []
        for s in self.parse(query, self.ds.industries):
            fixed, err = self.check_segment(s, self.ds.industries)
            if fixed is not None and not err:
                segs.append(fixed)
        strategy, _, _ = self.compile(query, segs)
        issues = [i for i in self.check(strategy, set(self.names)) if i["severity"] == "error"]
        u = strategy.universe
        shape = {"conditions": canonical([(c.metric, c.op, c.value, c.basis) for c in strategy.conditions]),
                 "universe": u.base, "industries": sorted(self.names[c] for c in u.industries),
                 "excluded_industries": still_dropped([self.names[c] for c in u.industries], [self.names[c] for c in u.excluded_industries]),
                 "exclude_bj": u.exclude_bj, "min_listed_days": u.min_listed_days, "exclude_st": u.exclude_st}
        return shape, issues

    def empty(self, shape: dict) -> bool:
        return shape == self.want({})

    def judge(self, case: dict) -> dict:
        shape, issues = self.got(case["q"])
        codes = sorted({i.get("code") or "invalid" for i in issues})
        if "block" in case:
            want_code = case["block"]
            # 没有任何条件、也没有任何提示的“空策略”等于把整句话丢了，按放行处理
            outcome = "misread" if not issues else ("ok" if want_code in ("any", *codes) else "wrong_reason")
        elif issues:
            outcome = "false_block"
        else:
            accepted = [self.want(r) for r in [case["run"], *case.get("alt", [])]]
            outcome = "ok" if shape in accepted else "misread"
        return {"id": case["id"], "tag": case.get("tag", ""), "q": case["q"], "outcome": outcome,
                "expected": {k: case[k] for k in ("run", "block", "alt") if k in case},
                "actual": shape if not issues else None, "blocked_by": codes,
                "messages": [i["message"] for i in issues]}


def summarize(rows: list[dict]) -> dict:
    by_tag: dict[str, Counter] = {}
    for r in rows:
        by_tag.setdefault(r["tag"] or "其他", Counter())[r["outcome"]] += 1
    total = Counter(r["outcome"] for r in rows)
    n = max(len(rows), 1)
    return {"n": len(rows), **{k: total[k] for k in OUTCOMES}, "pass_rate": round(total["ok"] / n, 4),
            "by_tag": {t: {"n": sum(c.values()), **{k: c[k] for k in OUTCOMES if c[k]}} for t, c in by_tag.items()}}


def main() -> None:
    ap = argparse.ArgumentParser(description="整句意图评测（只用规则解析和演示数据，不联网、不调用模型）")
    ap.add_argument("--cases", type=Path, nargs="*", help="默认：开发集 + eval/blind 下全部盲测集")
    ap.add_argument("--package-root", type=Path, default=ROOT, help="从哪个目录加载 mingshai，用来对比旧版")
    ap.add_argument("--output", type=Path)
    ap.add_argument("--verbose", action="store_true", help="列出没通过的用例")
    ap.add_argument("--no-gate", action="store_true", help="只报数字，不因未通过而返回非零")
    a = ap.parse_args()
    sys.path.insert(0, str(a.package_root.resolve()))
    judge = Judge()
    report = {"generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
              "purpose": "Whole-query intent check on rule parsing; not real-user accuracy", "files": []}
    failed = False
    for path in a.cases or default_files():
        if not path.exists():
            raise SystemExit(f"找不到用例文件：{path}")
        cases = load_cases(path)
        gaps = {c["id"]: c["known_gap"] for c in cases if "known_gap" in c}
        rows = [judge.judge(c) for c in cases]
        s = summarize(rows)
        report["files"].append({"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                "summary": s, "rows": rows})
        print(f"{path.name}: {s['ok']}/{s['n']} ({s['pass_rate']:.1%})  放行但意思错 {s['misread']}  "
              f"误拦 {s['false_block']}  原因代码不对 {s['wrong_reason']}")
        for tag, c in s["by_tag"].items():
            rest = "  ".join(f"{k}={c[k]}" for k in OUTCOMES[1:] if k in c)
            print(f"    {tag}: {c.get('ok', 0)}/{c['n']}" + (f"  {rest}" if rest else ""))
        for r in rows:
            if r["outcome"] == "ok":
                if r["id"] in gaps:
                    failed = True
                    print(f"  ! {r['id']} 标了 known_gap 但已经通过，请去掉标记")
                continue
            # 已登记的能力缺口只允许“安全地拦下”；放行但意思错永远算失败
            tolerated = r["id"] in gaps and r["outcome"] != "misread"
            failed |= not tolerated
            if a.verbose:
                print(f"  {'·' if tolerated else '✗'} [{r['outcome']}] {r['id']} {r['q']}"
                      f"\n      期望 {json.dumps(r['expected'], ensure_ascii=False)}"
                      f"\n      得到 {json.dumps(r['actual'], ensure_ascii=False) if r['actual'] else r['messages'][:2]}")
    if a.output:
        a.output.parent.mkdir(parents=True, exist_ok=True)
        a.output.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if failed and not a.no_gate:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
