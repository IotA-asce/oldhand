"""Oldhand: CLI subcommand registration and dispatch for `oldhand conv`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from .adapters import SUPPORTED_HOSTS, cross_host_recall, ingest_host_file
from .continuation import acknowledge_continuation, inspect_receipts, prepare_continuation
from .conv_search import search_events
from .selector import FROZEN_SELECTOR_CONFIG, select_context
from .conversations import (
    CONV_SCHEMA_VERSION,
    ConversationError,
    authorize_destination,
    create_checkpoint,
    create_conversation,
    export_scope,
    forget_conversation,
    get_active_state,
    get_event,
    get_or_register_scope,
    purge_scope,
    rebuild_index,
    revoke_destination,
    set_consent,
    start_physical_session,
)


def _emit(payload: dict[str, Any], json_output: bool) -> None:
    if json_output:
        print(json.dumps({"schema_version": CONV_SCHEMA_VERSION, **payload}, indent=2, ensure_ascii=False))
    else:
        for k, v in payload.items():
            print(f"{k}: {v}")


def _emit_error(err: ConversationError, json_output: bool) -> int:
    if json_output:
        print(json.dumps({"schema_version": CONV_SCHEMA_VERSION, "error": err.error_code, "message": str(err)}))
    else:
        print(f"error ({err.error_code}): {err}", file=sys.stderr)
    return 1


def register_conv_parser(subparsers: argparse._SubParsersAction) -> None:
    p_conv = subparsers.add_parser("conv", help="Private opt-in conversation archive and recall.")
    conv_sub = p_conv.add_subparsers(dest="conv_command", metavar="CONV_COMMAND")

    p_st = conv_sub.add_parser("status", help="Show conversation capture consent and scope status.")
    p_st.add_argument("--store-dir")
    p_st.add_argument("--json", dest="json_output", action="store_true")

    p_co = conv_sub.add_parser("consent", help="Enable or pause private conversation capture.")
    p_co.add_argument("--enable", action="store_true")
    p_co.add_argument("--disable", action="store_true")
    p_co.add_argument("--allow-dest", action="append", default=[])
    p_co.add_argument("--revoke-dest", action="append", default=[])
    p_co.add_argument("--retention-days", type=int)
    p_co.add_argument("--store-dir")
    p_co.add_argument("--json", dest="json_output", action="store_true")

    p_sh = conv_sub.add_parser("show", help="Fetch exact retained event by ID.")
    p_sh.add_argument("event_id")
    p_sh.add_argument("--store-dir")
    p_sh.add_argument("--json", dest="json_output", action="store_true")

    p_rb = conv_sub.add_parser("rebuild-index", help="Rebuild disposable conversation FTS5 index.")
    p_rb.add_argument("--store-dir")
    p_rb.add_argument("--json", dest="json_output", action="store_true")

    p_in = conv_sub.add_parser("ingest", help="Normalize and ingest a host transcript file.")
    p_in.add_argument("--host", required=True, choices=SUPPORTED_HOSTS)
    p_in.add_argument("--file", required=True)
    p_in.add_argument("--conv-id")
    p_in.add_argument("--native-session-id", default="")
    p_in.add_argument("--title", default="")
    p_in.add_argument("--store-dir")
    p_in.add_argument("--json", dest="json_output", action="store_true")

    p_se = conv_sub.add_parser("search", help="Search retained conversation events.")
    p_se.add_argument("query")
    p_se.add_argument("--speaker", choices=("user", "assistant", "tool"))
    p_se.add_argument("--after")
    p_se.add_argument("--before")
    p_se.add_argument("--tz-offset")
    p_se.add_argument("--relative-day", choices=("today", "yesterday"))
    p_se.add_argument("--ordinal", type=int)
    p_se.add_argument("--limit", type=int, default=5)
    p_se.add_argument("--conv-id")
    p_se.add_argument("--dest-host")
    p_se.add_argument("--store-dir")
    p_se.add_argument("--json", dest="json_output", action="store_true")

    p_ac = conv_sub.add_parser("state", help="Show active decisions, prohibitions, and pending work.")
    p_ac.add_argument("--conv-id")
    p_ac.add_argument("--store-dir")
    p_ac.add_argument("--json", dest="json_output", action="store_true")

    p_cp = conv_sub.add_parser("checkpoint", help="Create an integrity-verified continuation checkpoint.")
    p_cp.add_argument("conv_id")
    p_cp.add_argument("--progress", default="")
    p_cp.add_argument("--store-dir")
    p_cp.add_argument("--json", dest="json_output", action="store_true")

    p_fg = conv_sub.add_parser("forget", help="Erase a conversation and write anti-resurrection tombstones.")
    p_fg.add_argument("conv_id")
    p_fg.add_argument("--store-dir")
    p_fg.add_argument("--json", dest="json_output", action="store_true")

    p_pg = conv_sub.add_parser("purge", help="Purge all conversation data for the current scope.")
    p_pg.add_argument("--store-dir")
    p_pg.add_argument("--json", dest="json_output", action="store_true")

    p_ex = conv_sub.add_parser("export", help="Export scope conversations with SHA-256 manifest.")
    p_ex.add_argument("out_path")
    p_ex.add_argument("--store-dir")
    p_ex.add_argument("--json", dest="json_output", action="store_true")

    p_sl = conv_sub.add_parser("select", help="Run shadow or active bounded context selection.")
    p_sl.add_argument("conv_id")
    p_sl.add_argument("--query", default="")
    p_sl.add_argument("--budget", type=int, default=FROZEN_SELECTOR_CONFIG["budget_tokens"])
    p_sl.add_argument("--mode", default="shadow", choices=("shadow", "continue"))
    p_sl.add_argument("--store-dir")
    p_sl.add_argument("--json", dest="json_output", action="store_true")

    p_ct = conv_sub.add_parser("continue", help="Prepare a verified Path C continuation brief.")
    p_ct.add_argument("conv_id")
    p_ct.add_argument("--dest-host", required=True, choices=SUPPORTED_HOSTS)
    p_ct.add_argument("--query", default="")
    p_ct.add_argument("--progress", default="")
    p_ct.add_argument("--budget", type=int, default=FROZEN_SELECTOR_CONFIG["budget_tokens"])
    p_ct.add_argument("--store-dir")
    p_ct.add_argument("--json", dest="json_output", action="store_true")

    p_ak = conv_sub.add_parser("ack", help="Acknowledge a continuation checkpoint on destination host.")
    p_ak.add_argument("checkpoint_id")
    p_ak.add_argument("--dest-host", required=True, choices=SUPPORTED_HOSTS)
    p_ak.add_argument("--dest-session-id", required=True)
    p_ak.add_argument("--expected-revision", type=int, required=True)
    p_ak.add_argument("--store-dir")
    p_ak.add_argument("--json", dest="json_output", action="store_true")

    p_is = conv_sub.add_parser("inspect", help="Inspect context selection and continuation receipts.")
    p_is.add_argument("--conv-id")
    p_is.add_argument("--limit", type=int, default=10)
    p_is.add_argument("--store-dir")
    p_is.add_argument("--json", dest="json_output", action="store_true")


def dispatch_conv(args: argparse.Namespace, root: Path) -> int:
    json_out = bool(getattr(args, "json_output", False))
    store_dir = getattr(args, "store_dir", None)
    try:
        cmd = getattr(args, "conv_command", None)
        if not cmd or cmd == "status":
            scope = get_or_register_scope(root, store_dir=store_dir)
            _emit({"scope": scope}, json_out)
            return 0
        if cmd == "consent":
            scope = get_or_register_scope(root, store_dir=store_dir)
            if args.enable or args.disable or args.retention_days is not None:
                scope = set_consent(
                    root,
                    enabled=True if args.enable else (False if args.disable else scope["capture_enabled"]),
                    retention_days=args.retention_days,
                    store_dir=store_dir,
                )
            for host in args.allow_dest:
                scope = authorize_destination(scope["scope_id"], host, store_dir=store_dir)
            for host in args.revoke_dest:
                scope = revoke_destination(scope["scope_id"], host, store_dir=store_dir)
            _emit({"scope": scope}, json_out)
            return 0
        scope = get_or_register_scope(root, store_dir=store_dir)
        if cmd == "show":
            ev = get_event(scope["scope_id"], args.event_id, store_dir=store_dir)
            _emit({"event": ev}, json_out)
            return 0
        if cmd == "rebuild-index":
            res = rebuild_index(store_dir=store_dir)
            _emit(res, json_out)
            return 0
        if cmd == "ingest":
            conv_id = args.conv_id
            if not conv_id:
                conv = create_conversation(scope["scope_id"], title=args.title, store_dir=store_dir)
                conv_id = conv["conv_id"]
            sess = start_physical_session(
                conv_id, host=args.host, native_session_id=args.native_session_id, store_dir=store_dir
            )
            res = ingest_host_file(sess["session_id"], host=args.host, file_path=args.file, store_dir=store_dir)
            _emit(res, json_out)
            return 0
        if cmd == "search":
            if args.dest_host:
                res = cross_host_recall(
                    scope["scope_id"], dest_host=args.dest_host, query=args.query, limit=args.limit, store_dir=store_dir
                )
            else:
                res = search_events(
                    scope["scope_id"],
                    args.query,
                    speaker=args.speaker,
                    after=args.after,
                    before=args.before,
                    tz_offset=args.tz_offset,
                    relative_day=args.relative_day,
                    ordinal=args.ordinal,
                    limit=args.limit,
                    conv_id=args.conv_id,
                    store_dir=store_dir,
                )
            _emit(res, json_out)
            return 0
        if cmd == "state":
            res = get_active_state(scope["scope_id"], conv_id=args.conv_id, store_dir=store_dir)
            _emit(res, json_out)
            return 0
        if cmd == "checkpoint":
            res = create_checkpoint(
                args.conv_id, scope["scope_id"], task_progress=args.progress, store_dir=store_dir
            )
            _emit(res, json_out)
            return 0
        if cmd == "forget":
            res = forget_conversation(args.conv_id, scope["scope_id"], store_dir=store_dir)
            _emit(res, json_out)
            return 0
        if cmd == "purge":
            res = purge_scope(scope["scope_id"], store_dir=store_dir)
            _emit(res, json_out)
            return 0
        if cmd == "export":
            res = export_scope(scope["scope_id"], args.out_path, store_dir=store_dir)
            _emit(res, json_out)
            return 0
        if cmd == "select":
            res = select_context(
                args.conv_id, scope["scope_id"], query=args.query,
                budget_tokens=args.budget, mode=args.mode, store_dir=store_dir,
            )
            _emit(res, json_out)
            return 0
        if cmd == "continue":
            res = prepare_continuation(
                args.conv_id, scope["scope_id"], dest_host=args.dest_host,
                query=args.query, repo_root=root, task_progress=args.progress,
                budget_tokens=args.budget, store_dir=store_dir,
            )
            _emit(res, json_out)
            return 0
        if cmd == "ack":
            res = acknowledge_continuation(
                args.checkpoint_id, scope["scope_id"], dest_host=args.dest_host,
                dest_session_id=args.dest_session_id, expected_revision=args.expected_revision,
                store_dir=store_dir,
            )
            _emit(res, json_out)
            return 0
        if cmd == "inspect":
            res = {"receipts": inspect_receipts(scope["scope_id"], conv_id=args.conv_id, limit=args.limit, store_dir=store_dir)}
            _emit(res, json_out)
            return 0
        return 2
    except ConversationError as err:
        return _emit_error(err, json_out)
