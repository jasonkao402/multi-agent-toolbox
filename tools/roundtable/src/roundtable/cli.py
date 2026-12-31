from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path
from time import perf_counter

from roundtable import display, tasks, telemetry, telemetry_cli
from roundtable import judge as judging
from roundtable.config import RoundtableError, load_repo_config, load_user_config, reviewer_names
from roundtable.context import build_context, tracked_files
from roundtable.providers import DEFAULT_TIMEOUT_MINUTES, PROVIDERS, load_provider
from roundtable.render import to_markdown
from roundtable.repo import checkout_root, main_checkout
from roundtable.reviewers import build_prompt, is_agent, review_all
from roundtable.runs import Run, code_fingerprint, dump
from roundtable.target import load_diff, load_document


def warn(message: str) -> None:
    print(f"⚠️ {message}", file=sys.stderr)


def emit(data):
    print(json.dumps(data, ensure_ascii=False, default=str, allow_nan=False))


def start_run(args: argparse.Namespace, names: list[str]) -> tuple[Run | None, dict]:
    """Collect everything that goes out and store it as a new run; None for a dry run."""
    checkout, main = checkout_root(args.repo), main_checkout(args.repo)
    config = load_repo_config(main)
    document = load_document(args.target, checkout, main, config) if args.target else None
    if args.diff:
        target = load_diff(args.diff, checkout, config)
        if document:
            if tasks.acceptance(document.text) == []:
                msg = f"{document.label} 的「驗收條件」是空的，沒有東西可以驗收"
                raise RoundtableError(msg)
            target = replace(target, task=document.text, task_label=document.label)
    else:
        target = document
    baseline = judging.load_baseline(args.baseline) if args.baseline else None
    selected = (baseline or {}).get("context_files", []) + args.context
    agents = [name for name in names if is_agent(name)]
    only_agents = len(agents) == len(names)
    # the limit is about the size of one API prompt; an agent opens files as it needs them
    limits = replace(config, max_context_chars=sys.maxsize) if only_agents else config
    context = build_context(checkout, limits, target.all_text, selected)

    notes = []
    if target.skipped:
        notes.append(f"不在送出的 diff 裡：{'、'.join(target.skipped)}")
    if context.mentioned and not only_agents:
        notes.append(f"標的提到但沒有附上全文：{'、'.join(context.mentioned)}")
    plan = dict(title=target.title, chars=len(target.all_text), agents=agents, reviewers=names,
                tracked=len(tracked_files(checkout)) if agents and config.send_code else None,
                send_code=config.send_code, skipped=target.skipped, mentioned=context.mentioned,
                prompt_chars=None if only_agents else len(build_prompt(target, context)),
                files=[dict(path=name, chars=len(text)) for name, text in context.files], warnings=notes)
    if not args.json:
        display.review_plan(plan, args.files)
        for note in notes:
            warn(note)
    if args.dry_run:
        if args.json:
            emit(dict(dry_run=True, **plan))
        else:
            print(f"dry run：沒有呼叫 {', '.join(names)}")
        return None, plan
    return Run.create(main, target, context, baseline, {
        "checkout": str(checkout), "send_code": config.send_code,
        "code": code_fingerprint(checkout) if config.send_code else None, "reviewers": names}), plan


def code_changed(run: Run) -> bool:
    """Raises when the code of the run is gone."""
    if not run.meta["send_code"]:
        return False
    checkout = Path(run.meta["checkout"])
    if not checkout.is_dir():
        msg = f"評審時的程式碼資料夾已經不在：{checkout}"
        raise RoundtableError(msg)
    return code_fingerprint(checkout) != run.meta["code"]


