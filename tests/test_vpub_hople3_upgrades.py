from __future__ import annotations

import json
from pathlib import Path
import pytest

from ai_document_sender.config import Settings
from ai_document_sender.contracts import DocumentMetadata, Extraction
from ai_document_sender.extraction import should_skip_llm
from ai_document_sender.mentions import extract_rule_mentions, make_mention
from ai_document_sender.registry import Registry, normalize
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


async def _resolve_pages(pages, sign_number="14500/UBND-XDCT"):
    registry = Registry(vpub_settings())
    registry.tenant_id = "vpub"
    mentions, reasons = extract_rule_mentions(pages, {"issuer": "UBND tỉnh Gia Lai"})
    res = await resolve_mentions(
        Extraction(mentions=mentions, pages=pages, status="complete" if not reasons else "partial", review_reasons=reasons),
        registry,
        DocumentMetadata(document_id=sign_number, sign_number=sign_number, issuer="UBND tỉnh Gia Lai"),
        "job-hople3-test",
        "sha-hople3-test",
    )
    return mentions, reasons, res


def test_poisoned_footnote_rules_removed_and_no_unscoped_collisions():
    settings = vpub_settings()
    policy = json.loads((settings.lookup_db.parent / "recipient_learning.v1.json").read_text(encoding="utf-8-sig"))
    poisoned = {
        "ubnd cac xa phuong1",
        "bi thu dang uy chu tich ubnd cac xa phuong1",
        "cac so ban nganh1",
        "ubnd cac phuong xa2",
        "ubnd cac xa phuong co lien quan1",
    }
    aliases = {normalize(r["raw_alias"]) for r in policy["rules"]}
    assert not (aliases & poisoned)

    for r in policy["rules"]:
        if normalize(r["raw_alias"]) in {
            "trung tam phuc vu hanh chinh cong",
            "trung tam phuc vu hanh chinh cong tinh",
            "trung tam phuc vu hanh chinh cong tinh gia lai",
        }:
            codes = [t.get("code") for t in r.get("targets", [])]
            assert "linhld@vpub.gialai.gov.vn" not in codes
            assert codes == ["H21.21.04"]


@pytest.mark.asyncio
async def test_footnote_expansion_on_full_page_and_technical_footnote_ignored():
    # STT 15 pattern: "1 Gồm UBND các xã, phường: ..." and STT 507 pattern: semi-colon/comma list
    pages_157 = [{
        "page": 1,
        "text": (
            "Kính gửi:\n"
            "- Sở Xây dựng;\n"
            "- UBND các xã, phường1.\n"
            "Nội dung triển khai.\n"
            "Nơi nhận:\n- Như trên;\n- Chủ tịch UBND tỉnh;\n- Lưu: VT, X4.\n"
            "1 Gồm UBND các xã, phường: Quy Nhơn, Quy Nhơn Nam, Quy Nhơn Đông, Quy Nhơn Tây, Quy Nhơn Bắc, Phù Cát, Tây Sơn, Tuy Phước."
        ),
        "recipient_text": "Nơi nhận:\n- Như trên;\n- Chủ tịch UBND tỉnh;\n- Lưu: VT, X4.\n1 Gồm UBND các xã, phường: Quy Nhơn",
    }]
    mentions, reasons, res = await _resolve_pages(pages_157, "14384/UBND-XDCT")
    unit_codes = {u.code for u in res.units}
    assert {"H21.180", "H21.181", "H21.184", "H21.183", "H21.182", "H21.199", "H21.217", "H21.214"} <= unit_codes
    assert "H21.101" not in unit_codes  # Old poisoned rule removed!
    skip, gate_reason = should_skip_llm(pages_157, mentions, reasons, [])
    assert skip is True and gate_reason == "rules_confident"

    # STT 507 footnote list
    pages_507 = [{
        "page": 1,
        "text": (
            "Kính gửi:\n- Các đơn vị chủ rừng khác1.\n"
            "Nơi nhận:\n- Như trên;\n- Lưu: VT, NNMT, N5.\n"
            "1 Công ty MDF VinaFor Gia Lai; Công ty TNHH KTCT Thủy Lợi, Trại giam Gia Trung, "
            "Trường Đại học Lâm nghiệp Gia Lai, Trung tâm Lâm nghiệp nhiệt đới."
        ),
    }]
    _, _, res_507 = await _resolve_pages(pages_507, "14033/UBND-NNMT")
    assert {"4100259395", "G01.310.045", "G10.42", "G10.97.13.01"} <= {u.code for u in res_507.units}
    # NNMT in Luu expands Phòng NNMT staff (e.g. N2 Phuc)
    assert "internal_357" in {p.recipient_id for p in res_507.people}

    # Technical footnote (STT 514) must never break initial-wrapped names ("N. T.\nC. Hoàng;")
    pages_514 = [{
        "page": 1,
        "text": (
            "Kính gửi: Công an tỉnh.\n"
            "Nơi nhận:\n- Như trên;\n- CT, PCT N.H. Quế, PCT N. T.\nC. Hoàng;\n- Sở Công Thương;\n"
            "- PVPNN, PVPXD;\n- Lưu: VT, X4.\n"
            "1 gồm: mở rộng 01 ngăn lộ 110 kV tại Trạm biến áp."
        ),
    }]
    _, _, res_514 = await _resolve_pages(pages_514, "14026/UBND-XDCT")
    assert "H21.05" in {u.code for u in res_514.units}
    assert {"internal_274", "internal_280", "internal_299", "internal_295"} <= {p.recipient_id for p in res_514.people}


