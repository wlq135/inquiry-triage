"""命令行入口。所有操作都可脚本化，方便复现和演示。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import approval, drafts, eval as eval_mod, queue, seed
from .db import DB_PATH, get_conn, init_db
from .ingest import import_dir, import_message
from .providers import build_provider
from .triage import triage_message
from .triage_v2 import triage_message_v2

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "data" / "samples"


def cmd_init(args) -> None:
    init_db()
    print(f"数据库就绪: {DB_PATH}")


def cmd_seed(args) -> None:
    seed.main()


def cmd_import(args) -> None:
    init_db()
    conn = get_conn()
    target = Path(args.dir) if args.dir else SAMPLES
    files = sorted(target.glob("*.eml"))
    if not files:
        print(f"没有 .eml 文件: {target}")
        return

    created = duplicated = 0
    for path in files:
        _, is_new = import_message(conn, path)
        created += int(is_new)
        duplicated += int(not is_new)
    print(f"导入 {len(files)} 封：新增 {created}，命中去重 {duplicated}")


async def _drain(conn, provider, once: bool, limit: int | None, prompt: str = "v1") -> None:
    processed = 0
    while True:
        if limit is not None and processed >= limit:
            break
        task = queue.claim_task(conn)
        if task is None:
            if once:
                break
            await asyncio.sleep(1.0)
            continue

        msg = conn.execute("SELECT * FROM messages WHERE id = ?", (task.message_id,)).fetchone()
        try:
            if prompt == "v2":
                outcome = await triage_message_v2(
                    conn,
                    task.message_id,
                    provider,
                    content_key=msg["content_hash"],
                    mail_from=msg["mail_from"],
                    subject=msg["subject"],
                    body=msg["body"],
                    received_at=msg["received_at"],
                )
            else:
                outcome = await triage_message(
                    conn,
                    task.message_id,
                    provider,
                    content_key=msg["content_hash"],
                    mail_from=msg["mail_from"],
                    subject=msg["subject"],
                    body=msg["body"],
                )
            draft_id = drafts.create_draft(conn, outcome.ticket_id)
            queue.complete(conn, task.id)
            processed += 1
            flag = "转人工" if outcome.needs_human else "自动"
            print(
                f"[{task.message_id}] {outcome.type:<11} {outcome.priority} "
                f"conf={outcome.confidence:.2f} {outcome.decision_path:<11} "
                f"{outcome.latency_ms}ms {flag} draft={draft_id or '-'}"
            )
        except Exception as exc:  # noqa: BLE001
            state = queue.fail(conn, task, str(exc))
            print(f"[{task.message_id}] 失败 -> {state}: {exc}")

    print(f"本轮处理 {processed} 封")


def cmd_run(args) -> None:
    init_db()
    conn = get_conn()
    provider = build_provider(args.provider)
    asyncio.run(_drain(conn, provider, args.once, args.limit, args.prompt))


def cmd_eval(args) -> None:
    init_db()
    conn = get_conn()
    provider = build_provider(args.provider)
    labels = eval_mod.load_labels()
    prompt = getattr(args, "prompt", "v1")
    compare = prompt == "both"
    versions = ["v1", "v2"] if compare else [prompt]

    results = [eval_mod.run_rules(labels).result()]
    section_md = [eval_mod.to_markdown(results)]
    for ver in versions:
        preds = asyncio.run(eval_mod.collect_predictions(labels, provider, prompt=ver))
        label = f"C 完整流水线 {ver}"
        results.append(eval_mod.metrics_from(preds, gate=True, label=label).result())
        if not compare:
            results.append(eval_mod.metrics_from(preds, gate=False).result())

    md = eval_mod.to_markdown(results)
    out = [md]
    if compare:
        v1_res = next(r for r in results if r["label"].endswith(" v1"))
        v2_res = next(r for r in results if r["label"].endswith(" v2"))
        out.append("\n## v1 与 v2 对比\n")
        out.append(eval_mod.delta_section(v1_res, v2_res))

    body = "\n".join(out)
    print(body)
    print()
    print(json.dumps(results, ensure_ascii=False, indent=2))
    eval_mod.save_run(conn, results, provider.name)
    (ROOT / "data" / "eval_report.md").write_text(
        body + "\n" + eval_mod.failure_section(results) + "\n" + eval_mod.miss_section(results) + "\n",
        encoding="utf-8",
    )
    print(f"\n报告已写入 data/eval_report.md")


def cmd_list(args) -> None:
    init_db()
    conn = get_conn()
    rows = conn.execute(
        """SELECT t.id, t.type, t.priority, t.needs_human, t.decision_path, t.confidence,
                  d.id AS draft_id, d.status, m.subject
             FROM tickets t
             JOIN messages m ON m.id = t.message_id
             LEFT JOIN drafts d ON d.ticket_id = t.id
            ORDER BY t.id"""
    ).fetchall()
    if not rows:
        print("还没有工单，先执行 import 和 run")
        return
    print(f"{'id':>3} {'type':<11} {'pri':<4} {'human':<6} {'path':<11} {'conf':<5} {'draft':<6} {'status':<9} subject")
    for r in rows:
        print(
            f"{r['id']:>3} {r['type']:<11} {r['priority']:<4} "
            f"{'是' if r['needs_human'] else '否':<6} {r['decision_path']:<11} "
            f"{r['confidence']:<5.2f} {str(r['draft_id'] or '-'):<6} {str(r['status'] or '-'):<9} {r['subject'][:40]}"
        )


def cmd_approve(args) -> None:
    init_db()
    conn = get_conn()
    approval.approve(conn, args.draft_id, args.actor, args.reason)
    outbox_id = approval.enqueue(conn, args.draft_id)
    print(f"草稿 {args.draft_id} 已批准并进入外发队列 outbox={outbox_id}")


def cmd_reject(args) -> None:
    init_db()
    conn = get_conn()
    approval.reject(conn, args.draft_id, args.actor, args.reason)
    print(f"草稿 {args.draft_id} 已驳回")


def cmd_send(args) -> None:
    init_db()
    conn = get_conn()

    def sender(draft_id: int) -> None:
        if args.fail_first and draft_id == args.fail_first:
            raise RuntimeError("smtp 550 mailbox unavailable（模拟失败）")

    stats = approval.send_pending(conn, sender)
    print(f"外发结果: {stats}")


def cmd_stats(args) -> None:
    init_db()
    conn = get_conn()
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    pending_drafts = q("SELECT COUNT(*) FROM drafts WHERE status = 'pending'")
    sent = q("SELECT COUNT(*) FROM outbox WHERE state = 'sent'")
    print(f"messages   {q('SELECT COUNT(*) FROM messages')}")
    print(f"tickets    {q('SELECT COUNT(*) FROM tickets')}")
    print(f"drafts     {q('SELECT COUNT(*) FROM drafts')}")
    print(f"待审草稿   {pending_drafts}")
    print(f"外发已发   {sent}")
    print(f"审计条数   {q('SELECT COUNT(*) FROM audit_log')}")
    print(f"待处理任务 {queue.pending_count(conn)}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="triage", description="询价工单自动分诊")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("init", help="初始化数据库")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("seed", help="生成 60 封标注样本")
    sp.set_defaults(func=cmd_seed)

    sp = sub.add_parser("import", help="导入 .eml")
    sp.add_argument("--dir", help="样本目录，默认 data/samples")
    sp.set_defaults(func=cmd_import)

    sp = sub.add_parser("run", help="跑 worker")
    sp.add_argument("--once", action="store_true", help="处理完当前队列即退出")
    sp.add_argument("--limit", type=int, help="最多处理多少封")
    sp.add_argument("--provider", choices=["replay", "ollama", "openai", "record", "fake"])
    sp.add_argument("--prompt", choices=["v1", "v2"], default="v1", help="分诊使用的 prompt 版本")
    sp.set_defaults(func=cmd_run)

    sp = sub.add_parser("eval", help="跑离线评测")
    sp.add_argument("--provider", choices=["replay", "ollama", "openai", "record", "fake"])
    sp.add_argument("--prompt", choices=["v1", "v2", "both"], default="v1", help="both 同时跑 v1 与 v2 并出对比表")
    sp.set_defaults(func=cmd_eval)

    sp = sub.add_parser("list", help="列出工单")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("approve", help="批准草稿并进入外发队列")
    sp.add_argument("draft_id", type=int)
    sp.add_argument("--actor", default="sales.lead")
    sp.add_argument("--reason", default=None)
    sp.set_defaults(func=cmd_approve)

    sp = sub.add_parser("reject", help="驳回草稿")
    sp.add_argument("draft_id", type=int)
    sp.add_argument("--actor", default="sales.lead")
    sp.add_argument("--reason", required=True)
    sp.set_defaults(func=cmd_reject)

    sp = sub.add_parser("send", help="发送已入队草稿")
    sp.add_argument("--fail-first", type=int, default=None, help="让指定 draft_id 发送失败，用于验证重试")
    sp.set_defaults(func=cmd_send)

    sp = sub.add_parser("stats", help="汇总统计")
    sp.set_defaults(func=cmd_stats)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except Exception as exc:  # noqa: BLE001
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
