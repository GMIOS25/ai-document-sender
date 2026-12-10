"""Reviewed, tenant-local aliases; names are rebound to the current directory."""
import json
import re

from .registry import normalize


FILENAME = 'recipient_learning.v1.json'
REVIEW_FILENAME = 'recipient_review_candidates.v1.json'

_PURPOSE_SUFFIX_RE = re.compile(
    r"\s*(?:\((?:để\s+)?(?:b/c|báo\s+cáo|thay\s+(?:b/c|báo\s+cáo)|biết|thực\s+hiện|phối\s+hợp|p/h|t/h|tham\s+khảo)\)"
    r"|;\s*(?:để\s+)?(?:b/c|báo\s+cáo|biết|thực\s+hiện|phối\s+hợp|p/h|t/h))\s*$",
    re.I,
)
_HONORIFIC_PREFIX_RE = re.compile(r"^(?:Đ\s*/\s*c\.?|Đồng\s+chí|Ông|Bà)\s+", re.I)


def _canonical_lookup_forms(raw):
    text = str(raw or '').strip()
    no_purpose = _PURPOSE_SUFFIX_RE.sub('', text).strip(' ;:-')
    no_honorific = _HONORIFIC_PREFIX_RE.sub('', text).strip(' ;:-')
    both_stripped = _HONORIFIC_PREFIX_RE.sub('', no_purpose).strip(' ;:-')
    forms = []
    seen = set()

    def add(val):
        n = normalize(val)
        if n and n not in seen:
            seen.add(n)
            forms.append(n)

    for seed in (text, no_purpose, no_honorific, both_stripped):
        n = normalize(seed)
        if not n:
            continue
        add(n)
        add(re.sub(r'\buy ban nhan dan\b', 'ubnd', n))
        add(re.sub(r'\bubnd\b', 'uy ban nhan dan', n))
        add(re.sub(r'\bbch\s*qs\b', 'bo chi huy quan su', n))
        add(re.sub(r'\bbdbp\b', 'bo doi bien phong', n))
        m_pvp = re.fullmatch(r'(?:pcvp|pvp)\s*(th|xd|nn|qt|vx)', n)
        if m_pvp:
            add(f'pvp{m_pvp.group(1)}')
    return forms


def normalize_learning_policy(data):
    """Fill the defaults that the compact rule file leaves out (in place).

    - rule without `verification_status` is `verified`
    - rule without `sections` uses the file-level `default_sections` (when present)
    - target route without `verification_status` is `verified`
    """
    default_sections = data.get('default_sections')
    for rule in data.get('rules', []):
        rule.setdefault('verification_status', 'verified')
        if default_sections and 'sections' not in rule:
            rule['sections'] = list(default_sections)
    for route in data.get('target_routes', []):
        route.setdefault('verification_status', 'verified')
    return data


def load_learning_file(path):
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if data.get('version') != 1 or not data.get('organization_scope') or not isinstance(data.get('rules'), list):
        raise ValueError('Invalid recipient learning policy')
    if 'groups' in data and not isinstance(data['groups'], dict):
        raise ValueError('Invalid recipient learning policy groups')
    return normalize_learning_policy(data)


def normalize_review_candidates(data):
    """Fill defaults omitted by the compact review candidates file (in place)."""
    default_status = data.get('default_verification_status', 'review_required')
    default_sections = data.get('default_sections')
    default_reasons = data.get('default_review_reasons')
    for rule in data.get('rules', []):
        rule.setdefault('verification_status', default_status)
        if default_sections and 'sections' not in rule:
            rule['sections'] = list(default_sections)
        if default_reasons and 'review_reasons' not in rule:
            rule['review_reasons'] = list(default_reasons)
    return data


def load_review_candidates_file(path):
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if data.get('version') != 1 or not isinstance(data.get('rules'), list):
        raise ValueError('Invalid recipient review candidates')
    return normalize_review_candidates(data)


def read_learning(db_path):
    path = db_path.parent / FILENAME
    if not path.exists():
        return {}
    data = load_learning_file(path)
    review_path = db_path.parent / REVIEW_FILENAME
    if review_path.exists():
        try:
            r_data = load_review_candidates_file(review_path)
            data['review_candidates'] = r_data.get('rules', [])
        except Exception:
            pass
    return data


def _bind_target_list(target_specs, registry):
    """A target is a name string, or a dict with `name` and/or `code` (+ optional sphere/role/type)."""
    members = {}
    for target in target_specs:
        if isinstance(target, str):
            target = {'name': target}
        if not target.get('name') and not target.get('code'):
            return [], 'learned_target_missing'
        if target.get('name') and not target.get('code') and not target.get('sphere'):
            routes = [route for route in registry.policy.get('learning', {}).get('target_routes', [])
                      if route.get('verification_status') == 'verified'
                      and normalize(route.get('name')) == normalize(target['name'])]
            if len(routes) > 1:
                return [], 'learned_target_ambiguous'
            if routes:
                target = {**routes[0], **target}
        matches = registry.exact_name(target['name']) if target.get('name') else registry.exact_code(target['code'])
        for field in ('role', 'code', 'sphere', 'recipient_type'):
            if target.get(field):
                matches = [r for r in matches if normalize(getattr(r, field)) == normalize(target[field])]
        if len(matches) != 1:
            return [], 'learned_target_missing' if not matches else 'learned_target_ambiguous'
        members[matches[0].recipient_id] = matches[0]
    return (list(members.values()), None) if members else ([], 'learned_target_missing')