@pytest.mark.asyncio
async def test_kinh_gui_parenthetical_and_nhu_tren_without_kinh_gui():
    # STT 415 pattern: "(Văn phòng Chính phủ)" after period in Kính gửi
    pages_415 = [{
        "page": 1,
        "text": (
            "Kính gửi: Văn phòng Chính phủ.\n"
            "(Bộ Công Thương)\n"
            "UBND tỉnh Gia Lai báo cáo.\n"
            "Nơi nhận:\n- Như trên;\n- Lưu: VT, T2."
        ),
    }]
    _, _, res_415 = await _resolve_pages(pages_415, "14125/UBND-KTTH")
    assert {"G22", "G02"} <= {u.code for u in res_415.units}

    # STT 422 pattern: "Như trên" without Kính gửi recovers Cơ quan chủ trì / phối hợp
    pages_422 = [{
        "page": 1,
        "text": (
            "V/v triển khai Kế hoạch.\n"
            "- Cơ quan chủ trì: Sở Tài chính.\n"
            "- Cơ quan phối hợp: Sở Nội vụ, Ban Quản lý Khu kinh tế tỉnh, Ủy ban nhân dân các xã, phường và các cơ quan, đơn vị liên quan.\n"
            "Nơi nhận:\n- Như trên;\n- Lưu: VT, X3."
        ),
    }]
    mentions_422, reasons_422, res_422 = await _resolve_pages(pages_422, "14118/UBND-XDCT")
    assert "unsupported_reference" not in reasons_422
    codes_422 = {u.code for u in res_422.units}
    assert {"H21.13", "H21.11", "H21.02", "H21.106", "H21.180"} <= codes_422


@pytest.mark.asyncio
async def test_inline_enumerations_parent_sub_and_internal_rooms():
    pages = [{
        "page": 1,
        "text": (
            "Kính gửi:\n"
            "- Các Sở CT, NNMT, KHCN, DT&TG, GG&ĐT, KHCT;\n"
            "- Sở Tài chính, Sở Xây dựng;\n"
            "- Bộ Tài chính (Cục Quản lý giá);\n"
            "- Bộ Công an (qua C07);\n"
            "- Các cơ quan, đơn vị và UBND các xã, phường.\n"
            "Nơi nhận:\n"
            "- Như trên;\n"
            "- Các Phòng: NNMT, KGVX;\n"
            "- Các phòng: HC-TC, QT-TV;\n"
            "- Phòng KTTH;\n"
            "- CVP, các Phó CVP UBND tỉnh;\n"
            "- Trung tâm Phục vụ hành chính công tỉnh;\n"
            "- Lưu: VT, X1."
        ),
    }]
    _, _, res = await _resolve_pages(pages, "14412/UBND-XDCT")
    unit_codes = {u.code for u in res.units}
    people_ids = {p.recipient_id for p in res.people}

    # Departments & parent/sub
    assert {"H21.05", "H21.24", "H21.09", "H21.01", "H21.06", "H21.13", "H21.18", "G01", "H21.21.04"} <= unit_codes
    assert any("Bộ tài chính" in u.name for u in res.units)
    assert any("Cục Quản lý Giá" in u.name for u in res.units)
    # Center does NOT leak Lê Dũng Linh on non-PVHCC sign_number
    assert "internal_500" not in people_ids
    # Rooms: NNMT + KGVX + KTTH staff + HCTC/QTTV heads + CVP & 5 Phó CVP
    assert {"internal_357", "internal_334", "internal_321", "internal_584", "internal_355", "internal_287", "internal_295"} <= people_ids


