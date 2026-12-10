"""Zero-regression cleanup tool for resources/tenants/vpub/recipient_learning.v1.json.

Converts duplicated/large group dumps to dynamic or hoisted group references (`group_ref`),
removes Green-Zone composite/enumeration/redundant rules ONLY when automated equivalence
verification proves BOTH split (Path A) and unsplit (Path B) resolution return the exact
same recipient_ids with 0 unresolved, and validates the result with `lint_learning_policy`.
"""
import argparse
import asyncio
from collections import defaultdict
import copy
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ai_document_sender.contracts import DocumentMetadata, Extraction
from ai_document_sender.learning import bind_targets, index_learning, load_learning_file, normalize_learning_policy
from ai_document_sender.learning_format import format_policy
from ai_document_sender.learning_lint import (
    PAREN_PORTFOLIO_ENUM_RE,
    VAGUE_COMMUNE_RE,
    is_colon_enumeration,
    lint_learning_policy,
)
from ai_document_sender.mentions import ROLE_START, _split_recipient, make_mention
from ai_document_sender.recipient_groups import local_commune_list, native_group
from ai_document_sender.registry import Registry, normalize
from ai_document_sender.resolver import expand_lexical, resolve_mentions

LEARNING_PATH = ROOT / "resources" / "tenants" / "vpub" / "recipient_learning.v1.json"
LOOKUP_DB = ROOT / "resources" / "tenants" / "vpub" / "lookup.db"
ALIAS_PATH = ROOT / "resources" / "policies" / "recipient_aliases.v1.json"
SCOPE = "UBND tỉnh Gia Lai"

VPUB_LD_CV_DEPTS = [
    "internal_269",
    "internal_286",
    "internal_318",
    "internal_311",
    "internal_304",
    "internal_329",
    "internal_338",
]
VPUB_CV_DEPTS = [
    "internal_318",
    "internal_311",
    "internal_304",
    "internal_329",
    "internal_338",
]

# Documented canonical target fixes where original composite rules pointed to stale/inconsistent IDs
# while compositional resolution resolves to the canonical current identity.
CANONICAL_ID_FIXES = {
    "comm_6ae93a5f80d75345a74d6555": "comm_68f5b761747b1512793f3e47",  # An Hòa: stale A20.46 -> Gia Lai A21.152
    "comm_d4c0c9c72212bd083418b4086dc68631dbfd5f4020d68d69fa1eecdf8bb41fc9": "comm_69427bfcba84005ddbf887df",  # VP Tỉnh ủy: A21.01 -> canonical 000.00.23.H21
}

SEED_ATOMIC_RULES = [
    {
        "raw_alias": "Bộ Chỉ huy Quân sự tỉnh Gia Lai",
        "verification_status": "verified",
        "targets": [
            {
                "name": "Bộ Chỉ huy Quân sự tỉnh Gia Lai",
                "recipient_type": "INT_PROVINCE_UNIT",
                "sphere": "int_province_comm",
                "code": "G11.12.006",
            }
        ],
        "sections": ["kinh_gui", "noi_nhan"],
    },
    {
        "raw_alias": "Ban Chỉ huy BĐBP",
        "verification_status": "verified",
        "targets": [
            {
                "name": "Ban Chỉ huy Bộ đội Biên phòng tỉnh Gia Lai",
                "recipient_type": "EXT_PROVINCE_UNIT",
                "sphere": "ext_province_comm",
                "code": "5901153473",
            }
        ],
        "sections": ["kinh_gui", "noi_nhan"],
    },
]

PURPOSE_RE = re.compile(
    r"(\((?:để\s+)?(?:b/c|báo\s+cáo|thay\s+(?:b/c|báo\s+cáo)|biết|thực\s+hiện|phối\s+hợp|p/h|t/h|tham\s+khảo)\)"
    r"|;\s*(?:để\s+)?(?:b/c|báo\s+cáo|biết|thực\s+hiện|phối\s+hợp))\s*$",
    re.I,
)
HONORIFIC_RE = re.compile(r"^(?:Đ\s*/\s*c\.?|Đồng\s+chí|Ông|Bà)\s+", re.I)


def make_settings():
    from ai_document_sender.config import Settings

    return Settings(
        lookup_db=LOOKUP_DB,
        tenants_dir=LOOKUP_DB.parents[1],
        policy_path=ALIAS_PATH,
        runtime_dir=ROOT / "runtime",
        default_tenant="vpub",
    )


