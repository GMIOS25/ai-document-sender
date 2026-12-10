"""Resolve only identities supported by text, verified policies and current directory."""
import re
import unicodedata
from time import perf_counter
from .contracts import Extraction, GroupSelection, OutgoingResult, Unresolved, Excluded
from .registry import normalize, words, department_context
from .publication import apply_publication_policy, explicit_service_center
from .recipient_groups import (
    _all_party_commune_units,
    _match_party_communes,
    conflicting_group_scope,
    local_commune_list,
    native_group,
)


VERSION = "recipient-reviewed-sheet-aliases-v6"
STRICT_ENTITY_QUALIFIERS = {
    "dang uy xa phuong",
    "dang uy xa",
    "dang uy phuong",
    "ubnd xa phuong",
    "ubnd xa",
    "ubnd phuong",
    "bo",
    "phong",
    "van phong",
}
_VAGUE_COMMUNE_RELATED_RE = re.compile(
    r"^(?:(?:chủ\s+tịch\s+)?(?:ubnd|ủy\s+ban\s+nhân\s+dân)|(?:bí\s+thư\s+)?đảng\s+ủy)\s+"
    r"(?:các\s+)?(?:xã\s*,?\s*phường|phường\s*,?\s*xã|xã|phường)\s+(?:có\s+)?liên\s+quan$",
    re.I,
)
_EXPLICIT_LIST_DEFERRED_RE = re.compile(
    r"\(\s*(?:có\s+)?(?:danh\s+sách|phụ\s+lục)\s+(?:gửi\s+)?kèm\s+theo\s*\)|"
    r"\b(?:theo\s+danh\s+sách|theo\s+phụ\s+lục)\b",
    re.I,
)
VPUB_DEPARTMENT_HEADS = {
    "KTTH": "phuongld@vpub.gialai.gov.vn",
    "NNMT": "canhvv@vpub.gialai.gov.vn",
    "XDCT": "dungncq@vpub.gialai.gov.vn",
    "NC": "oanhh@vpub.gialai.gov.vn",
    "KGVX": "danhnh@vpub.gialai.gov.vn",
    "PVHCC": "linhld@vpub.gialai.gov.vn",
}
BTCD_STAFF_EMAILS = (
    "canhvm@vpub.gialai.gov.vn",
    "thinhrcy@vpub.gialai.gov.vn",
    "longnt@vpub.gialai.gov.vn",
    "vinhpv@vpub.gialai.gov.vn",
    "songn@vpub.gialai.gov.vn",
    "trinhnn@vpub.gialai.gov.vn",
)
BTCD_UNIT_CODE = "H21.21.01"
SO_NGOAI_VU_CODE = "H21.26"
FOREIGN_SIGNAL_RE = re.compile(
    r"AUSTRALIA|Hàn Quốc|Đại Hàn Dân Quốc|Cộng hòa Pháp|Trung Quốc|Cộng hòa Nhân dân Trung Hoa|"
    r"Bồ Đào Nha|Campuchia|CHDCND\s+Lào|Cộng hòa Dân chủ Nhân dân Lào|Hoa Kỳ|Nhật Bản|"
    r"Singapore|Ấn Độ|Liên bang Đức|Malaysia|Úc\s+tại\s+Việt\s+Nam|Vương quốc|"
    r"Tỉnh trưởng\s+tỉnh|Ủy ban Chính quyền\s+tỉnh|Ngài\s+[A-ZĐ]|"
    r"Đại sứ(?:\s+Đặc mệnh|\s+đặc mệnh|\s+quán)?|Tổng\s+Lãnh\s+sự|Lãnh\s+sự\s+quán|"
    r"Yours\s+sincerely|Dear\s+(?:Mr|Ms|Mrs|Dr|Prof|Sir|Madam|Excellency)|"
    r"Kwon\s+Hee|Charles\s+Darwin|Darwin|Sydney|AgTech|HanaTour|Tevassur|ĐSQ\s+|Thân\s+gửi\s*[:：]",
    re.I,
)
COOPERATION_SIGNAL_RE = re.compile(
    r"ĐSQ|Đại sứ quán|Tổng Lãnh sự|Cộng hòa Pháp|HanaTour",
    re.I,
)
VPUB_INTERNAL_ROOM_EXPAND = {"nnmt": "NNMT", "xdct": "XDCT", "ktth": "KTTH", "kgvx": "KGVX", "nc": "NC"}
VPUB_ROOM_HEAD_ALIASES = {"hc tc": "HCTC", "hctc": "HCTC", "tchc": "HCTC", "hcqt": "HCTC", "qt tv": "QTTV", "qttv": "QTTV"}
# Explicit DFS parent->child expansion applies ONLY to these two VPUB leadership nodes.
LEADERSHIP_PARENT_MAP = {
    "internal_269": "internal_269",
    "internal_8969": "internal_269",
    "internal_286": "internal_286",
    "internal_8978": "internal_286",
}


def _expand_leadership_parents(candidates, registry):
    if not any(r.recipient_id in LEADERSHIP_PARENT_MAP for r in candidates):
        return None
    expanded = []
    for r in candidates:
        dept_id = LEADERSHIP_PARENT_MAP.get(r.recipient_id)
        if not dept_id:
            expanded.append(r)
            continue
        member_ids = getattr(registry, "recipient_expansions", {}).get(dept_id, [])
        children = [registry.by_id[mid] for mid in member_ids if mid in registry.by_id]
        if not children:
            dept = registry.by_id.get(dept_id)
            if dept is not None:
                children = [
                    item for item in registry.by_id.values()
                    if item.recipient_type == "INTERNAL_PERSON" and normalize(item.parent_name) == normalize(dept.name)
                ]
        if children:
            expanded.extend(children)
        elif r.recipient_type != "INTERNAL_GROUP":
            expanded.append(r)
    return expanded