@pytest.mark.asyncio
async def test_commune_selectors_and_foreign_letter_includes_lichntt():
    # Party+UBND whole province (270), Party-only (135), Communes-only (110)
    registry = Registry(vpub_settings())
    registry.tenant_id = "vpub"

    res_comb = await resolve_mentions(
        Extraction(mentions=[make_mention("Đảng ủy, UBND các xã, phường", "group", 1, "kinh_gui")], status="complete"),
        registry, DocumentMetadata(document_id="doc-81", issuer="UBND tỉnh Gia Lai"), "j1", "s1",
    )
    assert len(res_comb.units) == 270

    res_party = await resolve_mentions(
        Extraction(mentions=[make_mention("TTĐU các xã, phường", "group", 1, "noi_nhan")], status="complete"),
        registry, DocumentMetadata(document_id="doc-455", issuer="UBND tỉnh Gia Lai"), "j2", "s2",
    )
    assert len(res_party.units) == 135

    res_xa = await resolve_mentions(
        Extraction(mentions=[make_mention("Ủy ban nhân dân các xã", "group", 1, "kinh_gui")], status="complete"),
        registry, DocumentMetadata(document_id="doc-352", issuer="UBND tỉnh Gia Lai"), "j3", "s3",
    )
    assert len(res_xa.units) == 110

    # Foreign invitation without Nơi nhận adds Sở Ngoại vụ + hoaitc + hangnt + lichntt + tuanpa + vulh
    pages_foreign = [{
        "page": 1,
        "text": (
            "Kính gửi: Ngài Kim Rithy, Tỉnh trưởng tỉnh Preah Vihear, Vương Quốc Campuchia.\n"
            "Trân trọng mời Ngài.\n"
            "TM. ỦY BAN NHÂN DÂN\nCHỦ TỊCH\nPhạm Anh Tuấn\n"
            "Thông tin liên hệ: đ/c Nguyễn Thị Mận, điện thoại: 0327653517."
        ),
    }]
    _, _, res_foreign = await _resolve_pages(pages_foreign, "14394/UBND-KTTH")
    assert "H21.26" in {u.code for u in res_foreign.units}
    assert {"internal_278", "internal_270", "internal_289", "internal_297", "internal_479"} <= {p.recipient_id for p in res_foreign.people}


@pytest.mark.asyncio
async def test_cvp_and_deputies_variants_resolve_all_leaders():
    all_six = {"internal_287", "internal_289", "internal_293", "internal_295", "internal_297", "internal_299"}
    for line in (
        "- CVP, các PCVP;",
        "- CVP, các PCVP UBND tỉnh;",
        "- CVP, các PVP;",
        "- CVP, các PVP UBND tỉnh;",
        "- CVP, các Phó CVP UBND tỉnh;",
    ):
        _, _, res = await _resolve_pages([{"page": 1, "text": f"Nơi nhận:\n{line}\n- Lưu: VT."}], "14532/UBND-KGVX")
        assert all_six <= {p.recipient_id for p in res.people}, f"Failed for {line}: {res.people}"

    _, _, res_qt = await _resolve_pages([{"page": 1, "text": "Nơi nhận:\n- CVP, các PVPQT;\n- Lưu: VT."}], "14200/UBND-KTTH")
    assert {"internal_287", "internal_297"} <= {p.recipient_id for p in res_qt.people}


