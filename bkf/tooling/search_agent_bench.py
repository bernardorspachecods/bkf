"""Measure how well Claude agents find documents with and without bkf search.

Subcommands: run (agents answer questions in a snapshot of a repository), pool
(list the unjudged documents the runs returned, for a person to grade), and
report (summaries, paired comparisons and per-question tables).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import posixpath
import random
import re
import statistics
import subprocess
import sys
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from search_eval import InputError, _read_qrels, _read_questions, ndcg, recall

CONDITIONS = ("free", "informed", "directed")
ALLOWED_TOOLS = ("Read", "Bash(ls:*)", "Bash(find:*)", "Bash(grep:*)", "Bash(rg:*)",
                 "Bash(cat:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(wc:*)")
SEARCH_ALLOWED = "Bash(bkf search:*)"
SEARCH_DISALLOWED = "Bash(bkf search:*),Bash(bkf:*)"
INSTRUCTION = ("Find the documents in this repository that answer this question. Do not change any file. "
               'End your reply with one line of JSON: {"documents": [...]} with at most 5 paths, '
               "most relevant first, each starting with / at the repository root (for example /MAP.md).")
CONDITION_LINES = {
    "free": "",
    "informed": ('This repository has bkf search "<query>", a ranked passage search over its documents '
                 "(bkf search --help lists the options). Use it if it helps."),
    "directed": ("Start with bkf search \"<query>\" (a ranked passage search over this repository's documents; "
                 "bkf search --help lists the options), then read the documents it points to before answering."),
}
RESULT_KEY = ("condition", "qid", "repeat", "model")
TOKEN_FIELDS = {"input_tokens": "input_tokens", "output_tokens": "output_tokens",
                "cache_read_tokens": "cache_read_input_tokens",
                "cache_creation_tokens": "cache_creation_input_tokens"}
BOOTSTRAP_RESAMPLES = 2000


class BenchError(Exception):
    pass


@dataclass(frozen=True)
class Job:
    qid: str
    repeat: int
    condition: str


@dataclass
class Launch:
    stdout: str = ""
    stderr: str = ""
    returncode: int | None = None
    timed_out: bool = False


Runner = Callable[..., Launch]


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def run_process(argv: list[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None,
                timeout: float | None = None) -> Launch:
    try:
        proc = subprocess.run(argv, cwd=cwd, env=dict(env) if env is not None else None,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        return Launch(_text(exc.stdout), _text(exc.stderr), None, True)
    except OSError as exc:
        return Launch("", str(exc), None, False)
    return Launch(proc.stdout, proc.stderr, proc.returncode, False)


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def agent_environment(environ: Mapping[str, str]) -> dict[str, str]:
    return {key: value for key, value in environ.items()
            if not key.startswith("CLAUDE_CODE_") and key != "CLAUDE_EFFORT"}


def build_command(prompt: str, *, condition: str, model: str, effort: str, max_turns: int,
                  appended: str) -> list[str]:
    if condition not in CONDITIONS:
        raise BenchError(f"unknown condition {condition!r}")
    allowed = list(ALLOWED_TOOLS)
    if condition != "free":
        allowed.append(SEARCH_ALLOWED)
    argv = ["claude", "-p", prompt, "--model", model, "--effort", effort,
            "--output-format", "stream-json", "--verbose", "--max-turns", str(max_turns),
            "--permission-mode", "dontAsk", "--setting-sources", "project", "--strict-mcp-config",
            "--no-session-persistence", "--tools", "Bash,Read", "--allowedTools", ",".join(allowed)]
    if condition == "free":
        argv += ["--disallowedTools", SEARCH_DISALLOWED]
    argv += ["--append-system-prompt", appended]
    return argv


def appended_text(orient: str, condition: str) -> str:
    head = orient.rstrip("\n")
    line = CONDITION_LINES[condition]
    return f"{head}\n\n{line}" if line else head


def prompt_for(question: str) -> str:
    return f"{question}\n\n{INSTRUCTION}"


@dataclass
class Stream:
    init: dict[str, Any] | None
    result: dict[str, Any] | None
    tool_uses: list[dict[str, Any]]


def parse_stream(text: str) -> Stream:
    init: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    tool_uses: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init" and init is None:
            init = event
        elif kind == "result":
            result = event
        elif kind == "assistant":
            content = (event.get("message") or {}).get("content") or []
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                block_id = block.get("id")
                if block_id is not None:
                    if block_id in seen:
                        continue
                    seen.add(block_id)
                tool_uses.append(block)
    return Stream(init, result, tool_uses)


def _is_search_command(block: dict[str, Any]) -> bool:
    if block.get("name") != "Bash":
        return False
    command = (block.get("input") or {}).get("command", "")
    return "bkf search" in str(command)


_DECODER = json.JSONDecoder()


def normalize_path(raw: str, snapshot: Path) -> str | None:
    path = raw.strip().split("#", 1)[0]
    path = re.sub(r":\d+(?::\d+)?$", "", path).strip()
    if not path:
        return None
    if path.startswith("/"):
        real = Path(path).resolve()
        root = snapshot.resolve()
        if real.is_relative_to(root) and real != root:
            return "/" + real.relative_to(root).as_posix()
        normalized = posixpath.normpath(path)
    else:
        normalized = posixpath.normpath(path)
    normalized = "/" + normalized.lstrip("/")
    return None if normalized == "/" else normalized


def extract_documents(reply: str, snapshot: Path) -> list[str]:
    best: tuple[int, list[Any]] | None = None
    for index, char in enumerate(reply):
        if char != "{":
            continue
        try:
            obj, end = _DECODER.raw_decode(reply, index)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("documents"), list):
            if best is None or end >= best[0]:
                best = (end, obj["documents"])
    if best is None:
        return []
    paths: list[str] = []
    for raw in best[1]:
        if not isinstance(raw, str):
            continue
        path = normalize_path(raw, snapshot)
        if path is not None and path not in paths:
            paths.append(path)
        if len(paths) == 5:
            break
    return paths


def score(documents: list[str], relevance: dict[str, int], error: str | None) -> tuple[float, float | None]:
    recall5 = recall(documents, relevance, k=5, minimum_grade=2)
    if error is not None:
        return 0.0, (0.0 if recall5 is not None else None)
    return ndcg(documents, relevance, 5), recall5


def is_infra(row: dict[str, Any]) -> bool:
    return str(row.get("error") or "").startswith("infra:")


def build_row(job: Job, *, model: str, effort: str, launch: Launch, snapshot: Path,
              relevance: dict[str, int]) -> dict[str, Any]:
    stream = parse_stream(launch.stdout)
    result = None if launch.timed_out else stream.result
    init = stream.init or {}
    denials: list[Any] = []
    usage: dict[str, Any] | None = None
    row: dict[str, Any] = {
        "condition": job.condition, "qid": job.qid, "repeat": job.repeat, "model": model, "effort": effort,
        "documents": [], "ndcg5": None, "recall5": None,
        "input_tokens": None, "output_tokens": None, "cache_read_tokens": None,
        "cache_creation_tokens": None, "total_tokens": None, "cost_usd": None, "num_turns": None,
        "tool_calls": len(stream.tool_uses),
        "search_calls": sum(1 for block in stream.tool_uses if _is_search_command(block)),
        "search_denied": 0, "permission_denials": None,
        "permission_mode": init.get("permissionMode"), "tools": init.get("tools"),
        "duration_ms": None, "error": None,
    }
    if result is None and not launch.timed_out:
        message = _first_line(launch.stderr) or f"no result event, exit {launch.returncode}"
        row["error"] = f"infra: {message}"
        return row
    if launch.timed_out:
        row["error"] = "timeout"
        reply = ""
    else:
        usage = result.get("usage") or {}
        reply = result.get("result") or ""
        if not isinstance(reply, str):
            reply = json.dumps(reply)
        denials = result.get("permission_denials") or []
        row["permission_denials"] = len(denials)
        row["cost_usd"] = result.get("total_cost_usd")
        row["num_turns"] = result.get("num_turns")
        row["duration_ms"] = result.get("duration_ms")
        subtype = result.get("subtype")
        if subtype != "success":
            row["error"] = str(subtype)
    if usage is not None:
        counts = [usage.get(stream_key) or 0 for stream_key in TOKEN_FIELDS.values()]
        for field, value in zip(TOKEN_FIELDS, counts):
            row[field] = value
        row["total_tokens"] = sum(counts)
    row["search_denied"] = sum(1 for denial in denials
                               if "bkf search" in json.dumps(
                                   denial.get("tool_input", denial) if isinstance(denial, dict) else denial))
    documents = extract_documents(reply, snapshot)
    if row["error"] is None and not documents:
        row["error"] = "no documents"
    row["documents"] = documents
    row["ndcg5"], row["recall5"] = score(documents, relevance, row["error"])
    return row


def create_snapshot(repo: Path, snapshot: Path, hides: list[str], tool: Runner) -> None:
    argv = ["rsync", "-a", "--delete", "--exclude", ".git", "--exclude", ".claude"]
    for hide in hides:
        argv += ["--exclude", "/" + hide.strip("/")]
    argv += [f"{repo}/", f"{snapshot}/"]
    result = tool(argv)
    if result.timed_out or result.returncode != 0:
        raise BenchError(f"rsync failed: {_first_line(result.stderr) or result.returncode}")


def load_results(directory: Path) -> dict[tuple[Any, ...], dict[str, Any]]:
    path = directory / "results.jsonl"
    if not path.is_file():
        raise BenchError(f"{path}: no results.jsonl")
    latest: dict[tuple[Any, ...], dict[str, Any]] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise BenchError(f"{path}: line {number}: {exc.msg}") from exc
        latest[tuple(row.get(field) for field in RESULT_KEY)] = row
    return latest


def _parse_only(text: str | None, questions: dict[str, str]) -> set[str] | None:
    if text is None:
        return None
    wanted = {item.strip() for item in text.split(",") if item.strip()}
    unknown = sorted(wanted - set(questions))
    if unknown:
        raise BenchError(f"--only names unknown question id(s): {', '.join(unknown)}")
    return wanted


def cmd_run(args: argparse.Namespace, *, launcher: Runner = run_process, tool: Runner = run_process) -> int:
    conditions = [item.strip() for item in args.conditions.split(",") if item.strip()]
    for condition in conditions:
        if condition not in CONDITIONS:
            raise BenchError(f"unknown condition {condition!r}")
    if args.repeats < 1 or args.jobs < 1 or args.timeout <= 0 or args.max_turns < 1:
        raise BenchError("--repeats, --jobs and --max-turns must be at least 1 and --timeout positive")
    repo = args.repo.resolve()
    if not repo.is_dir():
        raise BenchError(f"--repo is not a directory: {args.repo}")
    snapshot = args.work.resolve()
    out = args.out.resolve()
    for guarded in (repo, snapshot):
        if out == guarded or out.is_relative_to(guarded):
            raise BenchError(f"--out must be outside {guarded}")

    questions = _read_questions(args.questions)
    qrels = _read_qrels(args.qrels)
    only = _parse_only(args.only, questions)
    jobs: list[Job] = []
    for qid in questions:
        if only is not None and qid not in only:
            continue
        if qid not in qrels:
            print(f"search-agent-bench: warning: question {qid!r} has no qrels; skipped", file=sys.stderr)
            continue
        for repeat in range(1, args.repeats + 1):
            jobs.extend(Job(qid, repeat, condition) for condition in conditions)
    random.Random(args.seed).shuffle(jobs)

    if not snapshot.exists():
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        create_snapshot(repo, snapshot, list(args.hide), tool)
        warm = tool(["bkf", "search", "warmup", "--cwd", str(snapshot), "--limit", "1"])
        if warm.timed_out or warm.returncode != 0:
            print(f"search-agent-bench: warning: bkf search warmup failed: {_first_line(warm.stderr)}",
                  file=sys.stderr)
    orient = tool(["bkf", "orient", "--cwd", str(snapshot)])
    if orient.timed_out or orient.returncode != 0:
        raise BenchError(f"bkf orient failed: {_first_line(orient.stderr) or orient.returncode}")

    out.mkdir(parents=True, exist_ok=True)
    results_path = out / "results.jsonl"
    done = {key for key, row in load_results(out).items() if not is_infra(row)} \
        if results_path.exists() else set()
    pending = [job for job in jobs if (job.condition, job.qid, job.repeat, args.model) not in done]
    print(f"search-agent-bench: {len(pending)} run(s) to start, {len(jobs) - len(pending)} already done",
          file=sys.stderr)

    environment = agent_environment(os.environ)

    def start(job: Job) -> Launch:
        argv = build_command(prompt_for(questions[job.qid]), condition=job.condition, model=args.model,
                             effort=args.effort, max_turns=args.max_turns,
                             appended=appended_text(orient.stdout, job.condition))
        return launcher(argv, cwd=snapshot, env=environment, timeout=args.timeout)

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(start, job): job for job in pending}
        for number, future in enumerate(as_completed(futures), 1):
            job = futures[future]
            launch = future.result()
            raw_path = out / job.condition / f"{job.qid}-r{job.repeat}.jsonl"
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            raw_path.write_text(launch.stdout, encoding="utf-8")
            row = build_row(job, model=args.model, effort=args.effort, launch=launch, snapshot=snapshot,
                            relevance=qrels[job.qid])
            with results_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")
            print(f"[{number}/{len(pending)}] {job.condition} {job.qid} r{job.repeat}: "
                  f"nDCG@5={row['ndcg5']} error={row['error']}", file=sys.stderr)
    return 0


def read_pool(path: Path) -> dict[str, dict[str, int]]:
    try:
        stream = path.open(encoding="utf-8", newline="")
    except OSError as exc:
        raise BenchError(f"{path}: {exc}") from exc
    grades: dict[str, dict[str, int]] = {}
    with stream:
        reader = csv.reader(stream, delimiter="\t")
        if next(reader, None) != ["qid", "path", "grade"]:
            raise BenchError(f"{path}: line 1: expected the header qid, path, grade")
        for row in reader:
            if len(row) != 3:
                raise BenchError(f"{path}: line {reader.line_num}: expected 3 columns, found {len(row)}")
            qid, document, grade = row
            if not grade.strip():
                continue
            if not grade.strip().isdigit():
                raise BenchError(f"{path}: line {reader.line_num}: grade must be a non-negative integer")
            grades.setdefault(qid, {})[document] = int(grade)
    return grades


def apply_pool(qrels: dict[str, dict[str, int]], pool: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    merged = {qid: dict(judgments) for qid, judgments in qrels.items()}
    for qid, judgments in pool.items():
        if qid in merged:
            for document, grade in judgments.items():
                merged[qid].setdefault(document, grade)
    return merged


def cmd_pool(args: argparse.Namespace) -> int:
    qrels = _read_qrels(args.qrels)
    order = {qid: index for index, qid in enumerate(qrels)}
    found: set[tuple[str, str]] = set()
    for directory in args.dirs:
        for row in load_results(directory).values():
            qid = row.get("qid")
            if qid not in qrels:
                continue
            for document in row.get("documents") or []:
                if document not in qrels[qid]:
                    found.add((qid, document))
    lines = ["qid\tpath\tgrade"]
    lines += [f"{qid}\t{document}\t" for qid, document in sorted(found, key=lambda item: (order[item[0]], item[1]))]
    args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"search-agent-bench: wrote {len(found)} unjudged document(s) to {args.out}", file=sys.stderr)
    return 0


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def bootstrap_interval(values: list[float], seed: int) -> list[float] | None:
    if not values:
        return None
    rng = random.Random(seed)
    count = len(values)
    means = sorted(sum(values[rng.randrange(count)] for _ in range(count)) / count
                   for _ in range(BOOTSTRAP_RESAMPLES))
    return [means[int(0.025 * BOOTSTRAP_RESAMPLES)], means[int(0.975 * BOOTSTRAP_RESAMPLES) - 1]]


def rescore(rows: list[dict[str, Any]], qrels: dict[str, dict[str, int]] | None) -> list[dict[str, Any]]:
    if qrels is None:
        return rows
    rescored = []
    for row in rows:
        copy = dict(row)
        if not is_infra(row):
            relevance = qrels.get(row["qid"])
            if relevance is None:
                copy["ndcg5"] = copy["recall5"] = None
            else:
                copy["ndcg5"], copy["recall5"] = score(row.get("documents") or [], relevance, row.get("error"))
        rescored.append(copy)
    return rescored


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    live = [row for row in rows if not is_infra(row)]

    def values(field: str) -> list[float]:
        return [row[field] for row in live if row.get(field) is not None]

    def share(predicate: Callable[[dict[str, Any]], bool]) -> float | None:
        return sum(1 for row in live if predicate(row)) / len(live) if live else None

    return {
        "runs": len(rows),
        "infra_errors": len(rows) - len(live),
        "agent_errors": sum(1 for row in live if row.get("error")),
        "mean_ndcg5": _mean(values("ndcg5")),
        "mean_recall5": _mean(values("recall5")),
        "mean_total_tokens": _mean(values("total_tokens")),
        "median_total_tokens": _median(values("total_tokens")),
        "mean_output_tokens": _mean(values("output_tokens")),
        "mean_cost_usd": _mean(values("cost_usd")),
        "median_cost_usd": _median(values("cost_usd")),
        "mean_num_turns": _mean(values("num_turns")),
        "mean_tool_calls": _mean(values("tool_calls")),
        "share_search_calls": share(lambda row: (row.get("search_calls") or 0) > 0),
        "share_search_denied": share(lambda row: (row.get("search_denied") or 0) > 0),
    }


def _question_means(rows: list[dict[str, Any]], field: str) -> dict[tuple[str, str], list[float]]:
    grouped: dict[tuple[str, str], list[float]] = {}
    for row in rows:
        if is_infra(row) or row.get(field) is None:
            continue
        grouped.setdefault((row["condition"], row["qid"]), []).append(row[field])
    return grouped


def compare_to_free(rows: list[dict[str, Any]], seed: int) -> dict[str, Any]:
    comparisons: dict[str, Any] = {}
    ndcg_means = _question_means(rows, "ndcg5")
    cost_means = _question_means(rows, "cost_usd")
    qids = sorted({row["qid"] for row in rows})
    for condition in CONDITIONS[1:]:
        if not any(row["condition"] == condition for row in rows):
            continue
        pairs: dict[str, list[float]] = {"ndcg": [], "cost": []}
        for name, means in (("ndcg", ndcg_means), ("cost", cost_means)):
            for qid in qids:
                free, other = means.get(("free", qid)), means.get((condition, qid))
                if free and other:
                    pairs[name].append(_mean(other) - _mean(free))
        comparisons[condition] = {
            "questions": len(pairs["ndcg"]),
            "ndcg5_difference": _mean(pairs["ndcg"]),
            "ndcg5_ci95": bootstrap_interval(pairs["ndcg"], seed),
            "cost_questions": len(pairs["cost"]),
            "cost_usd_difference": _mean(pairs["cost"]),
            "cost_usd_ci95": bootstrap_interval(pairs["cost"], seed),
        }
    return comparisons


def per_question(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    means = _question_means(rows, "ndcg5")
    table = []
    for qid in sorted({row["qid"] for row in rows}):
        conditions = {}
        for condition in CONDITIONS:
            values = means.get((condition, qid))
            if values:
                conditions[condition] = {
                    "ndcg5": _mean(values),
                    "spread": (max(values) - min(values)) if len(values) > 1 else None,
                    "runs": len(values),
                }
        table.append({"qid": qid, "conditions": conditions})
    return table


def build_report(rows: list[dict[str, Any]], seed: int) -> dict[str, Any]:
    models: dict[str, Any] = {}
    for model in sorted({str(row.get("model")) for row in rows}):
        model_rows = [row for row in rows if str(row.get("model")) == model]
        conditions = {}
        for condition in CONDITIONS:
            group = [row for row in model_rows if row["condition"] == condition]
            if group:
                conditions[condition] = summarize(group)
        models[model] = {"conditions": conditions, "comparisons": compare_to_free(model_rows, seed),
                         "questions": per_question(model_rows)}
    return {"models": models}


def _fmt(value: float | None, digits: int = 3) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def render_report(report: dict[str, Any]) -> str:
    lines: list[str] = []
    for model, body in report["models"].items():
        lines.append(f"model {model}")
        lines.append("condition  runs  infra  agent  nDCG@5  recall@5  tok mean  tok median  out mean  "
                     "cost mean  cost median  turns  tools  search>0  denied>0")
        for condition, stats in body["conditions"].items():
            lines.append(
                f"{condition:<10} {stats['runs']:>4}  {stats['infra_errors']:>5}  {stats['agent_errors']:>5}  "
                f"{_fmt(stats['mean_ndcg5']):>6}  {_fmt(stats['mean_recall5']):>8}  "
                f"{_fmt(stats['mean_total_tokens'], 0):>8}  {_fmt(stats['median_total_tokens'], 0):>10}  "
                f"{_fmt(stats['mean_output_tokens'], 0):>8}  {_fmt(stats['mean_cost_usd'], 4):>9}  "
                f"{_fmt(stats['median_cost_usd'], 4):>11}  {_fmt(stats['mean_num_turns'], 1):>5}  "
                f"{_fmt(stats['mean_tool_calls'], 1):>5}  {_fmt(stats['share_search_calls'], 2):>8}  "
                f"{_fmt(stats['share_search_denied'], 2):>8}")
        lines.append("difference from free (condition minus free), with 95% bootstrap interval:")
        for condition, cmp in body["comparisons"].items():
            ndcg_ci = cmp["ndcg5_ci95"] or [None, None]
            cost_ci = cmp["cost_usd_ci95"] or [None, None]
            lines.append(f"  {condition}: nDCG@5 {_fmt(cmp['ndcg5_difference'])} "
                         f"[{_fmt(ndcg_ci[0])}, {_fmt(ndcg_ci[1])}] over {cmp['questions']} question(s); "
                         f"cost_usd {_fmt(cmp['cost_usd_difference'], 4)} "
                         f"[{_fmt(cost_ci[0], 4)}, {_fmt(cost_ci[1], 4)}]")
        lines.append("per question (mean nDCG@5 by condition, spread between repeats):")
        for entry in body["questions"]:
            cells = [f"{condition}={_fmt(value['ndcg5'])} (spread {_fmt(value['spread'])}, n={value['runs']})"
                     for condition, value in entry["conditions"].items()]
            lines.append(f"  {entry['qid']}: " + "  ".join(cells))
        lines.append("")
    return "\n".join(lines) if lines else "no results\n"


def cmd_report(args: argparse.Namespace) -> int:
    if args.pool is not None and args.qrels is None:
        raise BenchError("--pool needs --qrels")
    qrels = None
    if args.qrels is not None:
        qrels = _read_qrels(args.qrels)
        if args.pool is not None:
            qrels = apply_pool(qrels, read_pool(args.pool))
    rows: list[dict[str, Any]] = []
    for directory in args.dirs:
        rows.extend(load_results(directory).values())
    report = build_report(rescore(rows, qrels), args.seed)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        sys.stdout.write(render_report(report))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="search_agent_bench.py", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run the agents and record their answers")
    run.add_argument("questions", type=Path, help="TSV file with id and question columns")
    run.add_argument("qrels", type=Path, help="JSON relevance judgments keyed by question id")
    run.add_argument("--repo", type=Path, required=True, help="repository to copy into the snapshot")
    run.add_argument("--work", type=Path, required=True, help="snapshot folder the agents run in")
    run.add_argument("--out", type=Path, required=True, help="folder for results.jsonl and raw streams")
    run.add_argument("--conditions", default=",".join(CONDITIONS), help="comma-separated conditions")
    run.add_argument("--hide", action="append", default=[], help="repo-relative path to leave out of the snapshot")
    run.add_argument("--model", default="haiku")
    run.add_argument("--effort", default="medium")
    run.add_argument("--repeats", type=int, default=2)
    run.add_argument("--jobs", type=int, default=4, help="agents run in parallel")
    run.add_argument("--seed", type=int, default=1, help="shuffle seed for the run order")
    run.add_argument("--only", help="comma-separated question ids to run")
    run.add_argument("--timeout", type=float, default=600, help="seconds per agent")
    run.add_argument("--max-turns", type=int, default=40)

    pool = commands.add_parser("pool", help="list the unjudged documents the runs returned")
    pool.add_argument("qrels", type=Path)
    pool.add_argument("dirs", nargs="+", type=Path)
    pool.add_argument("--out", type=Path, required=True)

    report = commands.add_parser("report", help="summarize runs and compare conditions")
    report.add_argument("dirs", nargs="+", type=Path)
    report.add_argument("--qrels", type=Path, help="rescore nDCG@5 and recall@5 from these judgments")
    report.add_argument("--pool", type=Path, help="graded pool TSV added to the qrels (needs --qrels)")
    report.add_argument("--json", action="store_true", help="print the numbers as JSON")
    report.add_argument("--seed", type=int, default=1, help="bootstrap seed")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            return cmd_run(args)
        if args.command == "pool":
            return cmd_pool(args)
        return cmd_report(args)
    except (BenchError, InputError) as exc:
        print(f"search-agent-bench: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
