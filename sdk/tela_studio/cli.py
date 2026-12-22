"""Thin command-line wrapper around :mod:`tela_studio.client`.

Run as ``tela-studio …`` (console script) or ``python -m tela_studio …``.
Global options (``--base-url``, ``--token``, ``--timeout``, ``--retries``,
``--json``) are accepted before or after the subcommand. Environment
variables: ``TELA_STUDIO_URL`` (or ``TELA_STUDIO_API_URL`` /
``TELA_STUDIO_BASE_URL``) and ``TELA_STUDIO_TOKEN``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from . import __version__
from .client import Client
from .errors import TelaStudioError


def _add_common_options(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    def default(value: Any) -> Any:
        return argparse.SUPPRESS if suppress else value

    parser.add_argument(
        "--base-url",
        dest="base_url",
        default=default(None),
        metavar="URL",
        help=(
            "Studio API base URL including /api/v1 "
            "(default: env TELA_STUDIO_URL or http://127.0.0.1:8000/api/v1)"
        ),
    )
    parser.add_argument(
        "--token",
        dest="token",
        default=default(None),
        metavar="TOKEN",
        help="API token (prefer env TELA_STUDIO_TOKEN so it stays out of shell history)",
    )
    parser.add_argument(
        "--timeout",
        dest="timeout",
        type=float,
        default=default(None),
        metavar="SECONDS",
        help="Per-request timeout in seconds (default: env TELA_STUDIO_TIMEOUT or 10)",
    )
    parser.add_argument(
        "--retries",
        dest="retries",
        type=int,
        default=default(None),
        metavar="N",
        help="Retry attempts for GET/HEAD or Idempotency-Key writes (default: 2)",
    )
    parser.add_argument(
        "--json",
        dest="json",
        action="store_true",
        default=default(False),
        help="Print machine-readable JSON output",
    )


def _leaf(
    parent: argparse._SubParsersAction,
    name: str,
    help_text: str,
    **kwargs: Any,
) -> argparse.ArgumentParser:
    parser = parent.add_parser(name, help=help_text, description=help_text, **kwargs)
    _add_common_options(parser, suppress=True)
    return parser


def _group(
    parent: argparse._SubParsersAction,
    name: str,
    help_text: str,
) -> tuple[argparse.ArgumentParser, argparse._SubParsersAction]:
    parser = parent.add_parser(name, help=help_text, description=help_text)
    _add_common_options(parser, suppress=True)
    children = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    return parser, children


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tela-studio",
        description="Command-line client for the Tela Studio REST API.",
        epilog=(
            "Environment: TELA_STUDIO_URL (base URL incl. /api/v1), "
            "TELA_STUDIO_TOKEN (bearer token), TELA_STUDIO_TIMEOUT, "
            "TELA_STUDIO_RETRIES."
        ),
    )
    _add_common_options(parser)
    parser.add_argument(
        "--version",
        action="version",
        version=f"tela-studio {__version__}",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    _leaf(sub, "status", "Show API health and host information")

    # -- series -------------------------------------------------------------
    _, series_sub = _group(sub, "series", "List, show or create series")
    _leaf(series_sub, "list", "List series")
    p = _leaf(series_sub, "show", "Show one series")
    p.add_argument("series_id")
    p = _leaf(series_sub, "create", "Create a series")
    p.add_argument("name")
    p.add_argument("--id", dest="series_id")
    p.add_argument("--width", type=int)
    p.add_argument("--height", type=int)
    p.add_argument("--aspect", choices=("16:9", "9:16"))
    p.add_argument("--frame-count", type=int)
    p.add_argument("--fps", type=float)
    p.add_argument("--audio-policy", choices=("native", "native_music_off", "external_dub"))
    p.add_argument("--segment-count", type=int)
    p.add_argument("--character", action="append", default=None, metavar="NAME")
    p.add_argument("--style-lora")
    p.add_argument("--sampling-preset")
    p.add_argument("--idempotency-key")

    # -- episodes -----------------------------------------------------------
    _, episodes_sub = _group(sub, "episodes", "List, show or create episodes")
    p = _leaf(episodes_sub, "list", "List episodes of a series")
    p.add_argument("series_id")
    p = _leaf(episodes_sub, "show", "Show one episode")
    p.add_argument("episode_id")
    p = _leaf(episodes_sub, "create", "Create an episode in a series")
    p.add_argument("series_id")
    p.add_argument("--id", dest="episode_id")
    p.add_argument("--number", type=int)
    p.add_argument("--title")
    p.add_argument("--target", action="append", default=None, metavar="SENTENCE")
    p.add_argument("--segment-count", type=int)
    p.add_argument("--priority", type=int)
    p.add_argument("--idempotency-key")

    # -- render -------------------------------------------------------------
    _, render_sub = _group(sub, "render", "Submit, poll, cancel or show renders/jobs")
    p = _leaf(render_sub, "submit", "Submit a free render (POST /renders)")
    p.add_argument("prompt", nargs="?", help="Render prompt (or use --prompt)")
    p.add_argument("--prompt", dest="prompt_option")
    p.add_argument("--type", dest="render_type", choices=("video", "first_frame"), default="video")
    p.add_argument("--engine")
    p.add_argument("--frames", type=int)
    p.add_argument("--fps", type=float)
    p.add_argument("--seed", type=int)
    p.add_argument("--checkpoint")
    p.add_argument("--preset")
    p.add_argument("--priority", type=int)
    p.add_argument("--idempotency-key")
    p.add_argument("--wait", action="store_true", help="Poll the job until it finishes")
    p.add_argument("--wait-timeout", type=float, default=300.0, metavar="SECONDS")
    p.add_argument("--poll-interval", type=float, default=1.0, metavar="SECONDS")
    p = _leaf(render_sub, "wait", "Wait for a job to reach a terminal status")
    p.add_argument("job_id")
    p.add_argument(
        "--wait-timeout",
        dest="wait_timeout",
        type=float,
        default=300.0,
        metavar="SECONDS",
    )
    p.add_argument("--poll-interval", type=float, default=1.0, metavar="SECONDS")
    p = _leaf(render_sub, "cancel", "Cancel a queued/running job")
    p.add_argument("job_id")
    p.add_argument("--expected-version", type=int)
    p = _leaf(render_sub, "show", "Show one render record")
    p.add_argument("render_id")

    # -- qa -----------------------------------------------------------------
    _, qa_sub = _group(sub, "qa", "Review queue and episode audit report")
    p = _leaf(qa_sub, "report", "Show the episode audit/QA report")
    p.add_argument("episode_id")
    p = _leaf(qa_sub, "queue", "List the review queue")
    p.add_argument("--subject-type", choices=("prompt", "render", "cut"))
    p.add_argument("--gate")
    p.add_argument("--status")

    # -- deliver / resolve-export ------------------------------------------
    p = _leaf(sub, "deliver", "Deliver an episode (gates, templates, artifacts)")
    p.add_argument("episode_id")
    p.add_argument("--cut-id")
    p.add_argument("--mode", choices=("auto", "strict"))
    p.add_argument("--template")
    p.add_argument("--fps", type=float)
    p.add_argument("--fit", choices=("auto", "pad", "crop", "stretch"))
    p.add_argument("--no-burn-in", action="store_true")
    p.add_argument("--no-stems", action="store_true")
    p.add_argument("--force-reassemble", action="store_true")
    p.add_argument("--note")
    p.add_argument("--idempotency-key")
    p = _leaf(sub, "resolve-export", "Export the episode cut for DaVinci Resolve")
    p.add_argument("episode_id")
    p.add_argument("--format", dest="export_format", choices=("fcpxml", "edl"), default="fcpxml")
    p.add_argument("--force", action="store_true")
    p.add_argument("--cut-id")
    p.add_argument("--out", metavar="PATH", help="Write the FCPXML/EDL content to a file")

    # -- gpu / ops / webhooks ----------------------------------------------
    _leaf(sub, "gpu", "Show read-only live GPU metrics")
    p = _leaf(sub, "gpu-leases", "List GPU leases")
    p.add_argument("--state")
    p.add_argument("--job-type")
    p.add_argument("--active", action="store_true")
    p.add_argument("--limit", type=int)

    _, ops_sub = _group(sub, "ops", "Operations run receipts")
    p = _leaf(ops_sub, "runs", "List recent ops runs (c-scan/backup)")
    p.add_argument("--kind", choices=("c_scan", "backup"))
    p.add_argument("--limit", type=int)
    p = _leaf(ops_sub, "show", "Show one ops run")
    p.add_argument("run_id")

    _, webhooks_sub = _group(sub, "webhooks", "Delivery webhook outbox")
    p = _leaf(webhooks_sub, "list", "List failed/blocked webhook outbox entries")
    p.add_argument("--status")
    p.add_argument("--episode-id")
    p.add_argument("--limit", type=int)
    p = _leaf(webhooks_sub, "resend", "Resend an outbox webhook")
    p.add_argument("outbox_id")

    # -- assets -------------------------------------------------------------
    _, assets_sub = _group(sub, "assets", "Paginated aggregate asset listing")
    p = _leaf(assets_sub, "list", "List assets (one page, or all with --all)")
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--kind")
    p.add_argument("--episode-id")
    p.add_argument("--license-status")
    p.add_argument("--status")
    p.add_argument("--source")
    p.add_argument("--all", dest="all_pages", action="store_true", help="Iterate every page")
    return parser


def _emit(out: TextIO, data: Any, *, json_mode: bool) -> None:
    if json_mode:
        print(json.dumps(data, ensure_ascii=False, indent=2), file=out)


def _emit_error(exc: TelaStudioError, *, json_mode: bool, err: TextIO) -> None:
    if json_mode:
        print(json.dumps({"error": exc.to_dict()}, ensure_ascii=False, indent=2), file=err)
        return
    parts = [f"error [{exc.code}] {exc.message}"]
    if exc.status_code is not None:
        parts.append(f"HTTP {exc.status_code}")
    if exc.request_id:
        parts.append(f"request_id={exc.request_id}")
    print(" ".join(parts), file=err)
    if exc.details:
        print(
            "details: " + json.dumps(exc.details, ensure_ascii=False, sort_keys=True),
            file=err,
        )


def _build_client(args: argparse.Namespace) -> Client:
    overrides: dict[str, Any] = {}
    for name in ("base_url", "token", "timeout", "retries"):
        value = getattr(args, name, None)
        if value is not None:
            overrides[name] = value
    return Client.from_env(**overrides)


def _fields(args: argparse.Namespace, names: Sequence[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in names:
        value = getattr(args, name, None)
        if value is not None:
            out[name] = value
    return out


def _print_simple_list(items: Sequence[Any], out: TextIO, columns: Sequence[str]) -> None:
    if not items:
        print("(none)", file=out)
        return
    for item in items:
        if isinstance(item, dict):
            values = []
            for column in columns:
                value = item.get(column)
                values.append("-" if value is None or value == "" else str(value))
            print("\t".join(values), file=out)
        else:
            print(str(item), file=out)


def _cmd_status(args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool) -> Any:
    data = client.status()
    if json_mode:
        _emit(out, data, json_mode=True)
    else:
        health = data.get("health") or {}
        host = data.get("host") or {}
        print(f"health: {health.get('status', 'unknown')}", file=out)
        print(
            "host: {system} {machine} (python {python})".format(
                system=host.get("system", "?"),
                machine=host.get("machine", "?"),
                python=host.get("python", "?"),
            ),
            file=out,
        )
        print(f"base_url: {client.base_url}", file=out)
    return data


def _cmd_series(args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool) -> Any:
    action = getattr(args, "action", None)
    if action == "list":
        data = client.list_series()
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            _print_simple_list(data, out, ("id", "name", "width", "height", "aspect", "version"))
        return data
    if action == "show":
        data = client.get_series(args.series_id)
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            print(json.dumps(data, ensure_ascii=False, indent=2), file=out)
        return data
    if action == "create":
        fields = _fields(
            args,
            (
                "width",
                "height",
                "aspect",
                "frame_count",
                "fps",
                "audio_policy",
                "segment_count",
                "style_lora",
                "sampling_preset",
            ),
        )
        if getattr(args, "series_id", None):
            fields["id"] = args.series_id
        if args.character:
            fields["characters"] = list(args.character)
        data = client.create_series(
            args.name,
            idempotency_key=args.idempotency_key,
            **fields,
        )
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            print(f"created series {data.get('id')} ({data.get('name')})", file=out)
        return data
    raise TelaStudioError("invalid_input", f"unknown series action: {action}")


def _cmd_episodes(args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool) -> Any:
    action = getattr(args, "action", None)
    if action == "list":
        data = client.list_episodes(args.series_id)
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            _print_simple_list(
                data, out, ("id", "title", "status", "current_script_version")
            )
        return data
    if action == "show":
        data = client.get_episode(args.episode_id)
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            print(
                f"{data.get('id')}\t{data.get('series_id')}\t{data.get('title')}\t"
                f"{data.get('status')}\tscript v{data.get('current_script_version')}",
                file=out,
            )
            shots = data.get("shots") or []
            for shot in shots:
                print(f"  shot {shot.get('id')} mode={shot.get('mode')} status={shot.get('status')}", file=out)
        return data
    if action == "create":
        fields = _fields(args, ("number", "title", "segment_count", "priority"))
        if getattr(args, "episode_id", None):
            fields["id"] = args.episode_id
        if args.target:
            fields["target_sentences"] = list(args.target)
        data = client.create_episode(
            args.series_id,
            idempotency_key=args.idempotency_key,
            **fields,
        )
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            print(
                f"created episode {data.get('id')} in series {data.get('series_id')}",
                file=out,
            )
        return data
    raise TelaStudioError("invalid_input", f"unknown episodes action: {action}")


def _cmd_render(args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool) -> Any:
    action = getattr(args, "action", None)
    if action == "submit":
        prompt = args.prompt_option if args.prompt_option is not None else args.prompt
        if not prompt:
            raise TelaStudioError(
                "invalid_input",
                "render submit requires a prompt (positional or --prompt)",
                details={"field": "prompt"},
            )
        fields = _fields(
            args,
            ("engine", "frames", "fps", "seed", "checkpoint", "preset", "priority"),
        )
        submitted = client.submit_render(
            prompt,
            type=args.render_type,
            idempotency_key=args.idempotency_key,
            **fields,
        )
        if args.wait:
            job_id = submitted.get("job_id") or submitted.get("id")
            if not job_id:
                raise TelaStudioError(
                    "invalid_input", "render response did not include a job id"
                )
            final = client.wait_for_job(
                str(job_id),
                timeout=args.wait_timeout,
                poll_interval=args.poll_interval,
            )
            data: dict[str, Any] = {"submit": submitted, "job": final}
            if json_mode:
                _emit(out, data, json_mode=True)
            else:
                print(
                    f"job {final.get('id')} status={final.get('status')} "
                    f"render={submitted.get('render_id')}",
                    file=out,
                )
            return data
        if json_mode:
            _emit(out, submitted, json_mode=True)
        else:
            print(
                f"job {submitted.get('job_id')} status={submitted.get('status')} "
                f"render={submitted.get('render_id')}",
                file=out,
            )
        return submitted
    if action == "wait":
        data = client.wait_for_job(
            args.job_id,
            timeout=args.wait_timeout,
            poll_interval=args.poll_interval,
        )
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            print(f"job {data.get('id')} status={data.get('status')}", file=out)
            if data.get("last_error"):
                print(f"last_error: {data.get('last_error')}", file=out)
        return data
    if action == "cancel":
        data = client.cancel_job(
            args.job_id, expected_version=args.expected_version
        )
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            print(
                f"job {data.get('id')} status={data.get('status')} "
                f"cancel_requested={data.get('cancel_requested')}",
                file=out,
            )
        return data
    if action == "show":
        data = client.get_render(args.render_id)
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            print(
                f"{data.get('id')}\tstatus={data.get('status')}\t"
                f"job={data.get('job_id')}\tstale={data.get('stale')}",
                file=out,
            )
        return data
    raise TelaStudioError("invalid_input", f"unknown render action: {action}")


def _cmd_qa(args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool) -> Any:
    action = getattr(args, "action", None)
    if action == "report":
        data = client.get_audit_report(args.episode_id)
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            print(
                f"episode {data.get('episode_id')} status={data.get('episode_status')} "
                f"reviews={data.get('total_reviews')}",
                file=out,
            )
            pending = data.get("pending_review_ids") or []
            if pending:
                print("pending: " + ", ".join(str(item) for item in pending), file=out)
            gates = data.get("gates") or {}
            for gate_name in sorted(gates):
                gate = gates[gate_name] or {}
                print(f"  {gate_name}: total={gate.get('total', 0)}", file=out)
        return data
    if action == "queue":
        data = client.review_queue(
            subject_type=args.subject_type,
            gate=args.gate,
            status=args.status,
        )
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            _print_simple_list(
                data, out, ("id", "subject_type", "subject_id", "gate", "status", "verdict")
            )
        return data
    raise TelaStudioError("invalid_input", f"unknown qa action: {action}")


def _cmd_deliver(args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool) -> Any:
    fields: dict[str, Any] = {}
    for name in ("cut_id", "note", "mode", "template", "fps", "fit"):
        value = getattr(args, name, None)
        if value is not None:
            fields[name] = value
    if args.no_burn_in:
        fields["burn_in"] = False
    if args.no_stems:
        fields["include_stems"] = False
    if args.force_reassemble:
        fields["force_reassemble"] = True
    data = client.deliver(
        args.episode_id,
        idempotency_key=args.idempotency_key,
        **fields,
    )
    if json_mode:
        _emit(out, data, json_mode=True)
    else:
        print(
            f"delivery {data.get('delivery_id')} version={data.get('version')} "
            f"mode={data.get('mode')} degraded={data.get('degraded')}",
            file=out,
        )
        deliverables = data.get("deliverables") or {}
        if deliverables:
            print("deliverables: " + ", ".join(sorted(deliverables)), file=out)
        warnings = data.get("warnings") or []
        print(f"warnings: {len(warnings)}", file=out)
    return data


def _cmd_resolve_export(
    args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool
) -> Any:
    data = client.resolve_export(
        args.episode_id,
        format=args.export_format,
        force=args.force,
        cut_id=args.cut_id,
    )
    content = data.get("content") if isinstance(data, dict) else None
    written_path: Path | None = None
    if args.out:
        if not isinstance(content, str):
            raise TelaStudioError(
                "invalid_input",
                "resolve-export response did not include text content",
            )
        written_path = Path(args.out)
        try:
            if written_path.parent and str(written_path.parent) not in ("", "."):
                written_path.parent.mkdir(parents=True, exist_ok=True)
            written_path.write_text(content, encoding="utf-8")
        except OSError as exc:
            raise TelaStudioError(
                "io_error",
                f"failed to write export to {written_path}: "
                f"{exc.strerror or exc}",
                details={"path": str(written_path)},
            ) from None
    if json_mode:
        _emit(out, data, json_mode=True)
    elif written_path is not None:
        validation = data.get("validation") or {}
        print(
            f"wrote {args.export_format} to {written_path} "
            f"(sha256={data.get('sha256')} validation_passed={validation.get('passed')})",
            file=out,
        )
        if data.get("warning"):
            print(f"warning: {data.get('warning')}", file=out)
    elif isinstance(content, str):
        print(content, end="" if content.endswith("\n") else "\n", file=out)
    else:
        _emit(out, data, json_mode=True)
    return data


def _cmd_gpu(args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool) -> Any:
    data = client.get_gpu()
    if json_mode:
        _emit(out, data, json_mode=True)
    else:
        print(
            f"gpu status={data.get('status')} count={data.get('count')} "
            f"reason={data.get('reason')}",
            file=out,
        )
        for gpu in data.get("gpus") or []:
            print(
                f"  #{gpu.get('index')} {gpu.get('name')} "
                f"util={gpu.get('utilization_percent')}% "
                f"mem={gpu.get('memory_used_mb')}/{gpu.get('memory_total_mb')}MB "
                f"temp={gpu.get('temperature_c')}C",
                file=out,
            )
    return data


def _cmd_gpu_leases(
    args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool
) -> Any:
    data = client.list_gpu_leases(
        state=args.state,
        job_type=args.job_type,
        active=True if args.active else None,
        limit=args.limit,
    )
    if json_mode:
        _emit(out, data, json_mode=True)
    else:
        leases = data.get("leases") or []
        print(
            f"leases={data.get('count')} active={data.get('active_count')}",
            file=out,
        )
        _print_simple_list(leases, out, ("id", "job_type", "state", "mode", "target"))
    return data


def _cmd_ops(args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool) -> Any:
    action = getattr(args, "action", None)
    if action == "runs":
        data = client.list_ops_runs(kind=args.kind, limit=args.limit)
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            runs = data.get("runs") or []
            print(f"runs={data.get('count')}", file=out)
            _print_simple_list(runs, out, ("run_id", "kind", "status", "outcome"))
        return data
    if action == "show":
        data = client.get_ops_run(args.run_id)
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            print(json.dumps(data, ensure_ascii=False, indent=2), file=out)
        return data
    raise TelaStudioError("invalid_input", f"unknown ops action: {action}")


def _cmd_webhooks(
    args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool
) -> Any:
    action = getattr(args, "action", None)
    if action == "list":
        data = client.list_webhook_outbox(
            status=args.status,
            episode_id=args.episode_id,
            limit=args.limit,
        )
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            items = data.get("items") or []
            print(f"outbox={data.get('count')}", file=out)
            _print_simple_list(items, out, ("id", "event", "status", "attempts", "episode_id"))
        return data
    if action == "resend":
        data = client.resend_webhook(args.outbox_id)
        if json_mode:
            _emit(out, data, json_mode=True)
        else:
            webhook = data.get("webhook") or {}
            print(
                f"outbox {data.get('outbox_id')} event={data.get('event')} "
                f"status={webhook.get('status')}",
                file=out,
            )
        return data
    raise TelaStudioError("invalid_input", f"unknown webhooks action: {action}")


def _cmd_assets(args: argparse.Namespace, client: Client, out: TextIO, json_mode: bool) -> Any:
    action = getattr(args, "action", None)
    if action != "list":
        raise TelaStudioError("invalid_input", f"unknown assets action: {action}")
    filters = {
        "kind": args.kind,
        "episode_id": args.episode_id,
        "license_status": args.license_status,
        "status": args.status,
        "source": args.source,
    }
    if args.all_pages:
        items = list(
            client.iter_assets(limit=args.limit, start_offset=args.offset, **filters)
        )
        data: Any = {"items": items, "count": len(items), "all": True}
    else:
        page = client.list_assets(limit=args.limit, offset=args.offset, **filters)
        data = page.to_dict()
    if json_mode:
        _emit(out, data, json_mode=True)
    else:
        items = data.get("items") or []
        if not data.get("all"):
            print(
                f"items={len(items)} total={data.get('total')} offset={data.get('offset')} "
                f"next_offset={data.get('next_offset')}",
                file=out,
            )
        _print_simple_list(items, out, ("id", "kind", "status", "license_status"))
    return data


_HANDLERS = {
    "status": _cmd_status,
    "series": _cmd_series,
    "episodes": _cmd_episodes,
    "render": _cmd_render,
    "qa": _cmd_qa,
    "deliver": _cmd_deliver,
    "resolve-export": _cmd_resolve_export,
    "gpu": _cmd_gpu,
    "gpu-leases": _cmd_gpu_leases,
    "ops": _cmd_ops,
    "webhooks": _cmd_webhooks,
    "assets": _cmd_assets,
}


def main(
    argv: Sequence[str] | None = None,
    *,
    client: Client | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run the CLI and return a process exit code (0 ok, 1 API/transport error)."""

    out = stdout or sys.stdout
    err = stderr or sys.stderr
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    json_mode = bool(getattr(args, "json", False))
    handler = _HANDLERS.get(args.command)
    if handler is None:  # pragma: no cover - argparse enforces choices
        print(f"error: unknown command {args.command}", file=err)
        return 2
    try:
        active_client = client or _build_client(args)
    except ValueError as exc:
        _emit_error(
            TelaStudioError("invalid_input", str(exc)),
            json_mode=json_mode,
            err=err,
        )
        return 1
    try:
        handler(args, active_client, out, json_mode)
    except TelaStudioError as exc:
        _emit_error(exc, json_mode=json_mode, err=err)
        return 1
    return 0


def run() -> None:
    """Console-script entry point."""

    raise SystemExit(main())