@pytest.mark.asyncio
async def test_test3_parsing_and_alias_upgrades():
    # STT 44 double hyphen, STT 98 Các Bộ, STT 305 mixed communes/wards, STT 145 mixed xã after phường,
    # STT 102 tổ chức CT-XH batch, STT 374 CT và PCT, STT 51/394 Đồng kính gửi, STT 32 Các Công ty
    pages = [{
        "page": 1,
        "text": (
            "Kính gửi:\n"
            "- Các Bộ: Tài chính, Xây dựng, Khoa học và Công nghệ, Tư pháp, Quốc phòng, Dân tộc và Tôn giáo, Công Thương, Công an;\n"
            "- UBND các xã, phường: An Khê, Kông, Chro, Ayun Pa, Đức Cơ, Ia Pa, Phú Túc, Đăk Pơ, Tuy Phước Đông, An Lão, Bồng Sơn, Hoài Nhơn, Chư Pawh, Ia Grai, Chư Pưh;\n"
            "- Các tổ chức chính trị - xã hội tỉnh: Tỉnh đoàn, Hội Liên hiệp phụ nữ tỉnh, Hội Cựu chiến binh;\n"
            "- Các Công ty: TNHH Khai thác CTTL Bình Định; TNHH MTV Khai thác CTTL Gia Lai;\n"
            "- Đồng kính gửi Bộ Nông nghiệp và Môi trường;\n"
            "- Phó Thủ tướng Chính phủ Đồng kính gửi: Văn phòng Chính phủ.\n"
            "Nơi nhận:\n"
            "- Như trên;\n"
            "- CT và PCT UBND tỉnh Lâm Hải Giang;\n"
            "- CT và PCT. Nguyễn Tự Công Hoàng;\n"
            "- Công an tỉnh (để tham khảo);\n"
            "- Ban QLKKT tỉnh (p/h);\n"
            "- TAND khu vực 1 - Gia Lai;\n"
            "- TAND khu vực 7 - Gia Lai;\n"
            "- CTCP Cấp thoát nước Bình Định;\n"
            "- BVĐK Trung tâm tỉnh;\n"
            "- Bệnh viện Đa khoa Gia Lai;\n"
            "- DT và TG;\n"
            "- Bộ Công an (qua C07);\n"
            "- Bộ Nội vụ (Ban TĐKTTW);\n"
            "- BQL dự án Nông nghiệp và PTNT tỉnh;\n"
            "- BQLDA các công trình Giao thông và Dân dụng tỉnh;\n"
            "- Ban QLDA các CTGT&DD tỉnh;\n"
            "- UBND các phường: Quy Nhơn, Quy Nhơn Đông, Pleiku; xã Biển Hồ;\n"
            "- BTCD;\n"
            "-- Lưu: VT, N6."
        ),
    }]
    _, _, res = await _resolve_pages(pages, "14235/UBND-KTTH")
    unit_codes = {u.code for u in res.units}
    people_ids = {p.recipient_id for p in res.people}

    # Các Bộ (8) + Bộ NNMT + VPCP
    assert {"G12", "G17", "G06", "G15", "G11", "G21", "G02", "G01", "G10", "G22"} <= unit_codes
    # STT 305 (14 communes/wards) + STT 145 (Quy Nhơn, Quy Nhơn Đông, Pleiku, Biển Hồ)
    assert {
        "H21.101", "H21.164", "H21.103", "H21.126", "H21.149", "H21.169", "H21.122",
        "H21.216", "H21.235", "H21.192", "H21.195", "H21.116", "H21.134", "H21.118",
        "H21.111", "H21.106", "H21.180", "H21.184",
    } <= unit_codes
    # STT 102 CT-XH + STT 32 CTTL companies
    assert {"A21.19", "A21.18", "A21.17", "4100259395", "5900182143"} <= unit_codes
    # Single-unit & sub-unit aliases: Công an, Ban QLKKT, TAND 1/7, CTCP CTN, BVĐK TT, BVĐK GL, DT&TG, C07, Ban TĐKTTW, BQLDA NN&PTNT, BQLDA GT&DD
    assert {
        "G01.035.000.000", "H21.02", "D01.130.01", "D01.130.07", "4100258955",
        "H21.19.32", "H21.19.20", "H21.01", "G01.307.000", "G09.17", "H21.41", "H21.40", "H21.21.01",
    } <= unit_codes
    # STT 374 CT & PCT Lâm Hải Giang, STT 513 CT & PCT. Nguyễn Tự Công Hoàng, STT 44 N6 (Ngô Minh Hiếu), BTCD 2 deputies
    assert {"internal_270", "internal_274", "internal_276", "internal_409", "internal_504", "internal_516"} <= people_ids
