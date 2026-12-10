"""Compact, hand-editable layout for a tenant's recipient_learning policy.

`format_policy` drops audit-only noise, pins every target to the smallest spec that still binds
to the exact same current recipient, sorts rules by alias, and refuses to produce a file whose
meaning differs from the input (same alias/qualifier/sections/document -> same recipient ids).
"""
from collections import Counter
import copy
import json

from .learning import bind_targets, index_learning, _bind_target_list
from .registry import normalize

DOC_POINTER = 'docs/recipient-learning-rules.md'
DEFAULT_SECTIONS = ['kinh_gui', 'noi_nhan', 'luu']
DEFAULT_REVIEW_STATUS = 'review_required'
DEFAULT_REVIEW_REASONS = ['source_marked_prediction']
SECTION_ORDER = ['kinh_gui', 'noi_nhan', 'body_reference', 'luu']
# Provenance / audit data nothing reads at resolution time.
AUDIT_RULE_KEYS = {'source_rows', 'source_key', 'exact_raw', 'supersedes_previous',
                   'verified_by', 'evidence', 'document'}
AUDIT_REVIEW_KEYS = AUDIT_RULE_KEYS | {'native_group'}
AUDIT_ROUTE_KEYS = {'verified_by', 'evidence', 'verified_on'}
ONE_LINE_LIMIT = 150


def registry_with_policy(registry, policy):
    clone = copy.copy(registry)
    clone.policy = {**registry.policy, 'learning': policy}
    index_learning(clone)
    return clone


def compact_target(target, registry):
    """Smallest spec (name + code, then sphere/type/role only if needed) binding to the same member."""
    members, reason = _bind_target_list([target], registry)
    if reason or len(members) != 1:
        raise ValueError(f'target {target!r} does not bind to exactly one recipient ({reason or len(members)})')
    member = members[0]
    spec = {'name': member.name}
    if member.code:
        spec['code'] = member.code
    steps = [dict(spec)]
    for key, value in (('sphere', member.sphere), ('recipient_type', member.recipient_type), ('role', member.role)):
        if value:
            spec[key] = value
            steps.append(dict(spec))
    for candidate in steps:
        found, _ = _bind_target_list([candidate], registry)
        if len(found) == 1 and found[0].recipient_id == member.recipient_id:
            return candidate
    raise ValueError(f'cannot pin target {target!r} to {member.recipient_id}')


def _sections(rule):
    sections = rule.get('sections')
    if sections is None:
        raise ValueError(f'rule {rule.get("raw_alias")!r} has no sections and the file has no default_sections')
    if set(sections) == set(DEFAULT_SECTIONS):
        return None
    return sorted(set(sections), key=lambda s: (SECTION_ORDER.index(s) if s in SECTION_ORDER else 99, s))


def compact_rule(rule, registry):
    out = {'raw_alias': rule['raw_alias']}
    if rule.get('qualifier'):
        out['qualifier'] = rule['qualifier']
    sections = _sections(rule)
    if sections is not None:
        out['sections'] = sections
    if rule.get('document_context'):
        out['document_context'] = rule['document_context']
    if rule.get('verification_status', 'verified') != 'verified':
        out['verification_status'] = rule['verification_status']
    handled = {'raw_alias', 'qualifier', 'sections', 'document_context', 'verification_status',
               'group_ref', 'targets'}
    for key, value in rule.items():
        if key not in handled and key not in AUDIT_RULE_KEYS:
            out[key] = value
    if rule.get('group_ref'):
        out['group_ref'] = rule['group_ref']
    elif rule.get('targets'):
        out['targets'] = [compact_target(t, registry) for t in rule['targets']]
    elif rule.get('verification_status', 'verified') == 'verified':
        raise ValueError(f'verified rule {rule["raw_alias"]!r} has no targets')
    return out


def _rule_sort_key(rule):
    doc = rule.get('document_context') or {}
    return (normalize(rule['raw_alias']), normalize(rule.get('qualifier')),
            normalize(doc.get('sign_number')), tuple(rule.get('sections', ())))


def semantic_signature(policy, registry):
    """Multiset of (alias, qualifier, sections, document, status, bound recipient ids)."""
    bound = registry_with_policy(registry, policy)
    signature = Counter()
    for rule in policy['rules']:
        members, reason = bind_targets(rule, bound)
        doc = rule.get('document_context') or {}
        signature[(normalize(rule['raw_alias']), normalize(rule.get('qualifier')),
                   tuple(sorted(rule.get('sections') or ())), normalize(doc.get('sign_number')),
                   rule.get('verification_status'), reason,
                   tuple(sorted(m.recipient_id for m in members)))] += 1
    return signature


def compact_policy(policy, registry):
    bound = registry_with_policy(registry, policy)
    out = {'version': 1, '_doc': DOC_POINTER, 'organization_scope': policy['organization_scope'],
           'default_sections': list(DEFAULT_SECTIONS)}
    routes = []
    for route in policy.get('target_routes', []):
        # A route maps the *name used in rules* to a unit: its name need not equal the directory name.
        item = {k: v for k, v in route.items() if k not in AUDIT_ROUTE_KEYS}
        if item.get('verification_status') == 'verified':
            del item['verification_status']
        routes.append(item)
    if routes:
        out['target_routes'] = routes
    groups = {}
    for gid, group in sorted(policy.get('groups', {}).items()):
        if group.get('kind') == 'targets':
            groups[gid] = {'kind': 'targets', 'targets': [compact_target(t, bound) for t in group['targets']]}
        else:
            groups[gid] = group
    if groups:
        out['groups'] = groups
    rules = [compact_rule(r, bound) for r in policy['rules']]
    out['rules'] = sorted(rules, key=_rule_sort_key)
    return out