def cmd_review(args: argparse.Namespace) -> int:
    if bool(args.resume) == bool(args.target or args.diff):
        msg = "要指定 --target、--diff（可以一起用），或只用 --resume"
        raise RoundtableError(msg)
    config = load_user_config()
    if args.resume:
        if args.context or args.baseline or args.dry_run:
            msg = "--resume 沿用原本的 run，不能再加 --context、--baseline 或 --dry-run"
            raise RoundtableError(msg)
        run = Run.load(main_checkout(args.repo), args.resume)
        if (run.path / "report.md").exists():
            msg = f"{run.meta['id']} 已經裁判完，不能再補評審"
            raise RoundtableError(msg)
        plan = None
        if args.files and not args.json:
            for name in run.meta["context_files"]:
                print(" ", name)
    else:
        run, plan = start_run(args, reviewer_names(config))
        if run is None:
            return 0
    failures = {}
    notes = list(plan["warnings"]) if plan else []

    done = run.reviews()
    pending = [name for name in run.meta["reviewers"] if name not in done]
    if any(map(is_agent, pending)) and code_changed(run):
        notes.append("程式碼在這個 run 建立之後改過，評審看到的會和標的對不上")
        if not args.json:
            warn(notes[-1])
    if pending and not args.json:
        print(f"評審中：{', '.join(pending)} …", flush=True)
    for review in asyncio.run(review_all(config, pending, run.target(), run.context(), Path(run.meta["checkout"]),
                                         with_code=run.meta["send_code"], model=args.model)):
        # files first: an answer that was paid for must not be lost to a bookkeeping error
        if review.error:
            run.write_failure(f"review.{review.name}", f"{review.error}\n\n{review.raw}\n")
            failures[review.name] = review.error
        else:
            run.write(f"review.{review.name}.json", dump(review.to_json()))
            if review.malformed:
                review.notes.append(f"{review.name} 有 {review.malformed} 條格式不合")
        notes.extend(review.notes)
        if not args.json:
            for note in review.notes:
                warn(note)
        if review.requested:
            run.meta["requests"].append({"kind": "review", "name": review.name, "model": review.model,
                                         "seconds": round(review.seconds), "error": review.error, **review.usage})
    run.save_meta()
    done = run.reviews()
    resume = f"roundtable review --resume {run.meta['id']}" if len(done) < len(run.meta["reviewers"]) else None
    data = dict(run=run.path, meta=run.meta, plan=plan, reviews=done, failures=failures, warnings=notes,
                resume=resume, score=None, report=None, dry_run=False)
    if done:
        items, dropped = judging.claims(done)
        score = judging.score(items, dropped, list(done), has_baseline=False)
        report = run.path / "review.md"
        report.write_text(to_markdown(run.meta, score, items, dropped), encoding="utf-8")
        data.update(score=score, report=report, items=[asdict(i) for i in items], dropped=[asdict(i) for i in dropped])
    if args.json:
        emit(data)
    else:
        display.review_result(data)
    return 0 if done else 1


