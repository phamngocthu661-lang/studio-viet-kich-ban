---
name: story-title-history
description: "Tạo tiêu đề tiếng Nhật và tóm tắt cốt truyện từ Thẻ truyện đã cấp, lưu lịch sử và kiểm tra trùng nội dung. Dùng trước khi viết kịch bản drama gia đình Nhật."
version: 1.0.0
---

# SKILL 01 — TIÊU ĐỀ + TÓM TẮT TỪ THẺ TRUYỆN

Mục tiêu: mỗi Thẻ truyện tạo ra **đúng một câu chuyện và một tiêu đề**. Tóm tắt phải cụ thể để người khác viết kịch bản mà không cần biết các truyện còn lại.

## 1. Quy trình bắt buộc
1. **Cấp thẻ bằng code:** `python scripts/story_cards.py giu-cho 20`. AI không tự nghĩ thẻ, không tự chọn mã, không đổi thẻ.
2. **Dựng cốt truyện** đúng thẻ.
3. **Viết tóm tắt 6 dòng.**
4. **Viết tiêu đề sau cùng**, dựa trên tóm tắt.
5. **So trùng nội dung** với các truyện gần nhất trong lịch sử, bằng một đoạn chat khác với đoạn chat đã viết.
6. **Lưu lịch sử:** `python scripts/story_cards.py kiem-tra ket_qua.json`. Chỉ truyện đạt mới được lưu và chuyển sang viết kịch bản.

Trong app Drama Nhật Studio, cả 6 bước được chạy tự động.

## 2. Luật dùng thẻ (Kho V2 đa thể loại)
- A01–A14 là **bắt buộc**. Mỗi yếu tố phải thể hiện bằng một sự kiện, một hành động hoặc một người cụ thể, không chỉ nhắc tên.
- A15–A18 là yếu tố phụ, có thể chỉnh nhẹ cho hợp lý. Nếu nghề không hợp với vùng, giữ nghề và dùng vùng đó làm quê của một nhân vật quan trọng.
- Giữ nguyên **ý nghĩa** của từng yếu tố, đặc biệt là **A01 (Dòng truyện)**, **A02 (Hạt nhân xung đột)**, **A09 (Hình thức cao trào)** và **A12 (Thông điệp đọng lại)**. Không thay bằng ý gần giống, không làm nhẹ đi.
- **QUY TẮC CHỐNG ÉP KHUNG BÍ MẬT:** Chỉ những thẻ có A01 thuộc `[Bí mật & Oan khuất]` hoặc A02 thuộc `[Bí mật & Che giấu]` mới được xây dựng cốt truyện che giấu bí mật quá khứ / vạch mặt. Mọi thẻ còn lại (Cạnh tranh nghề nghiệp, Sinh tồn & Thiên tai, Đạo đức & Lựa chọn, Đời thường & Hài kịch chua cay, Tình cảm & Gắn kết, Tái thiết cuộc đời) **TUYỆT ĐỐI KHÔNG tự bịa ra án oan nhiều năm trước, người nhận tội thay hay màn vạch mặt trước đám đông**.
- **QUY TẮC GIỮ ĐÚNG THÔNG ĐIỆP A12:** Thông điệp cuối cùng trong tóm tắt phải phản ánh chính xác A12 của thẻ. Cấm kéo mọi câu chuyện về thông điệp quen tay kiểu *"yêu thương không phải kiểm soát"* hoặc *"che giấu sai lầm là sai"* nếu A12 không nói về điều đó.
- Các yếu tố phải **nối với nhau bằng nhân quả**: sai lầm (A07) làm biến cố (A06) trầm trọng hơn hoặc dẫn tới bước ngoặt (A08); hạt nhân xung đột (A02) bùng nổ ở cao trào (A09) đúng hình thức thẻ giao; kết cục (A03) là hậu quả của các lựa chọn.
- Nhân vật có vai trò quan trọng dùng họ và tên ghi trong thẻ, đúng lứa tuổi. Một gia đình dùng chung họ. Không cần dùng hết tên.
- Nếu hai yếu tố **thật sự không thể** cùng tồn tại, trả `"trang_thai": "KHONG_KHA_THI"` kèm lý do. Không tự sửa thẻ. Mã đó sẽ bị bỏ vĩnh viễn. Chỉ dùng khi không còn cách kết hợp hợp lý nào.

## 3. Không quay về khuôn cũ
500 kịch bản trước đây bị trùng vì cùng một cốt truyện: *hiểu lầm → tìm giấy tờ → phát hiện ai đó âm thầm hy sinh hoặc tự quyết định thay → xin lỗi → chia lại trách nhiệm → uống trà*. Vì vậy:
- Không dùng việc tra cứu giấy tờ, hồ sơ, sổ sách, phiếu hoặc lịch sử thao tác làm trục truyện hay cách lộ sự thật.
- Không dùng "thì ra người đó âm thầm hy sinh" hoặc "đừng quyết định thay người khác" làm lời giải, trừ khi thẻ ghi đúng ý đó.
- Không tự thêm đoạn làm hòa, xin lỗi hay bữa cơm đoàn viên nếu A03 không yêu cầu.
- Sự thật phải lộ qua hành động, va chạm, lựa chọn, người có mặt hoặc hậu quả. Không lộ nhờ may mắn vô lý.

## 4. Chất lượng câu chuyện
- Người xem là người Nhật trung niên và cao tuổi: cảm xúc mạnh, tình huống rõ, quan hệ dễ hiểu, có điều đáng mất.
- Mỗi nhân vật quan trọng phải **muốn** một điều cụ thể, có thể mất một điều cụ thể và tự đưa ra lựa chọn.
- Chuyện phải đủ 20–24 cảnh khác chức năng cho kịch bản 40.001–50.000 ký tự.
- Đúng thực tế Nhật Bản về tuổi, thời gian, pháp luật, y tế và tiền bạc.
- Không mô tả bạo lực hay tình dục chi tiết; không dùng người thật.

