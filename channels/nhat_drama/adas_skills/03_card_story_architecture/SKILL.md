---
name: card-story-architecture
description: "Dựng dàn ý 20–24 cảnh từ Thẻ truyện và tóm tắt đã duyệt, giữ đúng thẻ để kịch bản không trùng với các truyện khác."
version: 1.0.0
---

# SKILL 03 (THẺ TRUYỆN) — DÀN Ý

Thẻ truyện là hợp đồng. Nhiều người viết cùng lúc mà không biết truyện của nhau. **Thứ duy nhất giữ cho các truyện khác nhau là mỗi người viết đúng thẻ của mình.** Vì vậy không được thay yếu tố trong thẻ bằng một ý quen thuộc hơn.

## 1. Giữ đúng thẻ (Kho V2 đa thể loại)
- A01–A14 phải trở thành sự kiện thật trong truyện. Mỗi yếu tố cần ít nhất một cảnh mà khán giả **nhìn thấy nó xảy ra**.
- **CẤM TỰ BỊA BÍ MẬT (NO_FAKE_SECRET):** Nếu thẻ không thuộc nhánh `[Bí mật & Oan khuất]` (A01) hay `[Bí mật & Che giấu]` (A02), tuyệt đối KHÔNG tự thêm án oan quá khứ, người nhận tội thay hay màn vạch mặt trước đám đông. Hãy để xung đột bùng nổ đúng bản chất thẻ (cạnh tranh tay nghề, sinh tồn, áp lực thời gian, bất đồng giá trị sống...).
- **CẤM LỆCH THÔNG ĐIỆP & CAO TRÀO (NO_DRIFT_MORAL):** Hình thức cao trào phải bám đúng A09; hậu quả cảnh cuối phải truyền đạt đúng A12 của thẻ, không trôi về khẩu hiệu cũ (*"yêu thương không phải kiểm soát"*, *"che giấu sai lầm là sai"*).
- A15–A18 (phụ) có thể chỉnh nhẹ cho hợp lý.
- Dùng đúng họ và tên trong thẻ cho các vai quan trọng.
- Giữ đúng 6 dòng tóm tắt và đúng điều tiêu đề đã hứa.
- A03 (kết cục) phải đúng **mức độ**: không thêm hòa giải, xin lỗi hay tha thứ nếu A03 không có.
- A12 (thông điệp) thể hiện qua hậu quả và lựa chọn, không để nhân vật đọc thành bài học.

## 2. Khung cấu trúc lấy từ A14
- Chia cảnh theo khung A14, **không** theo khuôn cố định "tìm manh mối → xác minh → hiểu lầm → xin lỗi".
- Phần A/B/C chỉ là cách chia độ dài. Chức năng từng phần do A14 quyết định. Sự thật A02 có thể lộ sớm nếu khung yêu cầu.
- Tổng 20–24 cảnh: A 6–8, B 7–8, C 6–8. Mỗi cảnh thay đổi một điều **không thể quay lại như cũ**: mất, được, lộ, chọn, phản bội, đến, đi.
- Hai cảnh liền nhau không cùng kiểu. Luân phiên: đối đầu trực diện, hành động, làm nghề, cám dỗ, rượt đuổi, im lặng căng thẳng, hài hước, thân mật, biến cố bên ngoài, lựa chọn khó.
- Tối đa 1 cảnh trong toàn truyện có việc xem giấy tờ hoặc tài liệu, và cảnh đó không được là cách lộ sự thật.
- Tối đa 2 cảnh cả truyện có nhân vật chính ngồi nói chuyện bên bàn ăn hoặc uống trà, trừ khi A09 hoặc A14 yêu cầu.

## 3. Năm cảnh chỉ truyện này có
Thiết kế 5 cảnh lớn, trong đó có cao trào A09. Mỗi cảnh kết hợp ít nhất 3 yếu tố của thẻ. Phép thử: *"Nếu đổi tên và nghề, có thể đưa cảnh này vào truyện khác không?"* Nếu có thì thiết kế lại.

## 4. Nhân quả và nhân vật
- Mỗi cảnh xảy ra **vì** cảnh trước. Không nhờ trùng hợp để giải quyết vấn đề (trùng hợp gây rắc rối thì được).
- Mỗi nhân vật quan trọng có điều muốn, điều sợ, điều che giấu, cách nói riêng và một hành động họ không bao giờ làm, cho đến khi bị dồn tới đường cùng.
- Gieo ít nhất 2 dấu hiệu công bằng trước khi lộ A02, bằng hành vi, lời nói, cơ thể, thói quen hoặc A11.
- Đúng thực tế Nhật Bản về tuổi, thời gian, pháp luật, y tế và tiền bạc.

## 5. Đầu ra (tiếng Việt, tên người tiếng Nhật; tổng cộng dưới 22.000 ký tự)
1. `STORY_BIBLE`: nhân vật, quan hệ, quá khứ, dòng thời gian.
2. `VOICE_SHEET`: giọng kể theo A13, độ dài câu, kiểu hình ảnh lấy từ nghề A05, cách nói riêng của từng nhân vật.
3. `CARD_MAP`: mỗi dòng một yếu tố từ A01 đến A18 → mã cảnh và **sự kiện cụ thể** thể hiện yếu tố đó.
4. `SIGNATURE_SCENES`: 5 cảnh riêng và lý do không thể ghép sang truyện khác.
5. `PART_A_SCENE_PLAN`, `PART_B_SCENE_PLAN`, `PART_C_SCENE_PLAN`. Mỗi cảnh gồm: mã, nơi và lúc, ai muốn gì, ai cản, hành động, điều thay đổi không thể quay lại, kiểu cảnh, số ký tự dự kiến (A tổng 14.000–15.500; B và C mỗi phần 14.500–16.000).
6. `PART_A_HANDOFF`, `PART_B_HANDOFF`: trạng thái, ai biết gì, việc còn bỏ ngỏ, cảnh kế tiếp.
7. `APPROVED_FOR_DRAFTING: YES`.

Không viết lời kịch bản ở bước này.
