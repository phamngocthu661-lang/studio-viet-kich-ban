# PADRE MX V5.2 — THIẾT KẾ ĐA DẠNG HÓA CÓ KIỂM SOÁT

## 1. Căn cứ từ V5.1/V4 được kiểm tra

App A V5.1 đặt Story DNA 8 trục trước outline, yêu cầu title + 7 Part outline + 8 macro beats + R1–R3 + evidence chain + prewriter gate và editor approve. `PADRE_MX_CREATIVE_DNA_V4.md` đang nêu 8 Primary DNA, 5 Story Mode, 5 Hook Pattern. Outline V4 có 7 Part và giới hạn phức tạp (thường tối đa 6 nhân vật có tên, 4 nơi, 3 đạo cụ cần theo dõi, một cơ chế giấy tờ trung tâm, các cảnh chính trong tối đa 6 ngày). V5.2 mở rộng *không gian thiết kế*, không xóa luật hoặc QA gốc.

## 2. Khung 80 trục

- CORE_CAUSAL_DNA: **16 trục**, trực tiếp ảnh hưởng bất công, tài sản, nguồn quyền, quyết định của cha và payoff.
- NARRATIVE_ARCHITECTURE: **14 trục**, ảnh hưởng cách tiết lộ/đổi nhận thức, đường căng thẳng, thời gian, điểm giữa, kết.
- WORLD_AND_CONTEXT: **18 trục**, nghề, vùng, cấu trúc nhà, kinh tế, lịch việc, phương tiện.
- SCENE_EXECUTION: **18 trục**, nhân chứng, hành vi, biểu tượng, chất liệu cảnh, lời thoại, cách cha sửa sai.
- RELATIONAL_COMPLEXITY: **10 trục**, quan hệ các con, thông gia, người con trung thực, vết thương cũ, hòa giải.
- RHYTHM_AND_PART_BALANCE: **4 trục**, số ngày diễn ra cảnh, trọng lượng Part, đối thoại và hồi tưởng.

**Không dùng 545 giá trị như 545 tình huống đã kiểm chứng.** Chúng là gợi ý để tổ hợp; độ mới thực chất là cặp bất công–chọn lựa–đảo chiều–hậu quả.

Mỗi seed tự chọn khoảng **26 trục có liên quan**, bao gồm trục core bắt buộc, điểm mở đầu/tiết lộ, bối cảnh nghề và một số trục cảnh. Không ép tất cả 80 trục vào cùng một truyện.

## 3. Ba vòng chọn ứng viên

1. Chọn quota nhánh, dạng cơ chế đang thiếu và các cặp trục hiếm trong 20/50/100/500 truyện gần nhất.
2. Rút 5–12 design seeds có thể truy xuất bằng random seed; bỏ tổ hợp sai quyền sở hữu/nhân quả/địa lý/tuổi. Với mỗi seed còn hợp lý, viết ít nhất **3 hướng concept thay đổi thực chất** (không chỉ đổi tên hay vật chứng).
3. So sánh mỗi concept với TOP 30–50 gần nhất trong title+outline ledger thực, gồm: `betrayal`, `actual owner and legal power`, `father decision`, `antagonist countermove`, `evidence`, `payoff`, 8 macro beats và R1–R3. Phải xác nhận gần nhất khác nhau ở ít nhất 3–4 trục CAUSAL, không dựa vào đổi cảnh hoặc nghề.

`RESERVED_CONCEPT` ngay khi chọn, kể cả khi chưa ra Writer. Nhờ vậy hai AI chạy song song không được vô tình chọn cùng một DNA.

## 4. Hàm chọn ưu tiên — đề xuất, chưa hiệu chuẩn

Chặn P0/logic và hard triple trước, sau đó dùng thang định hướng:

- Core causal novelty: 35 điểm.
- Beat/revelation novelty: 25 điểm.
- Nhân vật + lựa chọn đạo đức + cảm xúc: 20 điểm.
- Ít bị bão hòa trong portfolio: 10 điểm.
- Tính Mexico, sản xuất được và kiểm soát pháp lý: 10 điểm.

Ngưỡng xác định bằng bộ cặp gán nhãn thật (200–400 cặp) và điều chỉnh; **không đồng nhất điểm với phần trăm nội dung trùng**.

## 5. Diversity budget và quota

Tham khảo vận hành: 55% concept thuộc thế giới và cách kể cốt lõi đã biết nhưng đổi cơ chế thật; 30% lân cận với áp lực nhân quả mới; 15% thăm dò kết cấu mới vẫn đúng bản sắc PADRE MX. Đây là tỷ lệ thí nghiệm, không phải công thức viral và không thay quota nhánh A/B/C/D/E/F.

Chống lạm dụng cùng một `father_decision`, `evidence_origin`, `payoff`, `revelation_order` trên các cửa sổ 20/50/100/500 truyện. Nếu một nhóm bão hòa, **ưu tiên phát minh cơ chế mới thật** thay vì đổi từ khóa.

## 6. Không thể random những thứ này

