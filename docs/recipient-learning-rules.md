# Thêm luật học người nhận (VPUB)

File: `resources/tenants/vpub/recipient_learning.v1.json`. Mỗi luật là **một dòng**: "chữ này trong văn bản → là cơ quan/người này".

```json
{"raw_alias": "Thanh tra tỉnh", "targets": [{"name": "Thanh tra tỉnh Gia Lai", "code": "H21.20"}]},
{"raw_alias": "PVPXD", "sections": ["kinh_gui", "noi_nhan"], "targets": [{"name": "Phan Đình Hải", "code": "haipd@vpub.gialai.gov.vn"}]},
{"raw_alias": "NV", "qualifier": "Sở", "targets": ["Sở Nội vụ - tỉnh Gia Lai"]}
```

## Các trường

| Trường | Bắt buộc | Ý nghĩa |
|---|---|---|
| `raw_alias` | có | Chữ gốc trong văn bản. Không phân biệt hoa/thường, dấu; tự bỏ `(b/c)`, `Đ/c`, đổi `UBND` ↔ `Ủy ban nhân dân`. |
| `targets` | có (hoặc `group_ref`) | Danh sách đích, xem bên dưới. |
| `sections` | không | Chỉ áp dụng ở mục nào: `kinh_gui`, `noi_nhan`, `luu`, `body_reference`. Bỏ trống = mặc định của file (`default_sections`: `kinh_gui`, `noi_nhan`, `luu`). |
| `qualifier` | không | Chỉ áp dụng khi văn bản ghi kèm loại cơ quan (ví dụ `Sở`, `Bộ`). |
| `group_ref` | không | Tên nhóm trong `groups` (dùng lại một danh sách đích đã có thay vì chép lại). |
| `verification_status` | không | Mặc định `verified`. Chỉ ghi khi cần khác (ví dụ `conflicting`). |

## Cách ghi một đích (`targets`)

Từ ngắn đến đầy đủ, chọn cách ngắn nhất mà vẫn chỉ ra đúng **một** đơn vị/người:

1. Tên: `"Sở Nội vụ - tỉnh Gia Lai"`
2. Chỉ mã: `{"code": "H21.20"}` (người thì mã là email)
3. Tên + mã: `{"name": "Thanh tra tỉnh Gia Lai", "code": "H21.20"}` ← dạng tool tự ghi, bền nhất
4. Trùng tên/mã giữa các nhóm: thêm `"sphere"` (`int_province_comm`, `ext_province_comm`, `internal`), nếu vẫn trùng thêm `"recipient_type"` hoặc `"role"`.

Nhiều đích: `"targets": [{"code": "H21.11"}, {"code": "H21.17"}]`. Đích không khớp đúng một bản ghi hiện tại sẽ **không được dùng** (văn bản đó chuyển sang rà soát), không bao giờ đoán.

## Quy trình thêm luật

1. Thêm một dòng vào mảng `"rules"` (vị trí nào cũng được).
2. Kiểm tra: `.venv\Scripts\python.exe tools/format_recipient_learning.py`
   – báo số lỗi lint; lỗi thường gặp: đích không tìm thấy / trùng nhiều bản ghi.
3. Gọn và sắp xếp lại file: `.venv\Scripts\python.exe tools/format_recipient_learning.py --write`
   – tự ghim đích về `name` + `code` tối thiểu, sắp theo `raw_alias`, bỏ dữ liệu thừa. Không đổi kết quả giải mã (dừng và không ghi nếu có đổi).
4. Chạy test: `.venv\Scripts\python.exe -m pytest -q tests/test_learning_format.py tests/test_learning_hygiene.py tests/test_vpub_test4_rules.py`

## Không nên đưa vào file này

Linter (`learning_lint`) chặn các mẫu sau, vì parser đã tự xử lý hoặc chúng chỉ đúng cho một văn bản:

- Liệt kê `Tiền tố: A, B, C` (ví dụ `UBND các xã, phường: …`, `CVP, các PVP: VX, XD`) — parser tự tách từng phần; chỉ thêm luật cho **từng tên viết tắt riêng lẻ**.
- Danh sách trên 50 đích chép thẳng, hoặc cùng một danh sách ≥ 5 đích lặp lại — dùng `groups` + `group_ref`.
- Luật gắn chết 1 số hiệu văn bản (`document_context.sign_number`) — không tái sử dụng được cho văn bản mới (bị chặn là lỗi lint).
- Cụm phụ thuộc văn bản như `UBND/Đảng ủy các xã, phường có liên quan`, `… (có danh sách kèm theo)` — khi văn bản đã nêu xã cụ thể ở `Kính gửi` thì tự loại bỏ; khi đứng riêng lẻ sẽ chuyển sang `needs_review` (`context_dependent_selector`) để văn thư chọn chính xác (bị chặn là lỗi lint).

## Lưu ý

- `tools/learn_recipient_sheet.py --apply` ghi **đè toàn bộ** file bằng dữ liệu từ Google Sheet (dạng dài, mất `groups`). Sau khi chạy phải dọn lại; không dùng nếu chỉ muốn thêm vài luật.
- Các cột nguồn gốc cũ (`source_rows`, `source_key`, `exact_raw`, `supersedes_previous`, `verified_by`, `evidence`, `document`, `source`, `recipient_id`) đã bỏ — không còn được đọc. Bản đầy đủ nằm trong lịch sử git (commit `dce2097` và `9a67e08`).

## File ứng viên chờ rà soát (`recipient_review_candidates.v1.json`)

File `resources/tenants/vpub/recipient_review_candidates.v1.json` dùng cùng định dạng gọn (mặc định `default_verification_status: "review_required"`, `default_review_reasons: ["source_marked_prediction"]`), chỉ giữ các gợi ý chưa giải mã được để phục vụ rà soát (`get_review_candidate()`, không tự thêm vào kết quả chính thức).

```powershell
.venv\Scripts\python.exe tools/format_recipient_learning.py --review                  # kiểm tra định dạng
.venv\Scripts\python.exe tools/format_recipient_learning.py --review --prune --write  # lọc bỏ mục đã resolve/rác OCR và gọn lại
```