def _apply_ct_policy(mention, candidates, registry, ct_count, has_qualified_so_ct):
    if normalize(mention.raw) != "ct":
        return candidates
    if normalize(mention.qualifier) == "so":
        dept_only = [r for r in candidates if r.recipient_type != "INTERNAL_PERSON"]
        return dept_only or candidates
    if mention.qualifier:
        return candidates
    if ct_count <= 1:
        people_only = [r for r in candidates if r.recipient_type == "INTERNAL_PERSON"]
        return people_only or candidates
    if not has_qualified_so_ct:
        merged = {r.recipient_id: r for r in candidates}
        for unit in registry.exact_code("H21.05"):
            if unit.sphere == "int_province_comm":
                merged.setdefault(unit.recipient_id, unit)
        return list(merged.values())
    return candidates


_PURPOSE_SUFFIX_RE = re.compile(
    r"\s*\((?:để\s+)?(?:b/c|báo\s+cáo|thay\s+(?:b/c|báo\s+cáo)|biết|thực\s+hiện|phối\s+hợp|p/h|t/h|tham\s+khảo)\)\s*$",
    re.I,
)


def expand_lexical(raw):
    raw = unicodedata.normalize("NFC", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    raw = re.sub(r"^(?:Đ\s*/\s*c\.?|Đồng\s+chí|Ông|Bà)\s+", "", raw, flags=re.I)
    raw = _PURPOSE_SUFFIX_RE.sub("", raw)
    raw = re.sub(r"\bDA\b", "dự án", raw)
    raw = re.sub(r"Ủy\s+ban\s+nhân\s+dân", "UBND", raw, flags=re.I)
    expansions = [
        (r"^PCT\s*(?:TTr|TT|Thường\s+trực)\b\.?", "Phó Chủ tịch Thường trực UBND tỉnh"),
        (r"^PCT\b\.?", "Phó Chủ tịch UBND tỉnh"), (r"^CT\s+UBND\s+tỉnh\b", "Chủ tịch UBND tỉnh"),
        (r"^CVP\b", "Chánh Văn phòng UBND tỉnh"), (r"^PCVP\b", "Phó Chánh Văn phòng"),
        (r"\bCty\b", "Công ty"),
        (r"\b(?:CTCP|Công\s+ty\s+CP)\b", "Công ty Cổ phần"),
        (r"\bBQLDA\b", "Ban QLDA"),
        (r"\bBan\s+QL\b", "Ban Quản lý"),
        (r"\bBQL\b", "Ban Quản lý"),
        (r"\bQLKKT\b", "Quản lý Khu kinh tế"),
        (r"\bBCH\s*QS\b", "Bộ Chỉ huy Quân sự"),
        (r"\bBĐBP\b", "Bộ đội Biên phòng"),
        (r"\bTAND\b", "Tòa án nhân dân"),
        (r"\bBVĐK\b", "Bệnh viện Đa khoa"),
        (r"\bQLTT\b", "Quản lý thị trường"),
        (r"CTGT\s*&\s*DD", "công trình Giao thông và Dân dụng"),
        (r"\bGT\s*&\s*DD\b", "Giao thông và Dân dụng"),
        (r"\bNN\s*&\s*PTNT\b", "Nông nghiệp và Phát triển nông thôn"),
        (r"\bPTNT\b", "Phát triển nông thôn"),
        (r"\bCTTL\b", "công trình thủy lợi"),
        (r"\bĐĐBQH\b", "Đoàn ĐBQH"),
        (r"\bĐoàn\s+đại\s+biểu\s+Quốc\s+hội\b", "Đoàn ĐBQH"),
        (r"\bHội\s+đồng\s+nhân\s+dân\b", "HĐND"),
        (r"\bTỉnh\s+đoàn\s+TNCS\s*HCM\b", "Tỉnh đoàn"),
        (r"\bTW\b", "Trung ương"),
        (r"^VP\s+", "Văn phòng "),
        (r"\bMTTQ\s*VN\b", "Mặt trận Tổ quốc Việt Nam"),
        (r"\bKST\s*-\s*CT\b", "Ký sinh trùng - Côn trùng"),
        (r"\bKH\s+KTNN\b", "Khoa học Kỹ thuật Nông nghiệp"),
        (r"\bKHXH\b", "Khoa học xã hội"),
        (r"^Sở\s+KH\s*[&,. -]*\s*CN\b", "Sở Khoa học và Công nghệ"),
        (r"^Sở\s+VH\s*[,.-]?\s*TT\s*[&,. -]*\s*DL\b", "Sở Văn hóa Thể thao và Du lịch"),
        (r"^Sở\s+VHTTDL\b", "Sở Văn hóa Thể thao và Du lịch"),
        (r"^Sở\s+NN\s*[&,. -]*\s*MT\b", "Sở Nông nghiệp và Môi trường"),
        (r"^Sở\s+NNMT\b", "Sở Nông nghiệp và Môi trường"), (r"^Sở\s+XD\b", "Sở Xây dựng"),
        (r"^Sở\s+GD\s*[&,. -]*\s*ĐT\b", "Sở Giáo dục và Đào tạo"),
        (r"ĐC\s*&\s*KS", "Địa chất và Khoáng sản"),
        (r"\bTP\.?\s*H(?:ồ\s*Chí\s*Minh|CM)\b", "Thành phố Hồ Chí Minh"),
        (r"\bTP\.?\s*Hà\s*Nội\b", "Thành phố Hà Nội"),
        (r"\bTP\.?\s*Đà\s*Nẵng\b", "Thành phố Đà Nẵng"),
        (r"\bTP\.?\s*Cần\s*Thơ\b", "Thành phố Cần Thơ"),
        (r"\bTP\.?\s*Hải\s*Phòng\b", "Thành phố Hải Phòng"),
    ]
    for pattern, full in expansions:
        raw = re.sub(pattern, full, raw, flags=re.I)
    raw = re.sub(r"\s+", " ", raw)
    # PCT UBND tỉnh must not produce duplicated jurisdiction text.
    return re.sub(r"(UBND tỉnh)\s+UBND tỉnh", r"\1", raw, flags=re.I).strip(" ;:-")


BTCD_SELECTORS = {
    "btcd", "ban tiep cong dan", "ban tiep cong dan tinh", "ban tiep cong dan tinh gia lai",
    "ban tcd", "ban tcd tinh", "hsvv td", "hsvv vinh", "long hsvv td",
}


def _btcd_policy_candidates(raw, metadata, registry):
    if getattr(registry, "tenant_id", None) != "vpub":
        return None
    cleaned = re.sub(r"\s+", " ", re.sub(r"[,.;/]+", " ", normalize(raw))).strip()
    if cleaned not in BTCD_SELECTORS:
        return None
    if re.search(r"/UBND-TD\b", metadata.sign_number or "", re.I):
        staff = []
        for email in BTCD_STAFF_EMAILS:
            matches = [r for r in registry.exact_code(email) if r.sphere == "internal" and r.recipient_type == "INTERNAL_PERSON"]
            if len(matches) == 1:
                staff.append(matches[0])
        return staff, "vpub_btcd_td_staff"
    if cleaned in {"btcd", "ban tiep cong dan", "ban tiep cong dan tinh", "ban tiep cong dan tinh gia lai", "ban tcd", "ban tcd tinh"}:
        units = [r for r in registry.exact_code(BTCD_UNIT_CODE) if r.sphere == "int_province_comm"]
        if units:
            out = list(units)
            for email in ("canhvm@vpub.gialai.gov.vn", "thinhrcy@vpub.gialai.gov.vn"):
                matches = [r for r in registry.exact_code(email) if r.sphere == "internal" and r.recipient_type == "INTERNAL_PERSON"]
                if len(matches) == 1:
                    out.append(matches[0])
            return out, "vpub_btcd_unit"
    return None


def _signed_by(extraction, full_name):
    pattern = re.compile(r"\b" + r"\s+".join(re.escape(part) for part in full_name.split()) + r"\b", re.I)
    for page in extraction.pages or []:
        text = unicodedata.normalize("NFC", page.get("text", ""))
        if not text:
            continue
        if pattern.search(text[-1000:]) and not re.search(r"\b(?:KT|TL|TUQ)\.\s*CHỦ\s*TỊCH", text[-1000:], re.I):
            return True
    return False


def _add_internal_by_email(chosen, registry, email, method):
    matches = [r for r in registry.exact_code(email) if r.sphere == "internal" and r.recipient_type == "INTERNAL_PERSON"]
    if len(matches) == 1 and matches[0].recipient_id not in chosen:
        chosen[matches[0].recipient_id] = matches[0].model_copy(update={"match_method": method}, deep=True)


def _add_unit_by_code(chosen, registry, code, sphere, method):
    matches = [r for r in registry.exact_code(code) if r.sphere == sphere]
    if len(matches) == 1 and matches[0].recipient_id not in chosen:
        chosen[matches[0].recipient_id] = matches[0].model_copy(update={"match_method": method}, deep=True)


async def _try_decompose_mention(mention, raw, registry, metadata, extraction, job_id, input_sha256):
    from .mentions import _split_recipient

    page = mention.evidence[0].page if mention.evidence else 1
    section = mention.evidence[0].section if mention.evidence else "noi_nhan"
    scope = mention.organization_scope or metadata.issuer
    parts = _split_recipient(raw, page, section, scope)
    if not parts:
        return None
    if (
        len(parts) == 1
        and normalize(parts[0].raw) == normalize(raw)
        and normalize(parts[0].qualifier) == normalize(mention.qualifier)
    ):
        return None
    for part in parts:
        if mention.evidence:
            part.evidence = [e.model_copy(deep=True) for e in mention.evidence]
        if mention.references:
            part.references = list(dict.fromkeys(list(mention.references) + list(part.references)))
    sub_res = await resolve_mentions(
        Extraction(status="complete", mentions=parts, pages=[], audit=extraction.audit),
        registry,
        metadata,
        job_id,
        input_sha256,
        provider=None,
        _allow_decompose=False,
        _subcall=True,
    )
    if sub_res.unresolved or not (sub_res.people or sub_res.units):
        return None
    merged = {r.recipient_id: r for r in (sub_res.people + sub_res.units)}
    return list(merged.values())


async def resolve_mentions(extraction, registry, metadata, job_id, input_sha256, provider=None, *, _allow_decompose=True, _subcall=False):
    started = perf_counter()
    department, department_source = department_context(metadata)
    metadata = metadata.model_copy(update={"department_code": department})
    result = OutgoingResult(job_id=job_id,document_id=metadata.document_id,input_sha256=input_sha256,
        registry_version=registry.registry_version, alias_policy_version=registry.alias_policy_version,
        resolution_as_of=registry.resolution_as_of, extraction_status=extraction.status,
        mentions=extraction.mentions, review_reasons=list(extraction.review_reasons),
        audit={"extraction":extraction.audit,"resolution_context":{"department_code":department,"department_source":department_source}})
    chosen, group_selections, group_dependencies = {}, {}, {}
    extraction_llm_gated = bool((extraction.audit or {}).get("llm_gated"))
    llm_gate_skipped_choose = 0
    ct_mentions = [m for m in extraction.mentions if normalize(m.raw) == "ct"]
    ct_count = len(ct_mentions)
    has_qualified_so_ct = any(normalize(m.qualifier) == "so" for m in ct_mentions) or any(
        normalize(m.raw) in {"so ct", "so cong thuong"} for m in extraction.mentions
    )
    for mention in extraction.mentions:
        raw = unicodedata.normalize("NFC", mention.raw).strip(" ;:-")
        combined = raw
        if mention.qualifier and not normalize(raw).startswith(normalize(mention.qualifier)):
            combined = mention.qualifier + " " + raw
        is_gl_context = bool("gia lai" in normalize(metadata.issuer) if metadata.issuer else getattr(registry, "tenant_id", "") == "vpub")
        from .learning import learned_alias
        allow_bare_fallback = normalize(mention.qualifier) not in STRICT_ENTITY_QUALIFIERS
        if combined != raw:
            learned = (
                learned_alias(registry, combined, metadata, mention)
                or learned_alias(registry, raw, metadata, mention, require_qualifier=True)
            )
            pending = learned or registry.alias(combined, metadata)
            if pending is None and allow_bare_fallback and not (
                is_gl_context and (registry.local_unit_name(combined, metadata.issuer or "Gia Lai") or registry.exact_name(combined))
            ):
                learned = learned_alias(registry, raw, metadata, mention)
                pending = learned or registry.alias(raw, metadata)
        else:
            learned = learned_alias(registry, raw, metadata, mention)
            pending = learned or registry.alias(raw, metadata)
        stripped_raw = _PURPOSE_SUFFIX_RE.sub("", raw).strip(" ;:-")
        stripped_combined = _PURPOSE_SUFFIX_RE.sub("", combined).strip(" ;:-")
        if pending is None and (stripped_raw != raw or stripped_combined != combined):
            if stripped_combined != stripped_raw:
                learned = (
                    learned_alias(registry, stripped_combined, metadata, mention)
                    or learned_alias(registry, stripped_raw, metadata, mention, require_qualifier=True)
                )
                pending = learned or registry.alias(stripped_combined, metadata)
                if pending is None and allow_bare_fallback and not (
                    is_gl_context and (registry.local_unit_name(stripped_combined, metadata.issuer or "Gia Lai") or registry.exact_name(stripped_combined))
                ):
                    learned = learned_alias(registry, stripped_raw, metadata, mention)
                    pending = learned or registry.alias(stripped_raw, metadata)
            else:
                learned = learned_alias(registry, stripped_raw, metadata, mention)
                pending = learned or registry.alias(stripped_raw, metadata)
        if pending is None:
            # Jurisdiction suffixes do not make an unverified portfolio alias safe.
            prefix = re.match(r"^(PVPQT|PVPVX|PCVP\s*XD)\b", combined, re.I)
            if prefix:
                pending = registry.alias(prefix.group(1),metadata)
        query = pending.get("canonical_role") or pending.get("canonical_name") or combined if pending else combined
        query = expand_lexical(query)
        node_candidates = registry.internal_node_candidates(query)
        candidates, reason, method = [], None, ""
        recipient_scope = any(e.section in {"kinh_gui", "noi_nhan", "body_reference"} for e in mention.evidence)
        # An explicit geographic list or verified selectable group takes
        # precedence over whole-phrase aliases learned from older snapshots.
        geography = (local_commune_list(raw, registry) if recipient_scope and mention.kind != "reference" and
                     is_gl_context else None)
        group = ((native_group(combined, registry) or native_group(stripped_combined, registry))
                 if recipient_scope and mention.kind in {"group", "unit", "unknown"} and geography is None and
                 is_gl_context else None)
        service_center = explicit_service_center(mention, registry)
        btcd_policy = _btcd_policy_candidates(raw, metadata, registry) if mention.kind != "reference" else None
        if not mention.evidence:
            reason = "unreadable_region"
        elif (group is not None or geography is not None) and conflicting_group_scope(mention, combined, extraction):
            reason = "conflicting_group_scope"
        elif geography is not None:
            candidates, method = geography, "explicit_commune_list"
            if not candidates:
                reason = "commune_list_unverified"
        elif group is not None:
            candidates, selection = group
            method = "verified_native_group"
            if selection and candidates:
                group_dependencies[selection.group_id] = selection.model_dump(mode="json")
                if len(candidates) == len(selection.member_codes):
                    group_selections[selection.group_id] = selection
            elif not candidates:
                reason = "missing_group_membership"
        elif learned and learned.get("has_doc_context") and learned.get("member_ids") and mention.kind != "reference" and learned.get("verification_status") == "verified":
            candidates = [registry.by_id[rid] for rid in learned["member_ids"]]
            method = "verified_sheet_alias"
            result.audit.setdefault("learned_aliases", []).append({
                "mention_id": mention.mention_id, "source_rows": learned.get("source_rows", []),
                "source": learned.get("source")})
        elif btcd_policy is not None:
            candidates, method = btcd_policy
        elif learned and learned.get('member_ids') and mention.kind != 'reference' and learned.get('verification_status') == 'verified':
            candidates = [registry.by_id[rid] for rid in learned['member_ids']]
            method = 'verified_sheet_alias'
            result.audit.setdefault('learned_aliases', []).append({
                'mention_id': mention.mention_id, 'source_rows': learned.get('source_rows', []),
                'source': learned.get('source')})
        elif service_center is not None:
            candidates, method = service_center, "explicit_vpub_service_center"
            if not candidates:
                reason = "publication_policy_identity_unverified"
        elif getattr(registry, "tenant_id", None) == "vpub" and (
            (all(e.section == "luu" for e in mention.evidence) and normalize(raw) in (VPUB_INTERNAL_ROOM_EXPAND.keys() | {"tchc", "hcqt"}))
            or normalize(mention.qualifier) == "phong"
            or re.match(r"^phong\s+(?:nnmt|xdct|ktth|kgvx|nc|hctc|hc tc|tchc|hcqt|qttv|qt tv)$", normalize(raw))
        ):
            room_norm = normalize(re.sub(r"^phòng\s+", "", raw, flags=re.I))
            if room_norm in VPUB_INTERNAL_ROOM_EXPAND:
                dept_nodes = [
                    r for r in registry.internal_node_candidates(VPUB_INTERNAL_ROOM_EXPAND[room_norm])
                    if r.recipient_type == "INTERNAL_DEPT"
                ]
                expanded_room = []
                for dept in dept_nodes:
                    m_ids = getattr(registry, "recipient_expansions", {}).get(dept.recipient_id, [])
                    expanded_room.extend(registry.by_id[mid] for mid in m_ids if mid in registry.by_id)
                if expanded_room:
                    candidates, method = expanded_room, "vpub_internal_room"
                else:
                    reason = "missing_group_membership"
            elif room_norm in VPUB_ROOM_HEAD_ALIASES:
                head_mention = mention.model_copy(
                    update={"raw": VPUB_ROOM_HEAD_ALIASES[room_norm], "qualifier": None, "evidence": [mention.evidence[0].model_copy(update={"section": "luu"})]},
                    deep=True,
                )
                head_learned = learned_alias(registry, VPUB_ROOM_HEAD_ALIASES[room_norm], metadata, head_mention)
                if head_learned and head_learned.get("member_ids"):
                    candidates = [registry.by_id[rid] for rid in head_learned["member_ids"] if rid in registry.by_id]
                    method = "verified_sheet_alias"
                else:
                    reason = "not_in_registry"
            else:
                reason = "not_in_registry"
        elif pending and pending.get("verification_status") != "verified":
            reason = pending.get("pending_reason", "unverified_business_alias")
            conflicting = {}
            for alias in pending.get("conflicting_aliases",[]):
                if alias.get("canonical_role"):
                    matches=registry.exact_role(alias["canonical_role"])
                elif alias.get("recipient_id"):
                    matches=[registry.by_id[alias["recipient_id"]]] if alias["recipient_id"] in registry.by_id else []
                else:
                    matches=[]
                for item in matches:
                    conflicting[item.recipient_id]=item
            candidates=list(conflicting.values())
            if normalize(raw) == "vt" and not any(e.section == "luu" for e in mention.evidence):
                reason = "ambiguous_abbreviation"
        elif pending and pending.get("action") == "exclude":
            result.excluded.append(Excluded(mention_id=mention.mention_id,raw=mention.raw,evidence=mention.evidence,reason=pending.get("reason","archival_reference")))
            continue
        elif all(e.section == "luu" for e in mention.evidence) and not re.fullmatch(r"[A-Za-z]{1,3}\d{1,3}", raw) and not pending:
            reason = "policy_unknown"
        elif normalize(raw) in {"nhu tren", "nhu kinh gui"} or mention.kind == "reference":
            reason = "unsupported_reference"
        elif _VAGUE_COMMUNE_RELATED_RE.match(raw) or _EXPLICIT_LIST_DEFERRED_RE.search(raw):
            reason = "context_dependent_selector"
        elif not node_candidates and (mention.kind == "group" or mention.quantifier in {"all", "plural"} or normalize(raw).startswith(("cac ", "toan bo ", "lanh dao "))):
            members = registry.group_members(combined)
            if members:
                candidates, method = members, "verified_group_membership"
            elif (
                _allow_decompose
                and group is None
                and mention.kind != "reference"
                and mention.qualifier is None
                and not all(e.section == "luu" for e in mention.evidence)
            ):
                decomposed = await _try_decompose_mention(
                    mention, raw, registry, metadata, extraction, job_id, input_sha256
                )
                if decomposed:
                    candidates, method = decomposed, "decomposed_composite"
                else:
                    reason = "missing_group_membership"
            else:
                reason = "missing_group_membership"
        else:
            if pending and pending.get("recipient_id"):
                item = registry.by_id.get(pending["recipient_id"])
                candidates = [item] if item else []
                method = "verified_alias"
            elif node_candidates:
                candidates, method = node_candidates, "exact_internal_node"
            elif re.fullmatch(r"[A-Za-z]{1,3}\d{1,3}", raw):
                candidates = registry.staff_code(raw)
                method = "current_staff_code"
            elif mention.qualifier == "UBND xã/phường":
                scope_name = mention.organization_scope or metadata.issuer or "Gia Lai"
                c_xa = registry.local_unit_name(f"UBND xã {raw}", scope_name) or registry.exact_name(f"UBND xã {raw}")
                c_phuong = registry.local_unit_name(f"UBND phường {raw}", scope_name) or registry.exact_name(f"UBND phường {raw}")
                candidates = list({r.recipient_id: r for r in (c_xa + c_phuong)}.values())
                method = "exact_local_unit"
            elif mention.qualifier in {"Đảng ủy xã/phường", "Đảng ủy xã", "Đảng ủy phường"}:
                scope_name = mention.organization_scope or metadata.issuer or "Gia Lai"
                matched = []
                if mention.qualifier in {"Đảng ủy xã/phường", "Đảng ủy xã"}:
                    matched.extend(
                        registry.local_unit_name(f"Đảng ủy xã {raw}", scope_name)
                        or registry.exact_name(f"Đảng ủy xã {raw}")
                    )
                if mention.qualifier in {"Đảng ủy xã/phường", "Đảng ủy phường"}:
                    matched.extend(
                        registry.local_unit_name(f"Đảng ủy phường {raw}", scope_name)
                        or registry.exact_name(f"Đảng ủy phường {raw}")
                    )
                if not matched:
                    commune_type = (
                        "xa" if mention.qualifier == "Đảng ủy xã"
                        else ("phuong" if mention.qualifier == "Đảng ủy phường" else None)
                    )
                    matched = _match_party_communes(raw, _all_party_commune_units(registry), commune_type)
                candidates = list({r.recipient_id: r for r in matched}.values())
                method = "exact_local_unit"
            else:
                candidates = registry.exact_code(query)
                method = "exact_code"
                if not candidates and is_gl_context:
                    candidates = registry.local_unit_name(query, metadata.issuer or "Gia Lai")
                    if candidates:
                        method = "exact_local_unit"
                if not candidates:
                    candidates = registry.exact_name(query)
                    method = "exact_name"
                if not candidates:
                    candidates = registry.exact_role(query)
                    method = "exact_unique_role"
                if not candidates:
                    candidates = registry.local_unit_name(query, mention.organization_scope or metadata.issuer or "Gia Lai")
                    if candidates:
                        method = "exact_local_unit"
                if not candidates and is_gl_context:
                    prefix_match = re.match(
                        r"^(?:truong|giam doc|chanh|thu truong|chu tich|bi thu dang uy,?\s*chu tich)\s+(.+)$",
                        normalize(query),
                    )
                    if prefix_match:
                        stripped_query = prefix_match.group(1).strip()
                        candidates = registry.local_unit_name(stripped_query, metadata.issuer or "Gia Lai")
                        if not candidates:
                            candidates = registry.exact_name(stripped_query)
                        if candidates:
                            method = "exact_local_unit"
                if not candidates:
                    # Initials after a role prefix must respect that exact role.
                    role, name = None, query
                    for r in registry.by_id.values():
                        if r.role and normalize(query).startswith(normalize(r.role) + " "):
                            role = r.role
                            name = query[len(r.role):].strip(" :,-()")
                            break
                    if not role:
                        suffix=re.match(r"^(.+?)\s*[–—:-]\s*(.+)$",query)
                        if suffix:
                            expanded_role=expand_lexical(suffix.group(2))
                            if registry.exact_role(expanded_role):
                                role,name=expanded_role,suffix.group(1).strip()
                    candidates = registry.initials(name, role)
                    method = "exact_initials"
                    if not candidates and role:
                        candidates = registry.exact_name(name)
                        candidates = [r for r in candidates if normalize(r.role) == normalize(role)]
                        method = "exact_name_with_role"
                    if not candidates and role:
                        candidates=registry.short_name(name,role)
                        method="exact_short_name_with_role"
                if not candidates:
                    # Handle "Ban Quản lý Vườn quốc gia X" and "Parent (Sub)" without failing when Sub is routing-only.
                    if re.match(r"^Ban\s+Quản\s+lý\s+Vườn\s+quốc\s+gia\b", query, re.I):
                        short_vqg = re.sub(r"^Ban\s+Quản\s+lý\s+", "", query, flags=re.I).strip()
                        candidates = registry.local_unit_name(short_vqg, metadata.issuer or "Gia Lai") or registry.exact_name(short_vqg)
                        if candidates:
                            method = "exact_local_unit"
                    m_paren = None if candidates else re.match(r"^(?P<parent>.+?)\s*\((?P<sub>[^)]+)\)\s*$", query)
                    if m_paren:
                        parent_q = expand_lexical(m_paren.group("parent").strip())
                        sub_q = expand_lexical(re.sub(r"^(?:qua|thông\s+qua)\s+", "", m_paren.group("sub").strip(), flags=re.I))
                        p_learned = registry.alias(parent_q, metadata)
                        if p_learned and p_learned.get("verification_status") == "verified" and p_learned.get("canonical_name"):
                            parent_q = expand_lexical(p_learned["canonical_name"])
                        p_cands = (
                            (registry.local_unit_name(parent_q, metadata.issuer or "Gia Lai") if is_gl_context else [])
                            or registry.exact_name(parent_q)
                        )
                        s_cands = []
                        if sub_q and len(sub_q) >= 3:
                            s_cands = (
                                (registry.local_unit_name(sub_q, metadata.issuer or "Gia Lai") if is_gl_context else [])
                                or registry.exact_name(sub_q)
                                or registry.exact_name(f"{sub_q} - {parent_q}")
                            )
                            if not s_cands:
                                sub_learned = learned_alias(registry, sub_q, metadata, mention)
                                if sub_learned and sub_learned.get("member_ids") and sub_learned.get("verification_status") == "verified":
                                    s_cands = [registry.by_id[rid] for rid in sub_learned["member_ids"] if rid in registry.by_id]
                        def _collapse_same_identity(items):
                            if len(items) == 1:
                                return items
                            if len(items) > 1:
                                names = {normalize(c.name) for c in items}
                                spheres = {c.sphere for c in items}
                                types = {c.recipient_type for c in items}
                                if len(names) == 1 and len(spheres) == 1 and len(types) == 1 and types != {"INTERNAL_PERSON"}:
                                    return [min(items, key=lambda c: (len(c.code), c.recipient_id))]
                            return []

                        merged_ps = {}
                        for item in _collapse_same_identity(p_cands) + _collapse_same_identity(s_cands):
                            merged_ps[item.recipient_id] = item
                        if merged_ps:
                            candidates = list(merged_ps.values())
                            method = "parent_and_sub_unit"
            if mention.organization_scope:
                candidates = [r for r in candidates if r.recipient_type != "INTERNAL_PERSON"
                              or normalize(mention.organization_scope) in normalize(r.parent_name + " " + r.name)
                              or (r.sphere == "internal" and normalize(mention.organization_scope) == normalize(metadata.issuer))]
            local_province = "gia lai" in normalize(query) or (
                re.search(r"(?:^| )tinh$", normalize(query)) and is_gl_context)
            def within_jurisdiction(item):
                # A generic "... tỉnh" cannot point at a different provincial directory.
                return (not local_province or item.sphere == "internal" or "gia lai" in normalize(item.name)
                        or item.code.startswith(("H21", "A21", "K21")))
            candidates = [r for r in candidates if within_jurisdiction(r)]

            if len(candidates) > 1 and method != "parent_and_sub_unit":
                names = {normalize(c.name) for c in candidates}
                spheres = {c.sphere for c in candidates}
                types = {c.recipient_type for c in candidates}
                same_identity = len(names) == 1 and len(spheres) == 1 and len(types) == 1
                if same_identity and types != {"INTERNAL_PERSON"} and method != "exact_internal_node":
                    candidates = [candidates[0]]
                elif method == "exact_unique_role" or mention.kind == "role":
                    reason = "ambiguous_role"
                else:
                    reason = "ambiguous_registry_identity"
            if (
                _allow_decompose
                and not candidates
                and (not reason or (reason == "missing_group_membership" and group is None))
                and mention.kind != "reference"
                and mention.qualifier is None
                and not all(e.section == "luu" for e in mention.evidence)
            ):
                decomposed = await _try_decompose_mention(
                    mention, raw, registry, metadata, extraction, job_id, input_sha256
                )
                if decomposed:
                    candidates, method, reason = decomposed, "decomposed_composite", None
            if not candidates and not reason:
                candidates = [
                    r for r in registry.search(query, include_learning=False, local_only=local_province)
                    if within_jurisdiction(r)
                ]
                # Generic role/known portfolio never delegates identity guessing to LLM.
                roleish = mention.kind == "role" or normalize(query).startswith(("chu tich ", "pho chu tich ", "pho chanh ", "chanh van "))
                if roleish:
                    reason = "ambiguous_role" if candidates else "not_in_registry"
                elif provider and candidates and not extraction_llm_gated:
                    try:
                        selected = await provider.choose_candidate(mention, [r.model_dump(mode="json") for r in candidates],
                                                                   metadata.model_dump(mode="json", exclude={"publication"}))
                        if selected and selected in {r.recipient_id for r in candidates}:
                            candidates = [registry.by_id[selected]]
                            method = "constrained_model"
                            if "model_suggestion_requires_review" not in result.review_reasons:
                                result.review_reasons.append("model_suggestion_requires_review")
                        else:
                            reason = "invalid_model_output" if selected else "not_in_registry"
                    except Exception as error:
                        reason = "invalid_model_output" if getattr(error, "code", None) == "invalid_model_output" else "provider_unavailable"
                else:
                    if provider and candidates and extraction_llm_gated:
                        llm_gate_skipped_choose += 1
                    reason = "not_in_registry"
        if not candidates and not reason:
            reason = "not_in_registry"
        if candidates and not reason:
            expanded_leaders = _expand_leadership_parents(candidates, registry)
            if expanded_leaders is not None:
                candidates = expanded_leaders
            elif any(r.recipient_type == "INTERNAL_GROUP" and r.recipient_id not in registry.selectable_groups for r in candidates):
                reason = "missing_group_membership"
        if candidates and not reason:
            candidates = _apply_ct_policy(mention, candidates, registry, ct_count, has_qualified_so_ct)
        if reason:
            result.unresolved.append(Unresolved(mention_id=mention.mention_id,raw=mention.raw,kind=mention.kind,evidence=mention.evidence,reason=reason,candidates=candidates))
            continue
        for candidate in candidates:
            # Clone registry objects; evidence never mutates the pinned snapshot.
            key = candidate.recipient_id
            if key not in chosen:
                chosen[key] = candidate.model_copy(deep=True)
                chosen[key].match_method = method
            recipient = chosen[key]
            recipient.mention_ids.append(mention.mention_id)
            recipient.evidence.extend(mention.evidence)
    has_ubnd_commune = any(
        r.sphere == "int_province_comm" and re.fullmatch(r"H21\.\d+", r.code) and int(r.code.split(".")[1]) >= 100
        for r in chosen.values()
    )
    has_party_commune = any(
        r.sphere == "ext_province_comm" and re.fullmatch(r"A21\.\d+", r.code) and int(r.code.split(".")[1]) >= 21
        for r in chosen.values()
    )
    if result.unresolved and (has_ubnd_commune or has_party_commune):
        remaining_unresolved = []
        for item in result.unresolved:
            raw_clean = unicodedata.normalize("NFC", item.raw).strip(" ;:-")
            is_party = "đảng ủy" in raw_clean.lower()
            if (
                item.reason == "context_dependent_selector"
                and _VAGUE_COMMUNE_RELATED_RE.match(raw_clean)
                and any(e.section == "noi_nhan" for e in item.evidence)
                and ((is_party and has_party_commune) or (not is_party and has_ubnd_commune))
            ):
                result.excluded.append(
                    Excluded(
                        mention_id=item.mention_id,
                        raw=item.raw,
                        evidence=item.evidence,
                        reason="covered_by_explicit_communes",
                    )
                )
            else:
                remaining_unresolved.append(item)
        result.unresolved = remaining_unresolved
    if not _subcall and getattr(registry, "tenant_id", None) == "vpub":
        suffix_match = re.search(r"/UBND-(KTTH|NNMT|XDCT|NC|KGVX|PVHCC)\b", metadata.sign_number or "", re.I)
        if suffix_match:
            _add_internal_by_email(chosen, registry, VPUB_DEPARTMENT_HEADS[suffix_match.group(1).upper()], "vpub_department_head_default")
        all_text = "\n".join(unicodedata.normalize("NFC", p.get("text", "")) for p in (extraction.pages or []))
        has_noi_nhan = (
            any(e.section == "noi_nhan" for m in extraction.mentions for e in m.evidence)
            or bool(re.search(r"N\s*ơ\s*i\s+n\s*h\s*ậ\s*n\s*[:：]", all_text, re.I))
        )
        has_kinh_gui = (
            any(e.section == "kinh_gui" for m in extraction.mentions for e in m.evidence)
            or bool(re.search(r"(?:K\s*í\s*n\s*h|Thân)\s+g\s*[ửở]\s*i\s*[:：]?", all_text, re.I))
        )
        is_foreign_letter = bool(extraction.pages) and not has_noi_nhan and has_kinh_gui and bool(FOREIGN_SIGNAL_RE.search(all_text))
        is_coop_doc = bool(extraction.pages) and has_noi_nhan and bool(COOPERATION_SIGNAL_RE.search(all_text))
        signed_pat = _signed_by(extraction, "Phạm Anh Tuấn")
        if signed_pat and (has_noi_nhan or is_foreign_letter):
            _add_internal_by_email(chosen, registry, "vulh@vpub.gialai.gov.vn", "vpub_chairman_secretary_default")
        if is_foreign_letter:
            _add_unit_by_code(chosen, registry, SO_NGOAI_VU_CODE, "int_province_comm", "vpub_foreign_letter_default")
            _add_internal_by_email(chosen, registry, "hoaitc@vpub.gialai.gov.vn", "vpub_foreign_letter_default")
            _add_internal_by_email(chosen, registry, "hangnt@vpub.gialai.gov.vn", "vpub_foreign_letter_default")
            _add_internal_by_email(chosen, registry, "lichntt@vpub.gialai.gov.vn", "vpub_foreign_letter_default")
            if signed_pat:
                _add_internal_by_email(chosen, registry, "tuanpa@vpub.gialai.gov.vn", "vpub_foreign_letter_default")
            elif _signed_by(extraction, "Nguyễn Hữu Quế"):
                _add_internal_by_email(chosen, registry, "quenh@vpub.gialai.gov.vn", "vpub_foreign_letter_default")
            elif _signed_by(extraction, "Nguyễn Thị Thanh Lịch"):
                _add_internal_by_email(chosen, registry, "lichntt@vpub.gialai.gov.vn", "vpub_foreign_letter_default")
        elif is_coop_doc:
            _add_unit_by_code(chosen, registry, SO_NGOAI_VU_CODE, "int_province_comm", "vpub_cooperation_default")
            if signed_pat:
                _add_internal_by_email(chosen, registry, "tuanpa@vpub.gialai.gov.vn", "vpub_cooperation_default")
    result.people = [r for r in chosen.values() if r.recipient_type == "INTERNAL_PERSON"]
    result.units = [r for r in chosen.values() if r.recipient_type != "INTERNAL_PERSON"]
    if _subcall:
        return result
    unit_codes = {r.code for r in result.units if r.sphere == "int_province_comm" and r.code}
    for g in getattr(registry, "unit_groups", []):
        if (
            g.get("sphere") == "int_province_comm"
            and g.get("complete")
            and g.get("member_codes")
            and g["id"] not in group_selections
            and set(g["member_codes"]) <= unit_codes
        ):
            sel = GroupSelection(
                group_id=str(g["id"]),
                sphere="int_province_comm",
                member_codes=list(g["member_codes"]),
                registry_version=registry.registry_version,
            )
            group_selections[sel.group_id] = sel
            group_dependencies.setdefault(sel.group_id, sel.model_dump(mode="json"))
    people_ids = {r.recipient_id for r in result.people}
    for dept_id, member_ids in getattr(registry, "recipient_expansions", {}).items():
        dept = registry.by_id.get(dept_id)
        if (
            dept is None
            or dept.recipient_type != "INTERNAL_DEPT"
            or len(member_ids) < 2
            or not set(member_ids) <= people_ids
        ):
            continue
        member_codes = [registry.by_id[mid].source_id for mid in member_ids if mid in registry.by_id]
        if (
            len(member_codes) == len(member_ids)
            and len(set(member_codes)) == len(member_ids)
            and dept.source_id not in group_selections
        ):
            group_selections[dept.source_id] = GroupSelection(
                group_id=dept.source_id,
                sphere="internal",
                member_codes=member_codes,
                registry_version=registry.registry_version,
            )
    result.selection_plan = list(group_selections.values())
    if group_dependencies:
        result.audit["group_dependencies"] = list(group_dependencies.values())
    if llm_gate_skipped_choose:
        result.audit["llm_gate_skipped_choose"] = llm_gate_skipped_choose
    apply_publication_policy(result, registry, metadata)
    result.timings_ms["resolution"] = round((perf_counter()-started)*1000,2)
    # Revalidate after filling lists so needs_review invariant is always enforced.
    return OutgoingResult.model_validate(result.model_dump())