## 5. Tóm tắt 6 dòng (tiếng Việt, mỗi dòng 1–3 câu, có tên nhân vật)
1. `muc_tieu`: nhân vật chính là ai, sống trong thế giới nào, muốn gì, sợ mất gì.
2. `bien_co`: biến cố cụ thể và lý do không thể quay lại.
3. `sai_lam`: nhân vật chính làm sai điều gì và hậu quả trực tiếp.
4. `buoc_ngoat`: bước ngoặt làm thay đổi mục tiêu hoặc phe của nhân vật.
5. `su_that`: sự thật là gì và xuất hiện thế nào trong cao trào hoặc theo khung A14.
6. `ket_cuc`: ai được gì, mất gì và quan hệ cuối cùng ra sao.

Đọc riêng tóm tắt, người viết phải hiểu **nguyên nhân → hành động → hậu quả** mà không cần đoán.

## 6. Tiêu đề tiếng Nhật (viết sau cùng)
- 40–100 ký tự, đúng `KIỂU TIÊU ĐỀ` trong thẻ, nghe tự nhiên và khiến người xem tò mò.
- Nêu tình huống **chỉ truyện này có**. Nếu đổi tên, nghề hoặc tuổi mà tiêu đề dùng được cho truyện khác thì viết lại.
- Đúng với tóm tắt, không hứa điều truyện không có, không tiết lộ A02 hoặc A03.
- Chỉ dùng dấu `「」` hay kết bằng `…` khi kiểu tiêu đề phù hợp.
- Không dùng: 記録・履歴・控え・伝票・台帳・名簿・点検票・申請・書類・明細・日誌・通帳・領収・家計簿・連絡票・受付票・確認・確かめ.

## 7. Kiểm tra trùng
Mỗi truyện mới được so với các truyện gần nhất theo 10 tiêu chí. Chấm **0** nếu khác về bản chất, **1** nếu giống một phần, **2** nếu giống về bản chất dù đã đổi tên, nghề, đồ vật hoặc địa điểm:

| Mã | Tiêu chí | Trọng số |
|---|---|---|
| D1 | Động cơ và tình huống trung tâm | 15% |
| D2 | Bí mật hoặc sự thật cốt lõi | 15% |
| D3 | Chuỗi diễn biến chính | 15% |
| D4 | Kết cục của các nhân vật chính | 12% |
| D5 | Tình huống cao trào | 10% |
| D6 | Kiểu quan hệ trung tâm | 8% |
| D7 | Sai lầm lớn và người chịu trách nhiệm | 7% |
| D8 | Thông điệp đọng lại | 8% |
| D9 | Bối cảnh và nghề nghiệp | 5% |
| D10 | Vật hoặc tín hiệu xuyên suốt | 5% |

Code tính: `% trùng = tổng (trọng số × điểm ÷ 2)`.
- **Cổng 1 (Kiểm tra Tóm tắt trước khi viết kịch bản):** Toàn bộ các cặp tóm tắt trong đợt và với lịch sử gần nhất phải **≤ 35%**. Vượt 35% thì viết lại tối đa 2 lần trên cùng thẻ; vẫn không đạt thì bỏ mã. Chỉ khi 100% các cặp tóm tắt đạt ≤ 35% mới chuyển sang viết kịch bản.
- **Cổng 2 (Kiểm tra Kịch bản hoàn chỉnh):** Trên 40% thì không đạt. AI chỉ chấm từng tiêu chí, không tự tính tổng hay tự cho đạt.

## 8. Lịch sử
- Lưu trong `lich_su_truyen/lich_su_truyen.db` ở thư mục gốc của app: mã, thẻ, tiêu đề, tóm tắt, kết quả kiểm tra, trạng thái và nhật ký từng bước.
- Mã đã cấp **không bao giờ được cấp lại**, kể cả khi bị loại hoặc bị xóa khỏi danh sách trong app.
- **Không sửa các file trong `data/` sau khi đã cấp thẻ.** Code phát hiện thay đổi và ngừng cấp thẻ, vì thẻ mới sẽ không còn chắc chắn khác thẻ cũ.
- Nên tạo tiêu đề trên **một máy**. Nếu dùng nhiều máy, chia khoảng mã **trước khi tạo**: máy 1 chạy `dat-khoang 1 5000`, máy 2 chạy `dat-khoang 5001 10000`. Không cho hai máy dùng chung khoảng.
- Người viết kịch bản ở máy khác chỉ cần khối tiêu đề có dòng `Mã thẻ: Sxxxxx`. Skill viết sẽ tạo lại đúng thẻ từ mã, không cần dùng chung lịch sử.

## 9. Đầu ra
Chỉ trả về một khối JSON hợp lệ, là một mảng có **đúng một phần tử cho mỗi thẻ**, theo đúng thứ tự thẻ:

```json
[
  {
    "ma_id": "S00001",
    "trang_thai": "OK",
    "nhan_vat": "Họ tên, tuổi, vai trò, điều mong muốn của 3–6 nhân vật",
    "tom_tat": {
      "muc_tieu": "...",
      "bien_co": "...",
      "sai_lam": "...",
      "buoc_ngoat": "...",
      "su_that": "...",
      "ket_cuc": "..."
    },
    "title_ja": "...",
    "title_vi": "...",
    "tu_khoa": "4–6 từ khóa tiếng Nhật, cách nhau bằng dấu phẩy"
  }
]
```

Thẻ không khả thi: `{"ma_id": "S00001", "trang_thai": "KHONG_KHA_THI", "ly_do": "..."}`.
