"""Validate, tidy and (optionally) rewrite VPUB recipient learning or review candidate files.

Run it after adding or editing rules by hand:

    python tools/format_recipient_learning.py                       # check main rule file
    python tools/format_recipient_learning.py --write               # validate & compact main rule file
    python tools/format_recipient_learning.py --review              # check review candidates file
    python tools/format_recipient_learning.py --review --prune --write  # prune junk/resolved & compact review file

--write never changes what a kept rule resolves to: it aborts (file untouched) if a rule no longer binds
to the exact same recipients, or if the linter reports errors.
"""
import argparse
import asyncio
from collections import Counter
import copy
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from ai_document_sender.config import Settings
from ai_document_sender.contracts import DocumentMetadata, Extraction
from ai_document_sender.learning import (
    REVIEW_FILENAME,
    bind_targets,
    load_learning_file,
    load_review_candidates_file,
    normalize_learning_policy,
)
from ai_document_sender.learning_format import (
    format_policy,
    format_review_candidates,
    registry_with_policy,
)
from ai_document_sender.learning_lint import lint_learning_policy
from ai_document_sender.mentions import make_mention
from ai_document_sender.registry import Registry
from ai_document_sender.resolver import resolve_mentions

DEFAULT_PATH = ROOT / "resources" / "tenants" / "vpub" / "recipient_learning.v1.json"
DEFAULT_REVIEW_PATH = ROOT / "resources" / "tenants" / "vpub" / REVIEW_FILENAME

OCR_GARBAGE_RE = re.compile(r"^(?:\d+|T\s*M|KT|TL|Ngu|N\s+trê|Như\s+trên.*|C\s*H.*)$", re.I)
PROSE_LEAK_RE = re.compile(r"^(?:Văn\s+bản\s+số\s+\d|Các\s+Ban\s+QLDA\s+gửi\s+Văn\s+bản)", re.I)


async def _prune_review_rules(rules: list[dict], registry: Registry, scope: str) -> tuple[list[dict], Counter]:
    kept = []
    dropped = Counter()
    for rule in rules:
        raw = str(rule.get("raw_alias") or "").strip()
        reasons = set(rule.get("review_reasons") or [])
        if (
            "extraction_or_reference_requires_review" in reasons
            or len(raw) <= 2
            or OCR_GARBAGE_RE.match(raw)
            or PROSE_LEAK_RE.match(raw)
        ):
            dropped["ocr_garbage"] += 1
            continue

        doc_sign = str((rule.get("document_context") or {}).get("sign_number") or "")
        sec = (rule.get("sections") or ["noi_nhan"])[0]
        meta = DocumentMetadata(document_id=doc_sign or "review-prune", sign_number=doc_sign or None, issuer=scope)
        kind = "group" if len(rule.get("targets", [])) > 1 else "unit"
        m = make_mention(raw, kind, 1, sec, qualifier=rule.get("qualifier"), organization_scope=scope)
        res = await resolve_mentions(
            Extraction(status="complete", mentions=[m], pages=[]),
            registry,
            meta,
            "prune-check",
            "sha-prune",
            _subcall=True,
        )
        if not res.unresolved and (res.people or res.units):
            dropped["already_resolved"] += 1
            continue

        members, bind_reason = bind_targets(rule, registry)
        if bind_reason or not members:
            dropped["unbindable"] += 1
            continue

        kept.append(rule)
    return kept, dropped


def _write_if_changed(path: Path, text: str, original_text: str, write: bool) -> int:
    changed = text != original_text
    if not write:
        print("File can chuan hoa lai (chay them --write)." if changed else "File da dung chuan.")
        return 0
    if changed:
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(text, encoding="utf-8", newline="\n")
        temporary.replace(path)
        print(f"Da ghi {path} ({len(text.encode('utf-8')):,} bytes).")
    else:
        print("Khong co gi can ghi.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--path", type=Path, default=None)
    parser.add_argument("--review", action="store_true", help="format recipient_review_candidates.v1.json")
    parser.add_argument("--prune", action="store_true", help="drop resolved/garbage/unbindable review candidates")
    parser.add_argument("--write", action="store_true", help="rewrite the file in canonical compact layout")
    args = parser.parse_args()

    is_review = args.review or (args.path is not None and args.path.name == REVIEW_FILENAME)
    target_path = args.path or (DEFAULT_REVIEW_PATH if is_review else DEFAULT_PATH)

    settings = Settings(
        lookup_db=target_path.parent / "lookup.db",
        tenants_dir=target_path.parents[1],
        policy_path=ROOT / "resources" / "policies" / "recipient_aliases.v1.json",
        runtime_dir=ROOT / "runtime",
        default_tenant="vpub",
    )
    registry = Registry(settings)
    registry.tenant_id = "vpub"
    original_text = target_path.read_text(encoding="utf-8-sig")

    if is_review:
        policy = load_review_candidates_file(target_path)
        orig_count = len(policy["rules"])
        if args.prune:
            scope = policy.get("organization_scope") or "UBND tỉnh Gia Lai"
            kept, dropped = asyncio.run(_prune_review_rules(policy["rules"], registry, scope))
            policy["rules"] = kept
            print(
                f"Prune review: {orig_count} -> {len(kept)} ung vien "
                f"(already_resolved={dropped['already_resolved']}, ocr_garbage={dropped['ocr_garbage']}, "
                f"unbindable={dropped['unbindable']})"
            )
        try:
            text, compact = format_review_candidates(policy, registry)
        except ValueError as error:
            print(f"LOI: {error}", file=sys.stderr)
            return 1
        print(f"{len(compact['rules'])} ung vien review")
        return _write_if_changed(target_path, text, original_text, args.write)

    policy = load_learning_file(target_path)
    try:
        text, compact = format_policy(policy, registry)
    except ValueError as error:
        print(f"LOI: {error}", file=sys.stderr)
        return 1

    expanded = normalize_learning_policy(copy.deepcopy(compact))
    report = lint_learning_policy(expanded, registry_with_policy(registry, expanded))
    for item in report["errors"]:
        print("LOI:", json.dumps(item, ensure_ascii=False), file=sys.stderr)
    stats = report["stats"]
    print(f"{stats['total_rules']} luat, {stats['groups_defined']} nhom, {len(report['errors'])} loi lint, "
          f"{len(report['warnings_step2'])} canh bao")
    if report["errors"]:
        return 1
    return _write_if_changed(target_path, text, original_text, args.write)


if __name__ == "__main__":
    raise SystemExit(main())
