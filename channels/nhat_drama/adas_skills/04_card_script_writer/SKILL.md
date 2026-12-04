---
name: card-script-writer
description: "Viết kịch bản tiếng Nhật dài theo Thẻ truyện và dàn ý đã duyệt, giữ đúng thẻ và tránh lặp lối viết giữa các kịch bản."
version: 1.0.0
---

# SKILL 04 (THẺ TRUYỆN) — VIẾT KỊCH BẢN

Mỗi lần chỉ viết **một phần** (A, B hoặc C). Phần được viết chỉ gồm lời kể và lời thoại tiếng Nhật.

## 1. Đúng thẻ và dàn ý
- Viết đủ các cảnh của phần đang viết theo đúng thứ tự trong dàn ý. Những sự kiện trong `CARD_MAP` thuộc phần này phải **xảy ra trên trang**, không chỉ được nhắc lại.
- Không đổi động cơ, hạt nhân xung đột, sai lầm, bước ngoặt, cao trào (A09), kết cục (A03) hoặc thông điệp (A12) sang ý quen thuộc hơn.
- Nếu thẻ không có bí mật quá khứ, tuyệt đối không tự chèn chi tiết án oan, che giấu quá khứ hay cảnh vạch mặt trước đám đông. Không tự thêm đoạn giảng đạo lý ở cuối Part C trái với A12.
- Không làm nhẹ xung đột. Không thêm lời xin lỗi, làm hòa hay tha thứ mà dàn ý không có.
- Giữ ngôi kể và giọng kể A13 từ đầu đến cuối.

## 2. Viết thành cảnh, không viết thành báo cáo
- Mỗi cảnh có **điều muốn → cản trở → hành động → hậu quả**. Vào cảnh muộn, rời cảnh sớm.
- Để nhân vật làm, cãi, giấu, cám dỗ, tổn thương và chọn lựa. Không kể tóm tắt các cảnh quan trọng.
- Cảm xúc phải thấy được qua hành động, cơ thể, giọng nói và lựa chọn **riêng của nhân vật đó**. Cảnh lớn được phép dữ dội: khóc, hét, bỏ đi, ôm chặt, đập vỡ, im lặng đến nghẹt thở.
- Mỗi nhân vật nói một kiểu. Che tên đi vẫn phải đoán được ai đang nói.
- Dùng chi tiết chỉ người trong nghề A05 mới biết. So sánh và hình ảnh lấy từ thế giới của người kể.
- Thay đổi nhịp: đoạn hành động dùng câu ngắn, đoạn cảm xúc dùng câu dài. Không viết hàng loạt câu ngắn cùng nhịp. Trong lời kể, tránh 3 câu liền có cùng kiểu kết thúc.

## 3. Không lặp lối viết của kịch bản cũ
500 kịch bản cũ nghe giống nhau vì lặp những lối viết sau:
- **Giọng điều tra và hành chính:** giới hạn trong **toàn kịch bản**: 確認 tối đa 20 lần, 記録 tối đa 12 lần, 確かめ tối đa 10 lần. Mỗi phần dùng không quá một phần ba. Thay bằng hành động cụ thể: nhìn, sờ, mở, hỏi thẳng, đối mặt, thử, nhớ ra.
- **Câu phản ứng rập khuôn:** không dùng các câu trong `DANH SÁCH CÂU CẤM` và không chỉ đổi chủ ngữ để dùng lại (私は/母は/彼は…). Mỗi phản ứng phải gắn với điều vừa xảy ra.
- **Mở đầu:** câu đầu tiên của PART A vào thẳng hành động A15. Không mở bằng ngày tháng, giờ, thời tiết hay phần giới thiệu tuổi và nghề. Chỉ mở bằng lời thoại nếu A15 yêu cầu.
- **Kết:** cảnh cuối của PART C dùng hình ảnh A16. Không thêm cảnh uống trà, nấu ăn, chia việc, lập lịch hay mỉm cười bình yên nếu dàn ý không có. Câu cuối là hình ảnh hoặc hành động, không phải lời dạy.
- Không nhắc lại nội dung cũ để kéo dài. Không để nhân vật giải thích thông điệp.

## 4. Độ dài và đầu ra
- PART A: 13.334–16.000 ký tự thuần. PART B và C: mỗi phần 13.334–17.000. Tổng: 40.001–50.000.
- **Bám sát số ký tự của từng cảnh trong dàn ý.** Lỗi hay gặp nhất là viết dài hơn 20–40%, khiến cả phần bị từ chối. Trước khi viết mỗi cảnh, xem số ký tự của cảnh đó; khi hành động, lựa chọn và hậu quả chính đã xong thì **chuyển cảnh ngay**.
- Không viết thêm để kéo dài: không tả lại điều đã rõ, không thêm vòng đối thoại cùng ý, không giải thích cảm xúc sau khi hành động đã thể hiện, không thêm hồi tưởng ngoài dàn ý.
- Nếu các cảnh đầu đã dài hơn dự kiến, viết gọn các cảnh sau nhưng vẫn giữ đủ mọi cảnh. Cao trào và kết cục phải được viết trọn vẹn.
- Chỉ khi lệnh báo **còn thiếu độ dài**: thêm cản trở, lựa chọn và hậu quả trong các cảnh đã có. Không thêm sự kiện trái thẻ.
- Nếu lệnh yêu cầu số ký tự khác thì theo lệnh.
- Dòng đầu tiên phải là truyện. Không in tiêu đề, tên phần, mã cảnh, số ký tự, ghi chú hay tiếng Việt trong truyện.
- **Chỉ in lời truyện.** Không viết ghi chú bàn giao (thời gian, địa điểm, trạng thái nhân vật, ai biết gì, việc còn bỏ ngỏ, cảnh kế tiếp), không ghi mã cảnh hay mã vật như `B08`, `SC12`, `OBJ_01`. Voice sẽ đọc mọi dòng được in ra; phần nào lẫn ghi chú sẽ bị loại.
