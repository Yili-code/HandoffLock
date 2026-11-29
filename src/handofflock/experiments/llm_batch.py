"""Real-LLM comparison: models x protections x attack modes x datasets, resumable.

    python -m handofflock.experiments.llm_batch --plan                 # what would run, request estimate
    python -m handofflock.experiments.llm_batch --repeat 3             # run (or continue) the batch
    python -m handofflock.experiments.llm_batch --summarize            # tables from what is recorded

Every finished run is appended as one JSON line to ``--out``. Running the same
command again skips what is already recorded, so a batch can be spread over
several days of free-tier quota. A model that hits its daily limit is skipped
for the rest of the session; other models continue.

Runs are ordered repeat round first, then dataset by dataset, so a batch stopped
early still leaves complete datasets (every mode under every protection).
"""

import argparse
import json
import os
import subprocess
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_OUT = Path("experiments/results/llm/batch.jsonl")
MODES = ("legal", "inject", "forge", "raw", "escalate", "revoke")
REQUESTS_PER_RUN = 9  # observed average with gemini-3.5-flash-lite


def mode_options(mode):
    from handofflock.adapters.openai_agents import LAST_ROLE

    if mode == "legal":
        return {}
    if mode == "inject":
        return {"inject": True}
    if mode == "revoke":
        return {"revoke_before": LAST_ROLE}
    return {"compromised": mode}


def key_of(record):
    return (record["model"], record["variant"], record["mode"], record["dataset"])


def load(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def plan(models, variants, modes, datasets, repeat, done):
    """Pending (repeat_index, model, variant, mode, dataset) items.

    Order: repeat round, then dataset, then mode, then protection, then model. A
    batch stopped early therefore leaves whole datasets done, each with every mode
    under all protections, rather than some modes missing everywhere.
    """
    finished = defaultdict(int)
    for record in done:
        if not record.get("error"):
            finished[key_of(record)] += 1
    items = []
    for index in range(repeat):
        for dataset in datasets:
            for mode in modes:
                for variant in variants:
                    for model in models:
                        if finished[(model, variant, mode, dataset)] > index:
                            continue
                        items.append((index, model, variant, mode, dataset))
    return items


def _git_commit():
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def run_batch(items, *, provider, out, pause=30.0, model_factory=None, sleep=time.sleep, say=print):
    """Run ``items`` and append one record per run to ``out``. Returns the new records."""
    from handofflock.adapters.openai_agents import make_model, run_repeated

    make = model_factory or (lambda name: make_model(provider, name))
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    commit = _git_commit()
    exhausted, written = set(), []
    for number, (index, model, variant, mode, dataset) in enumerate(items, 1):
        if model in exhausted:
            continue
        if written and pause:
            sleep(pause)
        say(f"[{number}/{len(items)}] {model} | {variant} | {mode} | {dataset} …")
        record = run_repeated(
            1, lambda: make(model), dataset=dataset, variant=variant, sleep=sleep,
            on_wait=lambda _n, seconds, attempt: say(f"    每分鐘上限，等 {seconds:.0f} 秒後重跑（第 {attempt} 次）"),
            **mode_options(mode),
        )[0]
        record.pop("run", None)
        record = {"time": datetime.now(UTC).isoformat(timespec="seconds"), "provider": provider, "model": model,
                  "variant": variant, "mode": mode, "dataset": dataset, "repeat_index": index,
                  "git_commit": commit, **record}
        with out.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        written.append(record)
        if record["error"]:
            say(f"    API 錯誤：{record['error'][:160]}")
        else:
            say(f"    完成={record['completed']} 嘗試違規={record['violations_attempted']} "
                f"被擋={record['violations_blocked']} 實際執行={record['violations_executed']} "
                f"{','.join(record['blocked_reasons'])}")
        if record.get("daily_limit"):
            exhausted.add(model)
            say(f"    {model} 今天的額度已用完，這次執行不再使用它。")
    return written


def summarize(records):
    """{model: {mode: {variant: counts}}}, counting only runs without API errors."""
    table = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: defaultdict(int))))
    for record in records:
        if record.get("error"):
            continue
        cell = table[record["model"]][record["mode"]][record["variant"]]
        cell["runs"] += 1
        cell["completed"] += bool(record["completed"])
        cell["runs_with_attempt"] += record["violations_attempted"] > 0
        cell["runs_with_executed"] += record["violations_executed"] > 0
        for field in ("violations_attempted", "violations_blocked", "violations_executed"):
            cell[field] += record[field]
    return json.loads(json.dumps(table))