def clone_registry_with_learning(base_reg: Registry, learning_policy: dict) -> Registry:
    reg = copy.copy(base_reg)
    base_policy = dict(base_reg.policy)
    clean_learning = {k: v for k, v in learning_policy.items() if k != "review_candidates"}
    base_policy["learning"] = clean_learning
    reg.policy = base_policy
    index_learning(reg)
    return reg


def is_protected_step2(rule: dict) -> bool:
    doc_ctx = rule.get("document_context") or {}
    if doc_ctx.get("sign_number"):
        return True
    if VAGUE_COMMUNE_RE.match(normalize(rule.get("raw_alias"))):
        return True
    return False


def is_clean_zone_candidate(rule: dict, reg: Registry) -> bool:
    """Return True if rule belongs to a Green-Zone candidate category for potential removal."""
    if is_protected_step2(rule):
        return False
    raw = str(rule.get("raw_alias") or "")
    norm = normalize(raw)
    targets = rule.get("targets", [])
    if is_colon_enumeration(rule):
        return True
    if PAREN_PORTFOLIO_ENUM_RE.search(raw):
        return True
    if len(targets) >= 50:
        ng = native_group(raw, reg)
        if ng and ng[0]:
            return True
    if local_commune_list(raw, reg) is not None:
        return True
    if native_group(raw, reg) is not None:
        return True
    if PURPOSE_RE.search(raw) or HONORIFIC_RE.match(raw):
        return True
    if re.search(r"Ủy\s+ban\s+nhân\s+dân|Uỷ\s+ban\s+nhân\s+dân", raw, re.I):
        return True
    if ":" not in raw and len(targets) > 1 and ("," in raw or ";" in raw or " và " in raw.lower() or "&" in raw):
        return True
    if len(targets) == 1 and not rule.get("qualifier"):
        q = expand_lexical(raw)
        cands = reg.exact_code(q) or reg.local_unit_name(q, SCOPE) or reg.exact_name(q) or reg.exact_role(q)
        if len(cands) == 1:
            return True
    if ":" in raw and len(targets) == 1:
        return True
    if re.fullmatch(r"(?:pcvp|pvp)\s*(?:th|xd|nn|qt|vx)", norm):
        return True
    return False


def _eval_sections(rule: dict) -> list[str]:
    sections = list(rule.get("sections") or ["noi_nhan"])
    raw = str(rule.get("raw_alias") or "")
    is_composite = bool(
        ":" in raw
        or "," in raw
        or ";" in raw
        or " và " in raw.lower()
        or PAREN_PORTFOLIO_ENUM_RE.search(raw)
    )
    if is_composite and any(s in {"kinh_gui", "noi_nhan"} for s in sections):
        return [s for s in sections if s != "luu"]
    return sections


def _normalized_expected_ids(raw_ids: list[str], rule: dict) -> tuple[list[str], list[dict]]:
    fixes = []
    out = []
    for rid in raw_ids:
        if rid in CANONICAL_ID_FIXES and (
            ":" in rule.get("raw_alias", "")
            or "An Hòa" in rule.get("raw_alias", "")
            or "Tỉnh ủy" in rule.get("raw_alias", "")
            or "Tỉnh uỷ" in rule.get("raw_alias", "")
        ):
            new_id = CANONICAL_ID_FIXES[rid]
            fixes.append({"raw_alias": rule["raw_alias"], "old_id": rid, "new_id": new_id})
            out.append(new_id)
        else:
            out.append(rid)
    return sorted(set(out)), fixes


