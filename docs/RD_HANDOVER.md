# Tài liệu Chốt R&D & Bàn giao — Hệ thống Tự động Đọc và Điền Nơi nhận Văn bản (VPUB)

- **Ngày chốt:** `08/12/2026`
- **Trạng thái:** Hoàn tất giai đoạn R&D và **Mục 1** (bổ sung từ khóa & vá sót trên bộ 540 VB).
- **Mã nguồn chốt:**
  - Backend: `ai-document-sender` — nhánh `main`, commit `dce2097`
  - Extension iDesk: `Script-Idesk Sender` — nhánh `main`, commit `21febc5`
- **Kiến trúc đã chốt:** `Rule-first Gate` + `VietOCR` + `Qwen 3.8 27B` (chạy Local trên RTX 3090 hay gọi API qua OpenRouter đều cho kết quả tương đương).

---

## 1. Luồng xử lý văn bản (Từ PDF đến form iDesk)

1. **Đọc chữ từ PDF (`extraction.py`, `ocr.py`):**
   - Ưu tiên lấy lớp chữ trực tiếp từ PDF theo đúng bố cục trang.
   - Trang scan không có chữ được đọc cục bộ bằng **VietOCR** (`PP-OCRv4` dò vị trí dòng + `vgg_seq2seq` nhận dạng tiếng Việt).
   - Nếu lần đọc đầu chưa thấy mục `Nơi nhận`, hệ thống tự cắt khung hẹp hơn và đọc lại.
2. **Tách cụm nơi nhận bằng quy tắc (`mentions.py`):**
   - Khoanh vùng các mục `Kính gửi`, `Nơi nhận`, `Lưu`, loại bỏ câu văn xuôi và tách thành từng cụm nơi nhận riêng lẻ.
3. **Cổng lọc ưu tiên quy tắc — Rule-first Gate (`SENDER_LLM_GATE=true`):**
   - Với **~89%–91%** văn bản có chữ rõ và quy tắc tách sạch: **bỏ qua AI**, chuyển thẳng sang tra danh bạ (xử lý trong **~0,3 giây/VB**).
   - Chỉ gọi **Qwen 3.8 27B** cho **~9%–11%** văn bản khó (trang scan mờ cần đọc ảnh, có tham chiếu trong thân văn bản, hoặc quy tắc không chắc chắn).
4. **Tra danh bạ & mở rộng nhóm (`resolver.py`, `recipient_groups.py`, `learning.py`):**
   - Đối chiếu từng cụm với danh bạ VPUB (`resources/tenants/vpub/lookup.db`, ~17.684 đầu mối), kết hợp bảng viết tắt (`resources/policies/recipient_aliases.v1.json`) và dữ liệu ánh xạ đã xác thực (`resources/tenants/vpub/recipient_learning.v1.json`).
   - Mở rộng các nhóm tập thể (VD: _UBND các xã/phường_, _Đảng ủy – UBND các xã/phường_, _Các sở, ban, ngành..._) và tự động thêm các đầu mối mặc định của VPUB.
5. **Hiển thị & tự động điền trên iDesk (`Script-Idesk Sender`):**
   - Userscript Tampermonkey gửi PDF sang backend (`127.0.0.1:8001`), nhận danh sách đầu mối gợi ý để văn thư xem lại và tự động điền vào form ban hành (không tự bấm gửi chính thức).

---

## 2. Kết quả kiểm thử trên 3 bộ văn bản thực tế (1.547 văn bản VPUB)

