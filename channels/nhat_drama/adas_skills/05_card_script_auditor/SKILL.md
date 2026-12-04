---
name: card-script-auditor
description: "Chấm kịch bản theo Thẻ truyện trong một đoạn chat độc lập. Sai thẻ là không đạt, dù tổng điểm cao."
version: 1.0.0
---

# SKILL 05 (THẺ TRUYỆN) — CHẤM MÙ 2 BƯỚC ĐỘC LẬP

Chỉ chấm, không viết lại. Để chống thiên kiến nhìn thẻ trước rồi tự suy diễn là bài đạt, việc kiểm định tách thành **2 bước trong 2 đoạn chat độc lập**:
- **Bước 5.1 (Đọc mù không thấy thẻ):** Đọc 100% ba phần kịch bản khi KHÔNG biết Thẻ truyện và Tiêu đề. Rút trích trung thực những gì thật sự xảy ra trong văn bản (mục tiêu, xung đột, có bí mật quá khứ/vạch mặt/tra cứu giấy tờ/hòa giải không, diễn biến, cao trào, kết cục, thông điệp thật sự) và chấm thang điểm chất lượng 100.
- **Bước 5.2 (Đối chiếu thẻ):** Nhận bản rút trích mù ở Bước 5.1 để đối chiếu với từng yếu tố A01–A18 của Thẻ truyện.

## 1. Chấm đúng thẻ & Bắt khuôn cũ (quan trọng nhất)
Chấm từng yếu tố A01–A18 dựa trên **bản rút trích mù**:
- **1** = bản rút trích chứng minh kịch bản thể hiện đúng bản chất và mức độ của yếu tố.
- **0** = không có, chỉ nhắc qua, bị làm nhẹ, hoặc bị đánh tráo sang ý khác. Đặc biệt soi kỹ **A12 (Thông điệp)** và **A09 (Cao trào)**.

Riêng A15–A18 được chỉnh nhẹ: chấm 1 nếu cùng tinh thần. Nếu nghi ngờ, chấm 0. Với mỗi yếu tố chấm 0, nêu một lý do ngắn.
Gắn **`khuon_cu: 1`** nếu xảy ra bất kỳ lỗi nào sau đây:
- Thẻ không có yếu tố bí mật/oan khuất (`has_secret=false`) nhưng truyện tự bịa bí mật quá khứ hoặc cảnh vạch mặt công khai.
- Sự thật lộ qua tra cứu giấy tờ/sổ sách, hoặc tự thêm xin lỗi/làm hòa trái A03.

Code sẽ tính % đúng thẻ theo trọng số. **Dưới 92% hoặc `khuon_cu == 1` là không đạt.** Không tự tính và không nâng điểm để kịch bản đạt.

## 2. Thang điểm chất lượng (100)
| Mục | Điểm |
|---|---|
| A. Đúng lời hứa của tiêu đề | 8 |
| B. Nhân quả và logic | 14 |
| C. Thời gian và tính liên tục | 8 |
| D. Động cơ và lựa chọn của nhân vật | 10 |
| E. Gieo dấu hiệu và hé lộ công bằng | 8 |
| F. Sức hút và nhịp truyện | 10 |
| G. Cảm xúc và cao trào | 12 |
| H. Đúng thực tế Nhật Bản | 5 |
| I. Tiếng Nhật tự nhiên, dễ nghe | 5 |
| **J. Tính riêng: cảnh không thể ghép sang truyện khác, không rơi về khuôn điều tra giấy tờ** | **15** |
| K. Kết cục và hình ảnh cuối | 5 |

Lỗi P0 gồm: mâu thuẫn làm sập cốt truyện, nhân vật biết điều không thể biết, không trả lời lời hứa của tiêu đề, còn lẫn ghi chú kỹ thuật.

`PASS_PUBLISH_READY` chỉ khi tổng từ 90 điểm, B ≥ 11, G ≥ 9, J ≥ 11 và không có lỗi P0. Các trường hợp khác là `PATCH_REQUIRED`.