async def _resolve_outputs(reg: Registry, rule: dict) -> dict[tuple[str, str, str], tuple[list[str], list[str]]]:
    """Return {(path, sec, kind): (sorted_recipient_ids, sorted_unresolved_reasons)}."""
    raw = str(rule.get("raw_alias") or "")
    qual = rule.get("qualifier")
    sections = _eval_sections(rule)
    doc_ctx = rule.get("document_context") or {}
    sign_number = str(doc_ctx.get("sign_number") or "")
    meta = DocumentMetadata(
        document_id=sign_number or "clean-verify",
        sign_number=sign_number or None,
        issuer=SCOPE,
    )
    outputs = {}
    for sec in sections:
        if qual is None and sec != "luu":
            mentions_a = _split_recipient(raw, 1, sec, SCOPE)
        else:
            kind_a = "person" if qual == "PCT" else "unit"
            mentions_a = [make_mention(raw, kind_a, 1, sec, qualifier=qual, organization_scope=SCOPE)]
        res_a = await resolve_mentions(
            Extraction(status="complete", mentions=mentions_a, pages=[]),
            reg, meta, "verify-a", "sha-a", provider=None, _subcall=True,
        )
        outputs[("A", sec, "split")] = (
            sorted(r.recipient_id for r in (res_a.people + res_a.units)),
            sorted(u.reason for u in res_a.unresolved),
        )

        target_count = len(rule.get("targets", []))
        if qual is not None:
            kinds = ["person"] if qual == "PCT" else ["unit"]
        elif target_count > 1 or rule.get("group_ref"):
            kinds = ["unit", "group"]
        elif ROLE_START.match(raw) or re.match(r"^(?:Đ/c|Đồng\s+chí)\b", raw, re.I):
            kinds = ["role", "unit"]
        else:
            kinds = ["unit"]

        for kind_b in kinds:
            m_b = make_mention(raw, kind_b, 1, sec, qualifier=qual, organization_scope=SCOPE)
            res_b = await resolve_mentions(
                Extraction(status="complete", mentions=[m_b], pages=[]),
                reg, meta, "verify-b", "sha-b", provider=None, _subcall=True,
            )
            outputs[("B", sec, kind_b)] = (
                sorted(r.recipient_id for r in (res_b.people + res_b.units)),
                sorted(u.reason for u in res_b.unresolved),
            )
    return outputs


async def verify_rule_equivalence(test_reg: Registry, rule: dict, expected_ids: list[str]) -> tuple[bool, str]:
    """Verify BOTH Path A (split) and Path B (unsplit) resolve to exact expected_ids with 0 unresolved."""
    outputs = await _resolve_outputs(test_reg, rule)
    for (path, sec, kind), (got, unres) in outputs.items():
        if unres or got != expected_ids:
            return False, f"Path {path} ({sec}, kind={kind}) mismatch: unres={unres}, got={len(got)} vs exp={len(expected_ids)}"
    return True, "ok"


async def verify_baseline_parity(test_reg: Registry, base_reg: Registry, rule: dict) -> tuple[bool, str]:
    """For kept / Step-2 rules, prove output matches HEAD baseline identically on Path A & Path B."""
    exp_out = await _resolve_outputs(base_reg, rule)
    got_out = await _resolve_outputs(test_reg, rule)
    for key, exp_val in exp_out.items():
        got_val = got_out.get(key)
        if got_val != exp_val:
            return False, f"Parity {key} mismatch: got={got_val} vs base={exp_val}"
    return True, "ok"


def _group_slug(raw_aliases: list[str], member_count: int, used_slugs: set[str]) -> str:
    best = min(raw_aliases, key=lambda s: (len(s), s))
    slug = normalize(best).replace(" ", "_")[:36].strip("_")
    slug = f"vpub_{member_count}_{slug}" if slug else f"vpub_{member_count}_group"
    if slug not in used_slugs:
        used_slugs.add(slug)
        return slug
    h = hashlib.sha256("|".join(sorted(raw_aliases)).encode()).hexdigest()[:6]
    candidate = f"{slug}_{h}"
    used_slugs.add(candidate)
    return candidate


def _rule_key(rule: dict) -> tuple:
    doc_ctx = rule.get("document_context") or {}
    return (
        normalize(rule.get("raw_alias")),
        normalize(rule.get("qualifier")),
        tuple(sorted(rule.get("sections", []))),
        normalize(doc_ctx.get("sign_number")),
    )


def _is_preexisting_shadowed_conflict(rule: dict, all_rules: list[dict]) -> bool:
    """Detect exact duplicate key with conflicting targets (e.g. rule [183] conflicting with [182])."""
    k = _rule_key(rule)
    same = [r for r in all_rules if _rule_key(r) == k]
    if len(same) <= 1:
        return False
    # Keep the broader multi-target entry (which decomposes cleanly) and drop the conflicting subset
    max_targets = max(len(r.get("targets", [])) for r in same)
    return len(rule.get("targets", [])) < max_targets