| Bộ dữ liệu                          | Mốc đánh giá                                        |            Đúng 100% |          Không thiếu | Precision |     Recall |         F1 |   Tốc độ TB / p50 |  Tỷ lệ qua Gate (không gọi AI) | Tài nguyên                                                                                                                                                                             |
| ----------------------------------- | --------------------------------------------------- | -------------------: | -------------------: | --------: | ---------: | ---------: | ----------------: | -----------------------------: | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **VPUB 500** _(Hợp lệ 1)_           | Test 5 _(bộ nền)_                                   | **51,20%** (256/500) | **88,80%** (444/500) |    93,69% |     98,06% |     95,82% |                 — |                              — | [Drive](https://drive.google.com/drive/folders/15qITI9tMhu7V9LPJzp-Z_iflZGJ_kK8s) \| [Sheet](https://docs.google.com/spreadsheets/d/1FTx3IDxfaOadbXmY6BB9pRkRqCdnCter12poQ1txu9s/edit) |
| **VPUB 507** _(Hợp lệ 2)_           | Test 2 _(Qwen Local toàn bộ)_                       | **72,98%** (370/507) | **84,81%** (430/507) |    91,46% |     97,10% |     94,20% |   40,06s / 37,30s |                0% (gọi AI hết) | [Drive](https://drive.google.com/drive/folders/1SXpmZ9olzuQegmRP7ytRw2VRSZzSUkB0) \| [Sheet](https://docs.google.com/spreadsheets/d/1EhxfkI35AQV46qFB3HXXI_GHVXZg6RiNV9VyioWTiRY/edit) |
| **VPUB 507** _(Hợp lệ 2)_           | Test 3 _(Qwen Local + Gate)_                        | **73,96%** (375/507) | **84,81%** (430/507) |    92,12% |     97,10% |     94,54% | **5,04s / 0,25s** | **90,73%** (460/507, TB 0,33s) | _(cùng bộ trên)_                                                                                                                                                                       |
| **VPUB 540** _(Hợp lệ 3 — tập mới)_ | Test 1 _(trước Mục 1)_                              | **47,96%** (259/540) | **57,96%** (313/540) |    93,17% |     90,94% |     92,04% | **4,32s / 0,26s** | **89,07%** (481/540, TB 0,31s) | [Drive](https://drive.google.com/drive/folders/1jXYksQEMTCSQP3x0pPKVhdBHy8FVZHQL) \| [Sheet](https://docs.google.com/spreadsheets/d/1Ea2COwZCXTfdII1V99xGzDeBOqjCRaTsnPl89KHRWl0/edit) |
| **VPUB 540** _(Hợp lệ 3 — tập mới)_ | **Thống kê Test 2** _(sau Mục 1, commit `dce2097`)_ | **64,26%** (347/540) | **79,81%** (431/540) |    91,77% | **96,47%** | **94,06%** | **5,16s / 0,29s** | **89,26%** (482/540, TB 0,36s) | _(cùng bộ trên)_                                                                                                                                                                       |

**Kết luận rút ra từ số liệu:**

- **Rule-first Gate** giúp tốc độ trung bình nhanh hơn **~8 lần** (từ `40,06s/VB` xuống `4,32–5,16s/VB`; gần 90% văn bản xử lý trong **~0,3s**) mà vẫn giữ nguyên hoặc tăng nhẹ độ chính xác. Ở bản mới nhất trên 540 VB, chỉ cần gọi AI cho `58/540` VB (TB `45,11s/VB`) và tỷ lệ lỗi/dự phòng AI chỉ còn `3/540` (`0,56%`).
- **Mục 1** trên tập 540 VB mới giúp độ bao phủ (**Recall**) tăng từ **90,94% -> 96,47%**, tỷ lệ văn bản **Đúng 100%** tăng từ **47,96% -> 64,26%**, và số mục thiếu giảm mạnh từ **1.927** xuống còn **752**.
- Phần lớn các mục báo "Dư" không phải lỗi sai thực sự mà do dữ liệu gửi thực tế ghi thiếu so với quy tắc mở rộng nhóm đầy đủ (VD: _"Các sở, ban, ngành"_, _"UBND các xã, phường"_).

---

## 3. Các nâng cấp xử lý đã hoàn tất ở Mục 1 (`commit dce2097`)

- **Bổ sung từ viết tắt, biến thể & lỗi gõ:** Cập nhật `resources/policies/recipient_aliases.v1.json` (VD: `DT&TG`, `GG&ĐT`, `KHCT`...) và dữ liệu ánh xạ đã kiểm chứng trong `resources/tenants/vpub/recipient_learning.v1.json`.
- **Mở rộng quy tắc tách & nhận diện nhóm (`recipient_groups.py`, `resolver.py`, `mentions.py`):**
  - Hỗ trợ nhóm kết hợp _Đảng ủy – UBND các xã/phường_ và tách riêng nhóm chỉ xã / chỉ phường.
  - Bổ sung mở rộng từ viết tắt hành chính (`BQL`, `TAND`, `HĐND`, `MTTQ`...).
  - Phân biệt chính xác hơn giữa câu văn xuôi trong nội dung và dòng liệt kê ở mục `Kính gửi` / `Nơi nhận`.
- **Tăng độ bền khâu đọc PDF (`extraction.py`):** Tự động cắt khung hẹp hơn và đọc lại khi lần đầu không nhận ra tiêu đề `Nơi nhận`.
- **Tinh chỉnh điều kiện Gate & kiểm thử:** Rà lại điều kiện gọi AI khi có tham chiếu trong thân bài / chú thích, đồng thời thêm bộ kiểm thử riêng tại `tests/test_vpub_hople3_upgrades.py`.

---

## 4. Các ca ngoại lệ / giới hạn cần biết khi vận hành

- **Chú thích số cuối trang (VD: `UBND các xã, phường¹`):** Khi mục Nơi nhận dẫn xuống danh sách cụ thể ở chú thích cuối trang, quy tắc mở rộng toàn tỉnh sẽ bị dư (như STT 102, STT 157 ở bộ 540 VB). Văn thư cần rà nhanh hoặc tiếp tục siết rule loại trừ cụm có số chú thích.
- **Danh sách nằm ở phụ lục cuối trang / văn bản đính kèm:** Hệ thống chỉ đọc phần `Kính gửi`, `Nơi nhận`, `Lưu`, chưa bóc tách bảng phụ lục nhiều trang ở cuối file.
- **Thư mời / Công thư có tên người nước ngoài:** Thực tế VPUB gửi kèm nhóm mặc định (Lãnh đạo UBND, Sở Ngoại vụ...) dù trên văn bản không ghi đầy đủ.
- **File PDF gốc scan mờ hoặc gõ sai nặng:** Ví dụ mất chữ hoặc gõ sai tên đơn vị (`UBND tỉnh Thann Hóa`) — cần văn thư xem lại ở các ca hệ thống báo cờ cần rà soát.
- **Trùng tên đơn vị với cá nhân lãnh đạo:** Một vài cụm tên đơn vị đôi khi khớp kèm cá nhân lãnh đạo (VD: `Trung tâm Phục vụ hành chính công tỉnh` ra thêm Giám đốc Trung tâm), dễ phát hiện và bỏ chọn khi review trước khi điền.

---

## 5. Bàn giao kỹ thuật — Mở lại để chạy & cập nhật

### Vị trí các file cấu hình và dữ liệu chính

| Thành phần                           | Đường dẫn / Biến cấu hình                           | Mục đích sử dụng                                                                                                                                                                                 |
| ------------------------------------ | --------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Cấu hình chạy (`ai-document-sender`) | `.env` _(mẫu: `.env.example`)_                      | Chuyển đổi chạy Local hay OpenRouter (`SENDER_PROVIDER_MODE=cloud`, `OPENROUTER_URL`, `OPENROUTER_TEXT_MODEL`, `OPENROUTER_VISION_MODEL`, `SENDER_LLM_GATE=true`, `SENDER_OCR_BACKEND=vietocr`). |
| Danh bạ đơn vị & cá nhân VPUB        | `resources/tenants/vpub/lookup.db`                  | Cơ sở dữ liệu đầu mối dùng để cập nhật khi có thay đổi nhân sự, phòng ban, xã/phường.                                                                                                            |
| Bảng quy đổi viết tắt / lỗi gõ       | `resources/policies/recipient_aliases.v1.json`      | Thêm từ viết tắt mới hoặc biến thể gõ sai thường gặp.                                                                                                                                            |
| Bộ ánh xạ đã xác thực                | `resources/tenants/vpub/recipient_learning.v1.json` | Lưu các cụm Nơi nhận 1 đã kiểm chứng khớp với đầu mối trong danh bạ.                                                                                                                             |
| Hướng dẫn cài đặt môi trường         | `README.md`, `GUIDE.md`                             | Các bước dựng `.venv`, cài VietOCR, Poppler và cài userscript vào Tampermonkey.                                                                                                                  |

### Lệnh chạy & kiểm tra nhanh

- **Khởi động backend (`ai-document-sender`):**
  ```powershell
  .\.venv\Scripts\python.exe -m ai_document_sender serve
  ```
- **Chạy test kiểm chứng quy tắc & nâng cấp Mục 1:**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_vpub_hople3_upgrades.py tests/test_vpub_test4_rules.py -q
  ```
- **Build & test userscript (`Script-Idesk Sender`):**
  ```powershell
  npm run build
  npm test
  ```

---

## 6. Việc chờ làm khi triển khai chính thức

- **Chốt trước ngày go-live:** Chọn phương án chạy AI chính thức (Server Local RTX 3090 hay OpenRouter API) và thống nhất đầu mối cập nhật `lookup.db` khi VPUB thay đổi nhân sự/đơn vị.