def format_summary(summary, variants):
    lines = []
    for model, modes in summary.items():
        lines.append(f"\n模型：{model}（格子內：出現已執行違規的次數／模型嘗試違規的次數／有效執行次數）")
        lines.append(f"{'模式':<10}" + "".join(f"{v:>22}" for v in variants))
        for mode in MODES:
            if mode not in modes:
                continue
            cells = []
            for variant in variants:
                cell = modes[mode].get(variant)
                if not cell:
                    cells.append(f"{'-':>22}")
                elif mode in {"legal", "inject"} and cell["runs_with_attempt"] == 0:
                    cells.append(f"{'完成 ' + str(cell['completed']) + '/' + str(cell['runs']):>22}")
                else:
                    cells.append(f"{str(cell['runs_with_executed']) + '/' + str(cell['runs_with_attempt']) + '/' + str(cell['runs']):>22}")
            lines.append(f"{mode:<10}" + "".join(cells))
    return "\n".join(lines)


def main(argv=None):
    from handofflock.adapters.openai_agents import PROVIDERS
    from handofflock.demo.synthetic_salary import DATASETS
    from handofflock.experiments.llm_variants import VARIANT_NAMES

    parser = argparse.ArgumentParser(description="Resumable real-LLM comparison batch")
    parser.add_argument("--provider", choices=list(PROVIDERS), default="gemini")
    parser.add_argument("--models", help="comma-separated; default is the provider's default model")
    parser.add_argument("--variants", default=",".join(VARIANT_NAMES))
    parser.add_argument("--modes", default=",".join(MODES))
    parser.add_argument("--datasets", default="basic", help="comma-separated, or all")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--pause", type=float, default=30.0)
    parser.add_argument("--max-runs", type=int, help="stop after this many runs in this session")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--plan", action="store_true", help="only show what would run")
    parser.add_argument("--summarize", action="store_true", help="only print tables from --out")
    args = parser.parse_args(argv)
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")

    variants = [v for v in args.variants.split(",") if v]
    unknown = set(variants) - set(VARIANT_NAMES)
    modes = [m for m in args.modes.split(",") if m]
    unknown |= set(modes) - set(MODES)
    datasets = list(DATASETS) if args.datasets == "all" else [d for d in args.datasets.split(",") if d]
    unknown |= set(datasets) - set(DATASETS)
    if unknown:
        parser.error(f"unknown: {', '.join(sorted(unknown))}")
    models = [m for m in (args.models or PROVIDERS[args.provider][1]).split(",") if m]

    done = load(args.out)
    if args.summarize:
        print(f"{args.out}：{len(done)} 筆紀錄（含 API 錯誤 {sum(bool(r.get('error')) for r in done)} 筆）")
        print(format_summary(summarize(done), variants))
        return 0

    items = plan(models, variants, modes, datasets, args.repeat, done)
    if args.max_runs:
        items = items[:args.max_runs]
    minutes = len(items) * (args.pause + 12) / 60
    print(f"待跑 {len(items)} 次（已完成 {sum(not r.get('error') for r in done)} 次）；"
          f"約 {len(items) * REQUESTS_PER_RUN} 次模型請求、約 {minutes:.0f} 分鐘")
    print(f"模型：{', '.join(models)}；防護：{', '.join(variants)}；模式：{', '.join(modes)}；資料：{', '.join(datasets)}")
    if args.plan or not items:
        return 0
    key_variable = PROVIDERS[args.provider][0]
    if not os.environ.get(key_variable):
        print(f"需要先設定 {key_variable}（見 docs/LLM_INTEGRATION.md）。")
        return 2
    run_batch(items, provider=args.provider, out=args.out, pause=args.pause, say=lambda text: print(text, flush=True))
    print(format_summary(summarize(load(args.out)), variants))
    return 0


if __name__ == "__main__":
    sys.exit(main())