def bind_targets(rule, registry):
    """Return all members only when each target has one current identity."""
    if rule.get('verification_status') not in ('verified', 'review_required'):
        return [], 'ambiguous_learned_alias'
    if rule.get('group_ref'):
        groups = registry.policy.get('learning', {}).get('groups', {})
        group_def = groups.get(rule['group_ref'])
        if not group_def:
            return [], 'learned_target_missing'
        kind = group_def.get('kind')
        if kind == 'dept_expansion':
            members = {}
            for dept_id in group_def.get('dept_ids', []):
                member_ids = getattr(registry, 'recipient_expansions', {}).get(dept_id, [])
                dept_members = [registry.by_id[mid] for mid in member_ids if mid in registry.by_id]
                if not dept_members:
                    dept = registry.by_id.get(dept_id)
                    if dept is not None:
                        dept_members = [
                            item for item in registry.by_id.values()
                            if item.recipient_type == 'INTERNAL_PERSON'
                            and normalize(item.parent_name) == normalize(dept.name)
                        ]
                if not dept_members:
                    return [], 'learned_target_missing'
                for item in dept_members:
                    members[item.recipient_id] = item
            return (list(members.values()), None) if members else ([], 'learned_target_missing')
        if kind == 'targets':
            return _bind_target_list(group_def.get('targets', []), registry)
        return [], 'learned_target_missing'
    return _bind_target_list(rule.get('targets', []), registry)


def index_learning(registry):
    registry._learned_aliases = {}
    for rule in registry.policy.get('learning', {}).get('rules', []):
        registry._learned_aliases.setdefault(normalize(rule['raw_alias']), []).append(rule)
    registry._review_candidates = {}
    for rule in registry.policy.get('learning', {}).get('review_candidates', []):
        registry._review_candidates.setdefault(normalize(rule['raw_alias']), []).append(rule)


def learned_alias(registry, raw, metadata, mention, require_qualifier=False):
    policy = registry.policy.get('learning', {})
    scope = metadata.issuer or mention.organization_scope
    if not scope or normalize(scope) != normalize(policy.get('organization_scope')):
        return None
    if mention.organization_scope and normalize(mention.organization_scope) != normalize(scope):
        return None
    matches = []
    sign_number = normalize(getattr(metadata, 'sign_number', '') or getattr(metadata, 'document_id', '') or '')
    for form in _canonical_lookup_forms(raw):
        rules = list(registry._learned_aliases.get(form, []))
        if not rules:
            continue
        form_matches = []
        for rule in rules:
            if rule.get('document_context'):
                rule_sign = normalize(rule['document_context'].get('sign_number', ''))
                if rule_sign and rule_sign != sign_number:
                    continue
            if require_qualifier and not rule.get('qualifier'):
                continue
            if rule.get('qualifier') and normalize(rule['qualifier']) != normalize(mention.qualifier):
                continue
            if rule.get('sections'):
                allowed = set(rule['sections'])
                # A validated article expansion retains the originating Nơi nhận
                # evidence and its reference chain alongside the referenced body.
                references = {normalize(ref) for ref in mention.references}
                if 'noi_nhan' in allowed and any(
                        e.section == 'noi_nhan' and normalize(e.raw) in references for e in mention.evidence):
                    allowed.add('body_reference')
                if any(e.section not in allowed for e in mention.evidence):
                    continue
            form_matches.append(rule)
        if form_matches:
            matches = form_matches
            break
    if not matches:
        return None
    doc_matches = [r for r in matches if r.get('document_context') and r['document_context'].get('sign_number')]
    if len(doc_matches) == 1:
        matches = doc_matches
    elif len(matches) > 1:
        verified = [r for r in matches if r.get('verification_status') == 'verified']
        if len(verified) == 1:
            matches = verified
        elif verified:
            agreed = [tuple(sorted(m.recipient_id for m in members))
                      for members, reason in (bind_targets(r, registry) for r in verified) if not reason]
            if len(agreed) == len(verified) and len(set(agreed)) == 1:
                matches = [verified[0]]
    if len(matches) != 1:
        return {'verification_status': 'conflicting', 'pending_reason': 'ambiguous_learned_alias'}
    rule = matches[0]
    members, reason = bind_targets(rule, registry)
    if reason:
        return {'verification_status': 'pending', 'pending_reason': reason}
    return {'verification_status': 'verified', 'member_ids': [r.recipient_id for r in members],
            'has_doc_context': bool(rule.get('document_context') and rule['document_context'].get('sign_number')),
            'source_rows': rule.get('source_rows', []), 'source': policy.get('source')}


def get_review_candidate(registry, raw, metadata, mention):
    """Retrieve provisional review suggestion without adding to verified result."""
    policy = registry.policy.get('learning', {})
    scope = metadata.issuer or mention.organization_scope
    if not scope or normalize(scope) != normalize(policy.get('organization_scope')):
        return None
    sign_number = normalize(getattr(metadata, 'sign_number', '') or getattr(metadata, 'document_id', '') or '')
    rules = getattr(registry, '_review_candidates', {}).get(normalize(raw), [])
    matches = []
    for rule in rules:
        if rule.get('document_context'):
            rule_sign = normalize(rule['document_context'].get('sign_number', ''))
            if rule_sign and rule_sign != sign_number:
                continue
        if rule.get('qualifier') and normalize(rule['qualifier']) != normalize(mention.qualifier):
            continue
        matches.append(rule)
    if not matches:
        return None
    doc_matches = [r for r in matches if r.get('document_context') and r['document_context'].get('sign_number')]
    rule = doc_matches[0] if len(doc_matches) == 1 else matches[0]
    members, _ = bind_targets(rule, registry)
    return {
        'verification_status': 'review_required',
        'rule': rule,
        'members': members,
        'review_reasons': rule.get('review_reasons', ['source_marked_prediction'])
    }