def cmd_judge(args: argparse.Namespace) -> int:
    run = Run.load(main_checkout(args.repo), args.run)
    if (run.path / "report.md").exists():
        msg = f"{run.meta['id']} 已經裁判過：{run.path / 'report.md'}"
        raise RoundtableError(msg)
    baseline, reviews = run.baseline(), run.reviews()
    if not reviews:
        msg = "還沒有任何評審的意見可以裁判"
        raise RoundtableError(msg)
    config = load_user_config()
    settings = config.get("judge", {})
    provider_name = settings.get("provider", "agy")
    provider = load_provider(provider_name)
    model = args.model or settings.get("model", provider.default_model)

    target, checkout, with_code = run.target(), Path(run.meta["checkout"]), run.meta["send_code"]
    items, dropped = judging.collect(baseline, reviews)
    notes = [f"{name} 沒有完成評審，沒有列入" for name in run.meta["reviewers"] if name not in reviews]
    if leaks := judging.named_authors(items, target.all_text):
        notes.append(f"這些意見的文字提到了作者名稱，匿名不完整：{'、'.join(leaks)}")
    if not with_code:
        notes.append("send_code 不是 true，裁判只看得到標的，看不到程式碼")
    elif code_changed(run):
        notes.append("程式碼在評審之後改過，裁判看到的和評審看到的不同")
    if model in {review["model"] for review in reviews.values()}:
        notes.append(f"裁判和評審是同一個模型（{model}），等於自己審自己")
    if not args.json:
        for note in notes:
            warn(note)

    if items:
        items = judging.anonymize(items)
        if not args.json:
            print(f"裁判中：{model}，{len(items)} 條匿名意見 …", flush=True)
        started = perf_counter()
        reply = judging.judge(checkout, target, items, provider, model,
                              float(settings.get("timeout_minutes", DEFAULT_TIMEOUT_MINUTES)), with_code=with_code)
        run.meta["requests"].append({"kind": "judge", "name": provider_name, "model": model,
                                     "seconds": round(perf_counter() - started), "error": reply.error, **reply.usage})
        if not args.json:
            for note in reply.notes:
                warn(note)
        notes += reply.notes
        if reply.error:
            raw = run.write_failure("judge", f"{reply.error}\n\n{reply.raw}\n")
            run.save_meta()
            msg = f"{reply.error}（原始輸出在 {raw}）；可以重跑同一個指令"
            raise RoundtableError(msg)
    elif not args.json:
        print("沒有需要裁判的意見")

    run.meta["judge"] = {"provider": provider_name, "model": model, "notes": notes}
    run.meta["score"] = judging.score(items, dropped, list(reviews), has_baseline=baseline is not None)
    text = to_markdown(run.meta, run.meta["score"], items, dropped)
    result = dict(items=[asdict(i) for i in items], dropped=[asdict(i) for i in dropped])
    run.write("judge.json", dump(result))
    run.save_meta()
    report = run.write("report.md", text)
    data = dict(**result, run=run.path, meta=run.meta, score=run.meta["score"], report=report,
                warnings=notes, judged=True, resume=None, failures={})
    if args.json:
        emit(data)
    else:
        display.review_result(data)
    return 0


def cmd_new(args: argparse.Namespace) -> int:
    path = tasks.create(args.repo, args.name)
    task = tasks.Task(path.parent)
    telemetry.observe(args, "new", task)
    if args.json:
        emit(dict(task=task.id, path=path, title=task.title))
    else:
        print(f"任務卡：{path}")
    return 0


def task_lock(args: argparse.Namespace):
    home = main_checkout(args.repo) / tasks.HOME
    if not home.is_dir():
        raise RoundtableError(f"{home} 裡找不到任務 {args.task}")
    return telemetry.locked(home)


def cmd_handoff(args: argparse.Namespace) -> int:
    with task_lock(args):
        return handoff_locked(args)


def handoff_locked(args):
    result = tasks.hand_off(args.repo, args.task, args.base)
    if not result.missing:
        telemetry.observe(args, "handoff", result.task)
    if args.json:
        emit(dict(task=result.task.id, round=result.n, path=result.task.path / "handoff.md", missing=result.missing,
                  warnings=result.warnings, prompt=None if result.missing else result.prompt))
        return 2 if result.missing else 0
    for warning in result.warnings:
        warn(warning)
    if result.missing:
        print(f"第 {result.n} 輪交接還缺：")
        for item in result.missing:
            print(f"  - {item}")
        print(f"填好 {result.task.path / 'handoff.md'} 之後，再執行一次同樣的指令")
        return 2
    print(f"第 {result.n} 輪可以交給 B 了。把這段貼給審查的代理：\n\n{result.prompt}")
    return 0