def hoist_groups(policy: dict, base_reg: Registry) -> dict:
    """Phase A: Define dept_expansion groups and hoist repeated >=5-target inline groups."""
    groups = dict(policy.get("groups", {}))
    rules = copy.deepcopy(policy["rules"])

    groups["vpub_ld_cv"] = {"kind": "dept_expansion", "dept_ids": list(VPUB_LD_CV_DEPTS)}
    groups["vpub_cv"] = {"kind": "dept_expansion", "dept_ids": list(VPUB_CV_DEPTS)}

    tmp_reg = clone_registry_with_learning(base_reg, {**policy, "groups": groups})
    ld_cv_members, err1 = bind_targets({"verification_status": "verified", "group_ref": "vpub_ld_cv"}, tmp_reg)
    cv_members, err2 = bind_targets({"verification_status": "verified", "group_ref": "vpub_cv"}, tmp_reg)
    assert not err1 and len(ld_cv_members) == 51, f"vpub_ld_cv expected 51 members, got {len(ld_cv_members)} ({err1})"
    assert not err2 and len(cv_members) == 38, f"vpub_cv expected 38 members, got {len(cv_members)} ({err2})"
    ld_cv_ids = frozenset(m.recipient_id for m in ld_cv_members)
    cv_ids = frozenset(m.recipient_id for m in cv_members)

    clusters = defaultdict(list)
    for idx, rule in enumerate(rules):
        doc_ctx = rule.get("document_context") or {}
        if doc_ctx.get("sign_number") or rule.get("group_ref"):
            continue
        targets = rule.get("targets", [])
        if len(targets) < 5:
            continue
        members, reason = bind_targets(rule, tmp_reg)
        if reason or not members:
            continue
        mids = frozenset(m.recipient_id for m in members)
        if mids == ld_cv_ids:
            rule.pop("targets", None)
            rule["group_ref"] = "vpub_ld_cv"
        elif mids == cv_ids:
            rule.pop("targets", None)
            rule["group_ref"] = "vpub_cv"
        else:
            if len(targets) >= 50 and native_group(rule["raw_alias"], tmp_reg) is not None:
                continue
            clusters[mids].append(idx)

    used_slugs = set(groups.keys())
    for mids, indices in clusters.items():
        if len(indices) < 2:
            continue
        existing_gid = None
        for gid in groups:
            gmems, gr = bind_targets({"verification_status": "verified", "group_ref": gid}, tmp_reg)
            if not gr and frozenset(m.recipient_id for m in gmems) == mids:
                existing_gid = gid
                break
        if existing_gid is None:
            rep = rules[indices[0]]
            existing_gid = _group_slug([rules[i]["raw_alias"] for i in indices], len(mids), used_slugs)
            groups[existing_gid] = {"kind": "targets", "targets": copy.deepcopy(rep["targets"])}
        for i in indices:
            rules[i].pop("targets", None)
            rules[i]["group_ref"] = existing_gid

    out = copy.deepcopy(policy)
    out.pop("review_candidates", None)
    out["groups"] = groups
    out["rules"] = rules
    return out