def _j(value):
    return json.dumps(value, ensure_ascii=False)


def _dump_object(obj, indent):
    """One line when short, otherwise one field per line and one target per line."""
    one_line = _j(obj)
    pad = ' ' * indent
    if len(one_line) <= ONE_LINE_LIMIT:
        return pad + one_line
    lines = [pad + '{']
    items = list(obj.items())
    for i, (key, value) in enumerate(items):
        comma = ',' if i < len(items) - 1 else ''
        if key == 'targets' and isinstance(value, list) and len(value) > 1:
            lines.append(f'{pad}  "targets": [')
            lines.extend(f'{pad}    {_j(t)}{"," if n < len(value) - 1 else ""}' for n, t in enumerate(value))
            lines.append(f'{pad}  ]{comma}')
        else:
            lines.append(f'{pad}  {_j(key)}: {_j(value)}{comma}')
    lines.append(pad + '}')
    return '\n'.join(lines)


def dump_policy(policy):
    lines = ['{']
    head = [k for k in policy if k not in ('target_routes', 'groups', 'rules')]
    for key in head:
        lines.append(f'  {_j(key)}: {_j(policy[key])},')
    if policy.get('target_routes'):
        lines.append('  "target_routes": [')
        routes = policy['target_routes']
        lines.extend(f'    {_j(r)}{"," if i < len(routes) - 1 else ""}' for i, r in enumerate(routes))
        lines.append('  ],')
    if policy.get('groups'):
        lines.append('  "groups": {')
        items = list(policy['groups'].items())
        for i, (gid, group) in enumerate(items):
            body = _dump_object(group, 4).lstrip()
            lines.append(f'    {_j(gid)}: {body}{"," if i < len(items) - 1 else ""}')
        lines.append('  },')
    lines.append('  "rules": [')
    rules = policy['rules']
    for i, rule in enumerate(rules):
        lines.append(_dump_object(rule, 4) + ('' if i == len(rules) - 1 else ','))
    lines.append('  ]')
    lines.append('}')
    return '\n'.join(lines) + '\n'


def format_policy(policy, registry):
    """Return (text, compact_policy). Raises ValueError if the compact form changes any binding."""
    compact = compact_policy(policy, registry)
    from .learning import normalize_learning_policy
    expanded = normalize_learning_policy(copy.deepcopy(compact))
    before, after = semantic_signature(policy, registry), semantic_signature(expanded, registry)
    if before != after:
        diff = (before - after) + (after - before)
        raise ValueError(f'compact form changes {sum(diff.values())} rule bindings, e.g. {next(iter(diff))}')
    return dump_policy(compact), compact


def compact_review_rule(rule, registry):
    out = {'raw_alias': rule['raw_alias']}
    if rule.get('qualifier'):
        out['qualifier'] = rule['qualifier']
    if rule.get('sections'):
        out['sections'] = sorted(
            set(rule['sections']),
            key=lambda s: (SECTION_ORDER.index(s) if s in SECTION_ORDER else 99, s),
        )
    if rule.get('document_context'):
        out['document_context'] = rule['document_context']
    status = rule.get('verification_status', DEFAULT_REVIEW_STATUS)
    if status != DEFAULT_REVIEW_STATUS:
        out['verification_status'] = status
    reasons = sorted(set(rule.get('review_reasons') or DEFAULT_REVIEW_REASONS))
    if reasons != DEFAULT_REVIEW_REASONS:
        out['review_reasons'] = reasons
    handled = {'raw_alias', 'qualifier', 'sections', 'document_context',
               'verification_status', 'review_reasons', 'targets'}
    for key, value in rule.items():
        if key not in handled and key not in AUDIT_REVIEW_KEYS:
            out[key] = value
    if rule.get('targets'):
        if status in ('verified', 'review_required'):
            out['targets'] = [compact_target(t, registry) for t in rule['targets']]
        else:
            out['targets'] = list(rule['targets'])
    return out


def review_signature(policy, registry):
    signature = Counter()
    for rule in policy['rules']:
        members, reason = bind_targets(rule, registry)
        doc = rule.get('document_context') or {}
        reasons = tuple(sorted(set(rule.get('review_reasons') or ())))
        signature[(normalize(rule['raw_alias']), normalize(rule.get('qualifier')),
                   tuple(sorted(rule.get('sections') or ())), normalize(doc.get('sign_number')),
                   rule.get('verification_status'), reasons, reason,
                   tuple(sorted(m.recipient_id for m in members)))] += 1
    return signature


def compact_review_policy(policy, registry):
    out = {
        'version': 1,
        '_doc': DOC_POINTER,
        'organization_scope': policy['organization_scope'],
        'default_verification_status': DEFAULT_REVIEW_STATUS,
        'default_review_reasons': list(DEFAULT_REVIEW_REASONS),
    }
    rules = [compact_review_rule(r, registry) for r in policy['rules']]
    out['rules'] = sorted(rules, key=_rule_sort_key)
    return out


def format_review_candidates(policy, registry):
    """Return (text, compact_review_policy). Raises ValueError if compaction alters any binding."""
    compact = compact_review_policy(policy, registry)
    from .learning import normalize_review_candidates
    expanded = normalize_review_candidates(copy.deepcopy(compact))
    before, after = review_signature(policy, registry), review_signature(expanded, registry)
    if before != after:
        diff = (before - after) + (after - before)
        raise ValueError(f'compact review form changes {sum(diff.values())} bindings, e.g. {next(iter(diff))}')
    return dump_policy(compact), compact
