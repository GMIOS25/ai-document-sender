import json
from pathlib import Path
import sqlite3
import pytest

from ai_document_sender.config import Settings
from ai_document_sender.contracts import DocumentMetadata, Extraction
from ai_document_sender.learning_lint import lint_learning_policy
from ai_document_sender.mentions import extract_rule_mentions, make_mention
from ai_document_sender.registry import Registry
from ai_document_sender.resolver import resolve_mentions

ROOT = Path(__file__).resolve().parents[1]


def vpub_settings() -> Settings:
    return Settings(
        lookup_db=ROOT / "resources" / "tenants" / "vpub" / "lookup.db",
        tenants_dir=ROOT / "resources" / "tenants",
        policy_path=ROOT / "resources" / "policies" / "recipient_aliases.v1.json",
        runtime_dir=ROOT / "runtime",
        default_tenant="vpub",
    )


async def _resolve_both_paths(registry, raw_line, section="noi_nhan", kind="unit"):
    meta = DocumentMetadata(document_id="hygiene-test", issuer="UBND tỉnh Gia Lai")
    header = "Kính gửi:" if section == "kinh_gui" else "Nơi nhận:"
    pages = [{"page": 1, "text": f"{header}\n- {raw_line}."}]
    mentions_a, _ = extract_rule_mentions(pages, {"issuer": "UBND tỉnh Gia Lai"})
    res_a = await resolve_mentions(
        Extraction(mentions=mentions_a, pages=pages, status="complete"),
        registry,
        meta,
        "job-a",
        "sha-a",
    )
    mention_b = make_mention(raw_line, kind, 1, section, organization_scope="UBND tỉnh Gia Lai")
    res_b = await resolve_mentions(
        Extraction(mentions=[mention_b], pages=pages, status="complete"),
        registry,
        meta,
        "job-b",
        "sha-b",
    )
    return res_a, res_b


@pytest.mark.asyncio
async def test_party_commune_lists_unseen_and_historic_resolve_without_ubnd_misrouting():
    registry = Registry(vpub_settings())
    registry.tenant_id = "vpub"

    # Exact user-reported future combination (never in recipient_learning.v1.json)
    unseen = "Đảng ủy các xã, phường: Quy Nhơn Đông, Tuy Phước Tây, An Nhơn Đông"
    res_a, res_b = await _resolve_both_paths(registry, unseen, section="noi_nhan", kind="unit")
    for res in (res_a, res_b):
        assert not res.unresolved, f"Unexpected unresolved: {res.unresolved}"
        assert len(res.units) == 3
        assert all(u.code.startswith("A21.") and "Đảng ủy" in u.name for u in res.units)
        assert not any("UBND" in u.name for u in res.units)

    # Historic 13-commune list resolves identically via compositional grammar
    historic = (
        "Đảng ủy các xã, phường: Cát Tiến, Phù Mỹ Đông, Phù Mỹ Bắc, An Hòa, Đề Gi, "
        "Ia Tul, Ia Hiao, Ia Rsai, Uar, Ia Ly, Đăk Song, Ia Dreh và Quy Nhơn Đông"
    )
    h_a, h_b = await _resolve_both_paths(registry, historic, section="noi_nhan", kind="unit")
    for res in (h_a, h_b):
        assert not res.unresolved
        assert len(res.units) == 13
        assert all(u.code.startswith("A21.") and "Đảng ủy" in u.name for u in res.units)

    # UBND counterpart resolves strictly to UBND units
    ubnd_13 = historic.replace("Đảng ủy", "UBND")
    u_a, u_b = await _resolve_both_paths(registry, ubnd_13, section="kinh_gui", kind="unit")
    for res in (u_a, u_b):
        assert not res.unresolved
        assert len(res.units) == 13
        assert all(u.code.startswith("H21.") for u in res.units)


@pytest.mark.asyncio
async def test_party_qualifier_never_falls_back_to_ubnd_alias():
    registry = Registry(vpub_settings())
    registry.tenant_id = "vpub"
    meta = DocumentMetadata(document_id="qual-safe", issuer="UBND tỉnh Gia Lai")

    ok_m = make_mention("Quy Nhơn Đông", "unit", 1, "noi_nhan", qualifier="Đảng ủy xã/phường", organization_scope="UBND tỉnh Gia Lai")
    res_ok = await resolve_mentions(Extraction(mentions=[ok_m], status="complete"), registry, meta, "j1", "s1")
    assert not res_ok.unresolved
    assert [u.code for u in res_ok.units] == ["A21.102"]
    assert "Đảng ủy" in res_ok.units[0].name

    bad_m = make_mention("Xã Không Tồn Tại", "unit", 1, "noi_nhan", qualifier="Đảng ủy xã/phường", organization_scope="UBND tỉnh Gia Lai")
    res_bad = await resolve_mentions(Extraction(mentions=[bad_m], status="complete"), registry, meta, "j2", "s2")
    assert not res_bad.units
    assert [u.reason for u in res_bad.unresolved] == ["not_in_registry"]