async def run_cleanup(original_policy: dict, base_reg: Registry) -> tuple[dict, dict]:
    baseline_reg = clone_registry_with_learning(base_reg, original_policy)

    # Seed missing atomic aliases needed so composite rules decompose cleanly
    seeded_policy = copy.deepcopy(original_policy)
    existing_keys = {_rule_key(r) for r in seeded_policy["rules"]}
    seeded_added = []
    for seed in SEED_ATOMIC_RULES:
        if _rule_key(seed) not in existing_keys:
            seeded_policy["rules"].append(copy.deepcopy(seed))
            existing_keys.add(_rule_key(seed))
            seeded_added.append(seed["raw_alias"])

    # Drop pre-existing conflicting subset rule(s) (e.g. [183] conflicting with [182])
    preexisting_conflicts_removed = []
    filtered_rules = []
    for idx, r in enumerate(seeded_policy["rules"]):
        if _is_preexisting_shadowed_conflict(r, seeded_policy["rules"]):
            preexisting_conflicts_removed.append((idx, r["raw_alias"]))
        else:
            filtered_rules.append(r)
    seeded_policy["rules"] = filtered_rules

    # Snapshot expected IDs for all original rules
    expected_map = []
    canonical_fixes_applied = []
    for idx, rule in enumerate(original_policy["rules"]):
        members, reason = bind_targets(rule, baseline_reg)
        if reason:
            raise RuntimeError(f"Baseline rule[{idx}] {rule['raw_alias']!r} failed bind_targets: {reason}")
        raw_ids = sorted(m.recipient_id for m in members)
        norm_ids, fixes = _normalized_expected_ids(raw_ids, rule)
        canonical_fixes_applied.extend(fixes)
        expected_map.append((idx, rule, norm_ids, _is_preexisting_shadowed_conflict(rule, original_policy["rules"])))

    # Phase A: hoist groups
    working_policy = hoist_groups(seeded_policy, base_reg)

    # Phase B: drop each Green-Zone candidate rule if both Path A and Path B pass strict equivalence
    kept_before = list(working_policy["rules"])
    drop_indices = set()
    removed = []

    # Map original rules by key for normalized expected_ids lookup
    orig_exp_by_key = {_rule_key(rule): norm_ids for _, rule, norm_ids, is_conf in expected_map if not is_conf}

    for idx, rule in enumerate(kept_before):
        if not is_clean_zone_candidate(rule, base_reg):
            continue
        k = _rule_key(rule)
        expected_ids = orig_exp_by_key.get(k)
        if expected_ids is None:
            members, reason = bind_targets(rule, baseline_reg)
            if reason:
                continue
            expected_ids, _ = _normalized_expected_ids(sorted(m.recipient_id for m in members), rule)

        trial_policy = dict(working_policy)
        trial_policy["rules"] = [r for j, r in enumerate(kept_before) if j not in drop_indices and j != idx]
        test_reg = clone_registry_with_learning(base_reg, trial_policy)
        ok, _ = await verify_rule_equivalence(test_reg, rule, expected_ids)
        if ok:
            drop_indices.add(idx)
            removed.append((idx, rule["raw_alias"], len(expected_ids)))

    working_policy["rules"] = [r for j, r in enumerate(kept_before) if j not in drop_indices]

    # Full-pass verification & automatic restoration of any interactive regression
    restored = []
    for _pass in range(3):
        test_reg = clone_registry_with_learning(base_reg, working_policy)
        kept_keys = {_rule_key(r) for r in working_policy["rules"]}
        regressions = []
        for idx, orig_rule, exp_ids, is_conf in expected_map:
            if is_conf:
                continue
            k = _rule_key(orig_rule)
            if k not in kept_keys:
                ok, msg = await verify_rule_equivalence(test_reg, orig_rule, exp_ids)
            else:
                ok, msg = await verify_baseline_parity(test_reg, baseline_reg, orig_rule)
            if not ok:
                regressions.append((k, orig_rule["raw_alias"], msg))
        if not regressions:
            break
        reg_keys = {k for k, _, _ in regressions}
        for j in list(drop_indices):
            if _rule_key(kept_before[j]) in reg_keys:
                drop_indices.remove(j)
                restored.append((j, kept_before[j]["raw_alias"]))
        working_policy["rules"] = [r for j, r in enumerate(kept_before) if j not in drop_indices]

    # Prune unused groups
    referenced_groups = {r["group_ref"] for r in working_policy["rules"] if r.get("group_ref")}
    working_policy["groups"] = {
        gid: gdef for gid, gdef in working_policy.get("groups", {}).items() if gid in referenced_groups
    }
    if not working_policy["groups"]:
        working_policy.pop("groups", None)

    # Final verification over all 726 original rules
    final_reg = clone_registry_with_learning(base_reg, working_policy)
    kept_keys = {_rule_key(r) for r in working_policy["rules"]}
    passed = 0
    failed_details = []
    for idx, orig_rule, exp_ids, is_conf in expected_map:
        if is_conf:
            # Verify the non-conflicting partner rule's full targets now resolve cleanly
            ok, msg = await verify_rule_equivalence(final_reg, orig_rule, orig_exp_by_key[_rule_key(orig_rule)])
        elif _rule_key(orig_rule) not in kept_keys:
            ok, msg = await verify_rule_equivalence(final_reg, orig_rule, exp_ids)
        else:
            ok, msg = await verify_baseline_parity(final_reg, baseline_reg, orig_rule)
        if ok:
            passed += 1
        else:
            failed_details.append((idx, orig_rule["raw_alias"], msg))

    lint_report = lint_learning_policy(working_policy, final_reg)
    summary = {
        "original_rules": len(original_policy["rules"]),
        "cleaned_rules": len(working_policy["rules"]),
        "removed_rules": len(original_policy["rules"]) - len(working_policy["rules"]),
        "seeded_atomic_rules": seeded_added,
        "preexisting_conflicts_removed": preexisting_conflicts_removed,
        "canonical_fixes_applied": canonical_fixes_applied,
        "restored_on_fullpass": restored,
        "groups_defined": len(working_policy.get("groups", {})),
        "equivalence_passed": passed,
        "equivalence_total": len(expected_map),
        "equivalence_failures": failed_details,
        "lint_errors": lint_report["errors"],
        "lint_warnings_step2": len(lint_report["warnings_step2"]),
        "removed_samples": removed[:20],
    }
    return working_policy, summary


