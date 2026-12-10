"""Admission and hygiene linter for tenant recipient_learning policies."""
from collections import defaultdict
import re

from .learning import bind_targets
from .registry import normalize

PAREN_PORTFOLIO_ENUM_RE = re.compile(
    r"(?:PCVP|PVP)\s*\((?:TH|XD|NN|QT|VX)(?:\s*,\s*(?:TH|XD|NN|QT|VX))+\)",
    re.I,
)
VAGUE_COMMUNE_RE = re.compile(
    r"^(?:(?:chu\s+tich\s+)?(?:ubnd|uy\s+ban\s+nhan\s+dan)|(?:bi\s+thu\s+)?dang\s+uy)\s+"
    r"(?:cac\s+)?(?:xa|phuong).*(?:lien\s+quan|danh\s+sach|phu\s+luc|kem\s+theo)"
    r"|.*(?:co\s+danh\s+sach|danh\s+sach\s+gui|theo\s+danh\s+sach|phu\s+luc).*kem\s+theo"
    r"|.*duoc\s+kiem\s+toan.*danh\s+sach",
    re.I,
)


def _target_is_usable(target) -> bool:
    """A target is a name string, or a dict carrying a name and/or a code."""
    return isinstance(target, str) and bool(target.strip()) or (
        isinstance(target, dict) and bool(target.get("name") or target.get("code")))


def is_colon_enumeration(rule) -> bool:
    raw = str(rule.get("raw_alias") or "")
    if ":" not in raw:
        return False
    rhs = raw.split(":", 1)[1]
    has_list_sep = bool(re.search(r"[,;]|\bvà\b", rhs, re.I))
    return has_list_sep and len(rule.get("targets", [])) > 1


def lint_learning_policy(policy: dict, registry) -> dict:
    """Validate recipient_learning policy against Step-1 hygiene and Step-2 ceilings."""
    errors = []
    warnings_step2 = []

    groups = policy.get("groups", {})
    if not isinstance(groups, dict):
        errors.append({"code": "invalid_groups_container", "detail": "groups must be a dict"})
        groups = {}

    group_target_sets = {}
    for gid, gdef in groups.items():
        fake_rule = {"verification_status": "verified", "group_ref": gid}
        members, reason = bind_targets(fake_rule, registry)
        if reason or not members:
            errors.append({
                "code": "invalid_binding",
                "group_id": gid,
                "detail": reason or "empty group",
            })
        else:
            group_target_sets[frozenset(m.recipient_id for m in members)] = gid
        if gdef.get("kind") == "targets":
            for t in gdef.get("targets", []):
                if not _target_is_usable(t):
                    errors.append({"code": "invalid_binding", "group_id": gid, "detail": f"target needs name or code: {t}"})

    seen_keys = {}
    inline_target_sets = defaultdict(list)

    for idx, rule in enumerate(policy.get("rules", [])):
        raw = str(rule.get("raw_alias") or "")
        doc_ctx = rule.get("document_context") or {}
        sign_number = str(doc_ctx.get("sign_number") or "")
        is_doc_scoped = bool(sign_number)

        key = (
            normalize(raw),
            normalize(rule.get("qualifier")),
            tuple(sorted(rule.get("sections", []))),
            normalize(sign_number),
        )
        if key in seen_keys:
            errors.append({
                "code": "duplicate_rule_key",
                "index": idx,
                "raw_alias": raw,
                "detail": f"duplicates rule[{seen_keys[key]}]",
            })
        else:
            seen_keys[key] = idx

        if rule.get("verification_status") == "verified":
            members, reason = bind_targets(rule, registry)
            if reason or not members:
                errors.append({
                    "code": "invalid_binding",
                    "index": idx,
                    "raw_alias": raw,
                    "detail": reason or "empty targets",
                })
                member_ids = frozenset()
            else:
                member_ids = frozenset(m.recipient_id for m in members)
            for t in rule.get("targets", []):
                if not _target_is_usable(t):
                    errors.append({"code": "invalid_binding", "index": idx, "raw_alias": raw,
                                   "detail": f"target needs name or code: {t}"})
        else:
            member_ids = frozenset()

        if is_doc_scoped:
            errors.append({
                "code": "doc_specific_context",
                "index": idx,
                "raw_alias": raw,
                "sign_number": sign_number,
            })
            continue

        if is_colon_enumeration(rule):
            errors.append({
                "code": "colon_enumeration",
                "index": idx,
                "raw_alias": raw,
                "detail": f"targets={len(rule.get('targets', []))}",
            })
        if PAREN_PORTFOLIO_ENUM_RE.search(raw):
            errors.append({
                "code": "paren_portfolio_enum",
                "index": idx,
                "raw_alias": raw,
            })
        inline_targets = rule.get("targets", [])
        if len(inline_targets) >= 50 and not rule.get("group_ref"):
            errors.append({
                "code": "inline_large_group_dump",
                "index": idx,
                "raw_alias": raw,
                "detail": f"inline targets={len(inline_targets)}",
            })
        if len(inline_targets) >= 5 and not rule.get("group_ref") and member_ids:
            if member_ids in group_target_sets:
                errors.append({
                    "code": "duplicated_inline_group",
                    "index": idx,
                    "raw_alias": raw,
                    "detail": f"matches defined group {group_target_sets[member_ids]!r}",
                })
            else:
                inline_target_sets[member_ids].append((idx, raw))

        if VAGUE_COMMUNE_RE.match(normalize(raw)):
            errors.append({
                "code": "vague_commune_global",
                "index": idx,
                "raw_alias": raw,
            })

    for member_ids, occurrences in inline_target_sets.items():
        if len(occurrences) >= 2:
            for idx, raw in occurrences:
                errors.append({
                    "code": "duplicated_inline_group",
                    "index": idx,
                    "raw_alias": raw,
                    "detail": f"inline group of {len(member_ids)} members duplicated {len(occurrences)} times",
                })

    rules = policy.get("rules", [])
    return {
        "errors": errors,
        "warnings_step2": warnings_step2,
        "stats": {
            "total_rules": len(rules),
            "groups_defined": len(groups),
            "group_ref_rules": sum(1 for r in rules if r.get("group_ref")),
            "error_count": len(errors),
            "warning_step2_count": len(warnings_step2),
        },
    }