@pytest.mark.asyncio
async def test_unseen_compositional_patterns_resolve_on_both_split_and_unsplit_paths():
    registry = Registry(vpub_settings())
    registry.tenant_id = "vpub"

    cases = [
        ("Đảng ủy xã: Ia Pia, Ia Mơ", "unit", 2, 0),
        ("Đảng ủy phường: Pleiku, Diên Hồng", "unit", 2, 0),
        ("Đảng ủy phường Quy Nhơn Đông, Quy Nhơn Nam", "unit", 2, 0),
        ("CVP và các PCVP (QT, VX)", "group", 0, 3),
        ("CVP, các PVP: TH, NN", "role", 0, 3),
        ("Các VP: Tỉnh ủy, Đoàn ĐBQH và HĐND tỉnh", "group", 2, 0),
        ("Sở Tư pháp; Sở Nội vụ; Sở Tài chính", "unit", 3, 0),
        ("Chủ tịch và PCTTT UBND tỉnh (b/c)", "role", 0, 2),
        ("Đ/c Chủ tịch (để b/c)", "role", 0, 1),
    ]
    for raw_line, kind, exp_units, exp_people in cases:
        res_a, res_b = await _resolve_both_paths(registry, raw_line, section="noi_nhan", kind=kind)
        for label, res in (("Path A", res_a), ("Path B", res_b)):
            assert not res.unresolved, f"{raw_line} [{label}] unresolved: {res.unresolved}"
            assert len(res.units) == exp_units, f"{raw_line} [{label}] units={len(res.units)} != {exp_units}"
            assert len(res.people) == exp_people, f"{raw_line} [{label}] people={len(res.people)} != {exp_people}"


@pytest.mark.asyncio
async def test_group_ref_binding_and_snapshot_roundtrip(settings):
    with sqlite3.connect(settings.lookup_db) as conn:
        conn.execute("CREATE TABLE internal_nodes (id TEXT PRIMARY KEY, parent_id TEXT)")
        conn.executemany(
            "INSERT INTO internal_nodes VALUES (?, ?)",
            [
                ("286", "249"),
                ("287", "286"),
                ("297", "286"),
                ("293", "286"),
            ],
        )
    learning_path = settings.lookup_db.parent / "recipient_learning.v1.json"
    learning_path.write_text(
        json.dumps(
            {
                "version": 1,
                "organization_scope": "UBND tỉnh Gia Lai",
                "groups": {
                    "vp_leaders": {"kind": "dept_expansion", "dept_ids": ["internal_286"]},
                    "two_depts": {
                        "kind": "targets",
                        "targets": [
                            {"name": "Sở Nội vụ - tỉnh Gia Lai", "recipient_type": "INT_PROVINCE_UNIT", "sphere": "int_province_comm", "code": "H21.11"},
                            {"name": "Sở Văn hóa, Thể thao và Du lịch - tỉnh Gia Lai", "recipient_type": "INT_PROVINCE_UNIT", "sphere": "int_province_comm", "code": "H21.17"},
                        ],
                    },
                },
                "rules": [
                    {"raw_alias": "Lãnh đạo VP test", "group_ref": "vp_leaders", "sections": ["noi_nhan"], "verification_status": "verified"},
                    {"raw_alias": "Hai sở test", "group_ref": "two_depts", "sections": ["noi_nhan"], "verification_status": "verified"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    reg = Registry(settings)
    restored = Registry.from_snapshot(settings, reg.snapshot())
    meta = DocumentMetadata(document_id="snap-test", issuer="UBND tỉnh Gia Lai")
    for r in (reg, restored):
        res_p = await resolve_mentions(
            Extraction(mentions=[make_mention("Lãnh đạo VP test", "group", 1, "noi_nhan", organization_scope="UBND tỉnh Gia Lai")], status="complete"),
            r, meta, "j1", "s1",
        )
        assert {p.recipient_id for p in res_p.people} == {"internal_287", "internal_297", "internal_293"}

        res_u = await resolve_mentions(
            Extraction(mentions=[make_mention("Hai sở test", "group", 1, "noi_nhan", organization_scope="UBND tỉnh Gia Lai")], status="complete"),
            r, meta, "j2", "s2",
        )
        assert {u.code for u in res_u.units} == {"H21.11", "H21.17"}


def test_vpub_learning_hygiene_lint_gate():
    settings = vpub_settings()
    registry = Registry(settings)
    policy = json.loads((settings.lookup_db.parent / "recipient_learning.v1.json").read_text(encoding="utf-8-sig"))
    report = lint_learning_policy(policy, registry)
    assert report["errors"] == [], f"Learning lint errors: {report['errors']}"
    doc_warnings = [w for w in report["warnings_step2"] if w["code"] == "doc_specific_context"]
    vague_warnings = [w for w in report["warnings_step2"] if w["code"] == "vague_commune_global"]
    assert len(doc_warnings) <= 48
    assert len(vague_warnings) <= 5