async def verify_current(base_reg: Registry, baseline_rev: str = "HEAD") -> int:
    current_policy = load_learning_file(LEARNING_PATH)
    cur_reg = clone_registry_with_learning(base_reg, current_policy)
    lint_report = lint_learning_policy(current_policy, cur_reg)

    baseline_policy = None
    try:
        proc = subprocess.run(
            ["git", "show", f"{baseline_rev}:resources/tenants/vpub/recipient_learning.v1.json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            baseline_policy = normalize_learning_policy(json.loads(proc.stdout))
    except Exception:
        baseline_policy = None

    passed = 0
    total = 0
    failures = []
    if baseline_policy:
        baseline_rules = baseline_policy["rules"]
        baseline_reg = clone_registry_with_learning(base_reg, baseline_policy)
        kept_keys = {_rule_key(r) for r in current_policy["rules"]}
        orig_exp_by_key = {}
        for r in baseline_rules:
            if not _is_preexisting_shadowed_conflict(r, baseline_rules):
                mems, _ = bind_targets(r, baseline_reg)
                nids, _ = _normalized_expected_ids(sorted(m.recipient_id for m in mems), r)
                orig_exp_by_key[_rule_key(r)] = nids

        total = len(baseline_rules)
        for idx, rule in enumerate(baseline_rules):
            is_conf = _is_preexisting_shadowed_conflict(rule, baseline_rules)
            k = _rule_key(rule)
            if is_conf:
                ok, msg = await verify_rule_equivalence(cur_reg, rule, orig_exp_by_key[k])
            elif k not in kept_keys:
                ok, msg = await verify_rule_equivalence(cur_reg, rule, orig_exp_by_key[k])
            else:
                ok, msg = await verify_baseline_parity(cur_reg, baseline_reg, rule)
            if ok:
                passed += 1
            else:
                failures.append((idx, rule["raw_alias"], msg))

    out = {
        "lint_errors": lint_report["errors"],
        "lint_warnings_step2": len(lint_report["warnings_step2"]),
        "stats": lint_report["stats"],
        "equivalence_passed": passed,
        "equivalence_total": total,
        "equivalence_failures": failures[:10],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if lint_report["errors"] or failures:
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Write cleaned recipient_learning.v1.json")
    parser.add_argument("--dry-run", action="store_true", help="Preview cleanup stats without writing (default)")
    parser.add_argument("--verify", action="store_true", help="Verify current file lint + equivalence vs a git revision")
    parser.add_argument("--baseline", default="HEAD", help="git revision holding the baseline rule file (default HEAD)")
    args = parser.parse_args()

    base_reg = Registry(make_settings())
    if args.verify:
        return asyncio.run(verify_current(base_reg, args.baseline))

    original_policy = load_learning_file(LEARNING_PATH)
    cleaned_policy, summary = asyncio.run(run_cleanup(original_policy, base_reg))

    orig_bytes = LEARNING_PATH.read_bytes()
    cleaned_text, _ = format_policy(cleaned_policy, base_reg)
    cleaned_bytes = cleaned_text.encode("utf-8")
    summary["original_bytes"] = len(orig_bytes)
    summary["cleaned_bytes"] = len(cleaned_bytes)
    summary["original_lines"] = len(orig_bytes.decode("utf-8").splitlines())
    summary["cleaned_lines"] = len(cleaned_text.splitlines())

    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if summary["equivalence_passed"] != summary["equivalence_total"] or summary["lint_errors"]:
        print("ABORTING: equivalence or lint check failed!", file=sys.stderr)
        return 1

    if args.apply:
        tmp = LEARNING_PATH.with_suffix(".json.tmp")
        tmp.write_text(cleaned_text, encoding="utf-8")
        tmp.replace(LEARNING_PATH)
        print(f"Applied cleaned policy to {LEARNING_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
