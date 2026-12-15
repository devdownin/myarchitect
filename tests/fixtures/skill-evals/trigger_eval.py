"""Évaluation du déclenchement des deux skills maîtres, adaptée de skill-creator/run_eval.py.

Fonctionne sous Windows et Linux. Les deux skills sont exposés ensemble comme commandes projet
(concurrence réelle). Pour chaque configuration de descriptions et chaque requête, `claude -p --max-turns 1`
est lancé N fois ; on relève quel skill est appelé en premier (outil Skill ou lecture du fichier).
Les skills globaux de même nom sont déplacés le temps du run puis restaurés.

Usage : python trigger_eval.py <dossier> <passages> <workers> [indices de requêtes…]
(`<dossier>/eval_input.json` = {cases, configs: {nom: {skill: description}}} ; `CONFIGS=a,b` pour filtrer).
"""

import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(sys.argv[1])
RUNS = int(sys.argv[2])
WORKERS = int(sys.argv[3])
ONLY = sys.argv[4:]
data = json.loads((ROOT / "eval_input.json").read_text(encoding="utf-8"))
SKILLS = ["software-architecture-audit", "software-specification-discovery"]
GLOBAL = Path.home() / ".claude" / "skills"
BACKUP = Path.home() / ".claude" / "skills-eval-backup"


def setup(cfg: str) -> Path:
    proj = ROOT / cfg
    cmd = proj / ".claude" / "commands"
    if proj.exists():
        shutil.rmtree(proj)
    cmd.mkdir(parents=True)
    for name, desc in data["configs"][cfg].items():
        ind = "\n  ".join(desc.split("\n"))
        (cmd / f"{name}.md").write_text(
            f"---\ndescription: |\n  {ind}\n---\n\n# {name}\n\nThis skill handles: {desc}\n", encoding="utf-8"
        )
    return proj


def first_hit(ev: dict) -> str | None:
    if ev.get("type") == "result" and ev.get("is_error"):
        return "error:" + str(ev.get("subtype"))
    if ev.get("type") != "assistant":
        return None
    for c in ev.get("message", {}).get("content", []):
        if c.get("type") != "tool_use":
            continue
        blob = json.dumps(c.get("input", {}), ensure_ascii=False)
        if c.get("name") in ("Skill", "SlashCommand", "Read"):
            for s in SKILLS:
                if s in blob:
                    return s
        return f"other:{c.get('name')}"
    return None


def run_one(cfg: str, proj: Path, case: dict, i: int) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    p = subprocess.Popen(
        ["claude", "-p", case["query"], "--output-format", "stream-json", "--verbose", "--max-turns", "1"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=proj,
        env=env,
    )
    hit, t0 = None, time.time()
    try:
        for raw in p.stdout:
            if time.time() - t0 > 90:
                break
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            hit = first_hit(ev)
            if hit:
                break
    finally:
        p.kill()
    return {"config": cfg, "query": case["query"], "expected": case["expected"], "run": i, "hit": hit}


def main() -> None:
    moved = []
    BACKUP.mkdir(exist_ok=True)
    try:
        for s in SKILLS:
            if (GLOBAL / s).exists():
                shutil.move(str(GLOBAL / s), str(BACKUP / s))
                moved.append(s)
        wanted = os.environ.get("CONFIGS", ",".join(data["configs"])).split(",")
        projs = {cfg: setup(cfg) for cfg in data["configs"] if cfg in wanted}
        cases = [c for k, c in enumerate(data["cases"]) if not ONLY or str(k) in ONLY]
        jobs = [(cfg, projs[cfg], c, i) for cfg in projs for c in cases for i in range(RUNS)]
        out = []
        with ThreadPoolExecutor(WORKERS) as ex:
            for n, r in enumerate(ex.map(lambda j: run_one(*j), jobs), 1):
                out.append(r)
                print(f"{n}/{len(jobs)} {r['config']} {r['hit']} <- {r['query'][:50]}", flush=True)
        target = ROOT / ("results-" + "-".join(projs) + ".json")
        target.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    finally:
        for s in moved:
            shutil.move(str(BACKUP / s), str(GLOBAL / s))
        print("RESTORED", moved, flush=True)


if __name__ == "__main__":
    main()