def cmd_seal(args: argparse.Namespace) -> int:
    with task_lock(args):
        result = tasks.seal_result(args.repo, args.task, allow_changes=args.allow_changes)
        telemetry.observe(args, "seal")
    snapshot = result["snapshot"]
    review = snapshot["review"]
    rows = list(tasks.table_rows(review))
    pending = [r.id for r in rows if r.verdict == "無法確認"]
    failed = [r.id for r in rows if r.verdict == "沒做到"]
    findings = tasks.read_findings(review)
    users = set()
    if telemetry.classified(snapshot) and tasks.matches_table(review, snapshot["rows"]):
        users = {f"A{i}" for i, kind in enumerate(snapshot["kinds"], 1) if kind == "user"}
    result.update(pending=pending, failed=failed, findings=findings,
                  user_only=bool(pending) and not findings and not failed and set(pending) <= users)
    if args.json:
        emit(result)
    else:
        display.sealed(result)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="roundtable",
                                     description="任務卡、交接與審查報告；也能把文件或 git diff 自動送去紅隊評審")
    sub = parser.add_subparsers(required=True)

    def command(name: str, handler, text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(handler=handler)
        p.add_argument("--json", action="store_true", help="將完整結果以單一 JSON 寫到 stdout")
        p.add_argument("--repo", type=Path, default=Path())
        return p

    p = command("new", cmd_new, "開一張新的任務卡：ai/T001_名稱/task.md")
    p.add_argument("name", metavar="NAME", help=f"任務名稱；資料夾只取前 {tasks.NAME_LENGTH} 個字")
    p = command("handoff", cmd_handoff, "實作者交接給審查者，返工後也用這個；在放程式碼的資料夾裡執行")
    p.add_argument("task", metavar="TASK", help="任務編號，例如 T001，或任務資料夾的路徑")
    p.add_argument("--base", metavar="REF", help="改動從哪裡分出來；第一次交接一定要給")
    telemetry_cli.identity(p)
    p = command("seal", cmd_seal, "審查者交件：檢查報告有沒有填完，之後報告就不能再改")
    p.add_argument("task", metavar="TASK", help="任務編號或任務資料夾的路徑")
    p.add_argument("--allow-changes", action="store_true", help="專案檔案在審查期間變過也照樣交件；下一輪交接會註明")
    telemetry_cli.identity(p)
    telemetry_cli.register(command)
    p = command("review", cmd_review, "評審一個標的，建立一個 run（會用掉 agy 額度，或呼叫設定的 API）")
    p.add_argument("--files", action="store_true", help="列出附給 API 評審的檔案")
    p.add_argument("--target", metavar="FILE", help="要評審的檔案；和 --diff 一起用時是任務卡，用來驗收那些改動")
    p.add_argument("--diff", metavar="REF", help="評審從 REF 分出來之後的所有改動，包含還沒 commit 的")
    p.add_argument("--resume", metavar="RUN", help="只重問這個 run 裡失敗的評審")
    p.add_argument("--baseline", type=Path, metavar="JSON", help="自己先找到的問題，judge 才能算出評審多抓到幾條")
    p.add_argument("--context", nargs="+", action="extend", default=[], metavar="FILE",
                   help="附給 API 評審的程式檔，路徑相對於 repo 根目錄；agy 會自己讀，不需要")
    p.add_argument("--model", help=f"agy 評審的模型，預設看設定檔；agy 預設 {PROVIDERS['agy'].default_model}")
    p.add_argument("--dry-run", action="store_true", help="只列出會送出的內容，不呼叫模型")
    p = command("judge", cmd_judge, "匿名裁判一個 run 的所有意見並計分（會用掉裁判的額度）")
    p.add_argument("run", metavar="RUN", help="run 的名稱或路徑")
    p.add_argument("--model", help=f"裁判的模型，預設看設定檔；agy 預設 {PROVIDERS['agy'].default_model}")
    return parser


def use_utf8() -> None:
    """Piped output on a zh-TW Windows is cp950, but agents read the output as UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def main() -> None:
    use_utf8()
    args = build_parser().parse_args()
    try:
        code = args.handler(args)
    except (RoundtableError, OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        print(f"錯誤：{e}", file=sys.stderr)
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    main()