1. Quyền chủ sở hữu, điều khoản hợp đồng, thời điểm thừa kế.
2. Mốc thời gian, di chuyển, năng lực nhân vật, quyền hạn notario/cơ quan.
3. Nguồn vật chứng, quyền truy cập, sự nhất quán người kể ngôi thứ nhất.
4. Xác suất kết quả: không có may mắn deus ex machina, không bệnh hiểm nghèo/tử vong phục vụ cú twist, không tài sản ẩn bất ngờ.
5. Title và phần canon đã khóa trong handoff SHA khi sang App B.

## 7. Không gian biến thiên hợp lý giữa hai ứng dụng

**Stage A được phép:** đổi nhánh con, cấu trúc quan hệ, động cơ, cơ chế phản bội, lý do cha chịu đựng, điểm yếu, tài sản thật, lựa chọn đạo đức, loại chứng cứ, thứ tự reveal, kết cục, chính trị gia đình. Phải làm trước khi TITLE/OUTLINE được duyệt và có thể phải đổi title nếu lời hứa không còn khớp.

**Stage B chỉ được phép:** đổi góc nhìn chi tiết cảm giác của các cảnh đã duyệt, cách chuyển cảnh, phong cách đối thoại và nhịp nội tâm; không phát minh vật chứng, nhân vật mới quyết định vụ việc, bước pháp lý mới hay twist mới sau khi canon đã khóa.

## 8. Gợi ý kiểm định chống trùng nhiều tầng

1. Title lexical/canonical duplicate.
2. Canonical DNA collision: cùng cơ chế + quyền lực + quyết định + payoff.
3. Trùng biến cố macro: 8 nút lựa chọn/biến cố, so bằng graph/semantic alignment.
4. Trùng 7 Part function + scene beats (đặc biệt nơi chứng cứ xuất hiện).
5. Trùng tình huống và thoại ở mức cảnh / văn bản dài (chỉ thực hiện được nếu có toàn văn).
6. Tần suất mô-típ / high-value prop / ending trong rolling portfolio.
7. Reviewer đối chiếu những cặp khó; không tự PASS nếu thiếu dữ liệu.

## 9. Bẫy tổ hợp

Ví dụ tổ hợp `thừa kế + hợp đồng đã hết hạn + cha bán quyền của công ty + notario ra lệnh trục xuất` là vô lý. Chỉ có phép random và filter không đủ cứu nó. AI Story Architect phải *suy ra một mô hình kinh tế và quyền sở hữu đúng*, sau đó loại các yếu tố trái mô hình. Không thay thế kiểm chứng luật bang bằng danh mục tag.

Tương tự, một cốt truyện giả được đổi `chiếc ghế → hộp thư → tạp dề` vẫn là cùng một plot; chỉ thay đổi một cảnh **nếu hành động trong cảnh đó dẫn đến quyết định mới và hậu quả khác**.

## 10. Mục tiêu 10.000 — cách triển khai thật

- `DIVERSITY_AXES_80.json` là seed library; không phải kho 10.000 plot hợp lệ. Một công thức hữu hạn sẽ cạn dần tổ hợp cốt lõi và bị trùng ngữ nghĩa.
- Cứ mỗi 100–200 script, nhóm kiểm định phải phân tích cặp trùng, bổ sung cơ chế chính mới từ thực nghiệm, thẩm định tính khả thi và thêm code có định nghĩa ổn định.
- Kiểm soát *hard triple collision* bằng mã **cụ thể**, ví dụ thay vì `father_says_no` thì `father_refuses_uncontracted_guarantee_at_renewal`.
- Không tự động coi những code dài khác nhau là logic khác nhau: semantic reviewer phải xem mô tả hành động/đảo chiều.
- Trước khi đặt mục tiêu <20–30%, cần hiệu chuẩn tập kiểm thử bởi 2 biên tập viên để điểm proxy có ý nghĩa so với trùng truyện thực sự.

## 11. Ghi vào hồ sơ và handoff

Bổ sung vào `candidate.json` trước Stage A Gate:

```json
{
  "diversity_engine_version":"5.2.0",
  "diversity_seed_id":"V52-SEED-00001",
  "seed_value":20261204,
  "design_axes_selected":{"narrative_mode":"narrative_mode__01"},
  "structural_novelty_claim":"Nêu 4 khác biệt thuộc cơ chế/nghĩa, không dùng khác tên địa danh",
  "realism_reject_reasons":[],
  "closest_story_ids":[],
  "portfolio_coverage":"NOT_VERIFIED_UNLESS_TRUE",
  "causal_validation_status":"NEEDS_HUMAN_AND_QA_REVIEW"
}
```

Các trường này không thể thay được `story_dna` 8 trường, 8 causal beats, evidence_chain, blueprint check, original gate report, editor approval và handoff SHA hiện có.

## 12. Test vận hành

Chạy 100 seeds và xác nhận quota đúng, không trùng hard triple nội bộ; thử thêm 500 seeds để kiểm tra khả năng lọc dưới bão hòa. Đề xuất bản kiểm thử quan trọng hơn: tạo 50 concept đầy đủ từ 50 seed, nhờ 2 biên tập viên chấm độc lập từng cặp gần nhất, thống kê số bị loại trước Writer.

Nếu random seed dẫn tới tình huống vô lý, ghi `INCOMPATIBLE_COMBINATION` và yêu cầu phát triển lại; **không được tùy tiện bỏ quyền tài sản hoặc thay ending trong Stage B**.
