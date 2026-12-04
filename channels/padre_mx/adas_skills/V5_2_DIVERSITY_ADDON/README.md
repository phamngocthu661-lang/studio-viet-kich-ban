# PADRE MX V5.2 — CONTROLLED DIVERSITY ADD-ON

**Chức năng:** Thư viện **80 trục / 545 lựa chọn gợi ý**, mỗi seed chọn khoảng **26 trục có liên quan**, bộ chọn seed có khả năng tái lập, cùng hợp đồng tích hợp cho ứng dụng A (Title + Outline) và B (Writer + QA).

## Đọc trước

- Đây là **ADD-ON V5.2**, KHÔNG thay thế bộ V5.1 gốc. Không được ghi đè trực tiếp các skill mà chưa kiểm thử tương thích.
- Bộ chọn Python chỉ sinh **DESIGN SEED**, không phải title, outline hay kịch bản. `SEED_ONLY_NOT_AUDITED` không có quyền vào Writer.
- Với một seed, ứng dụng A phải phát triển 3–5 **concept có nhân quả riêng**, kiểm tra quyền sở hữu và vật chứng, tìm các truyện gần nhất trong ledger, sau đó mới chọn concept.
- 80 trục **không được random độc lập**. Nhóm core phải suy luận theo nhánh và quyền lực hợp pháp; các lựa chọn ở tầng ngữ cảnh/cảnh chỉ làm phong phú một cốt truyện đã hợp lý.
- Không dùng số lượng tổ hợp toán học để tuyên bố có 10.000 kịch bản nguyên bản. Có cùng nhóm cơ chế phản bội + quyết định cha + hậu quả thì phải so ngữ nghĩa, dù code khác.

## Các file

- `DIVERSITY_AXES_80.json`: danh mục 80 trục với 545 giá trị gợi ý.
- `diversity_seed_sampler.py`: chọn seed theo quota A–F, seed tái lập, ưu tiên tag hiếm, không lặp khóa cơ chế sơ bộ trong batch.
- `V5_2_ARCHITECTURE_AND_RULES.md`: tài liệu thiết kế kiểm soát đa dạng hóa và gate.
- `PROMPT_APP_A_DIV_SELECTION.md`: prompt tích hợp vào Stage A.
- `RULES_APP_B_SCENE_VARIATION.md`: ràng buộc Stage B — không phá canon.
- `TEST_100_SEEDS.jsonl` và `.report.json`: 100 DESIGN SEED mẫu đã kiểm tra cơ cấu nhánh; không phải 100 truyện đã duyệt.

## Lệnh chạy

Từ thư mục này:

```bash
python diversity_seed_sampler.py --count 50 --seed 20261204 --output my_seeds.jsonl
python diversity_seed_sampler.py --count 100 --seed 21 --portfolio approved_story_dna.jsonl --output my_100_seeds.jsonl
```

Portfolio JSONL nên chứa `diversity_profile` gồm các code đã được thẩm định. Khi không có portfolio, tool ghi `NO_PORTFOLIO_PROVIDED` và **không chứng nhận trùng toàn danh mục**.

`--count` giới hạn 500 seed/lượt. Khi khóa ba cơ chế cốt lõi đã hết tổ hợp đáng tin, tool dừng và bắt buộc mở rộng taxonomy dựa trên những cơ chế mới thực sự, chứ không hạ chuẩn chống trùng. Batch thử nghiệm 100 seed có đúng quota 25/20/20/15/10/10 và không trùng khóa sơ bộ nội bộ.

## Tích hợp

**Ứng dụng A:** thêm các tài liệu vào references (không xóa title / outline skill cũ). Chạy seed sampler, phát triển concept, so trùng qua V5.1 `pmx_stage_gate.py`, chạy blueprint V4, yêu cầu duyệt thủ công và tạo handoff SHA.

**Ứng dụng B:** dùng `RULES_APP_B_SCENE_VARIATION.md` để làm giàu diễn đạt, cảnh, thoại theo canon đã được duyệt. Không tự thay Story DNA, đòn bẩy pháp lý, twist, order of facts hoặc kết thúc đã khóa. Dùng QA V4 và có thể bổ sung kiểm định trùng ở mức phân đoạn khi có corpus script thật.

**Chưa được tích hợp tự động vào V5.1:** đây là bộ add-on độc lập kèm hướng dẫn tích hợp, không phải bản cập nhật file ZIP cài đặt V5.1 hoặc lời hứa bảo đảm tỷ lệ trùng.
