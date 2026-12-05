# NHẬT KÝ TIẾN ĐỘ PHÁT TRIỂN — STUDIO VIẾT KỊCH BẢN TỔNG HỢP (`D:\STUDIO_VIET_KICH_BAN`)

## Phiên bản V2.0 — 04/12/2026: Hợp Nhất Nhật Drama + Ông Già Mexico (V5.2) & Khóa Key Dùng Chung
- **Kiến trúc hợp nhất tách biệt 2 kênh trên cổng `8900`:**
  - Giao diện chủ [`frontend/index.html`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/index.html) & [`frontend/shell.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/shell.js) gắn Bộ Chọn Kênh trên Topbar: **`🇯🇵 Key Nhật Drama`** (`nhat_drama`) và **`🇲🇽 Key Ông Già Mexico (V5.2)`** (`padre_mx`).
  - Cô lập hoàn toàn 2 engine viết kịch bản, từ khóa, kho lưu & `adas_skills` bên trong [`channels/nhat_drama/`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama) (cổng Chrome `9222..9231`, `GF(41)`, `40k–50k ja-JP`) và [`channels/padre_mx/`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx) (cổng Chrome `9232..9246`, PADRE MX V5.2 `80` trục, `70k–80k es-MX`, QA Step 4–5 toggle, `THUMBNAIL-NENXANH.png` 9:16).
  - Tab 2 (`Check Trùng 9router & Chia Khung Folder`) hỗ trợ đủ 3 khung phân loại (`<= 20%`, `21–35%`, `> 35%`), kiểm trùng Dàn Ý `<= 30%`, và `Chia Lại Thư Mục Theo Ngưỡng Mới (0 tốn lượt AI)` độc lập cho từng kênh.
  - Điều phối qua [`backend/server.py`](file:///D:/STUDIO_VIET_KICH_BAN/backend/server.py) bằng header `X-Studio-Channel` / `?channel=` và [`frontend/channel_bridge.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/channel_bridge.js).
- **Khóa Bảo Mật Key dùng chung với App Render (`D:\STUDIO_RENDER_TONG_HOP`):**
  - Tích hợp [`shared/shared_license.py`](file:///D:/STUDIO_VIET_KICH_BAN/shared/shared_license.py) (`UnifiedLicenseManager`): hỗ trợ Key `STUDIO-...` (mở cả 2 kênh trên cả 2 App), `DRAMA-...` (mở Nhật Drama cả 2 App), `MEXICO-...` (mở Mexico cả 2 App), lưu ví đa key & đồng bộ chéo tại `%LOCALAPPDATA%\StudioTongHop\license_state.json`.
  - Công cụ cấp Key Admin biên dịch sẵn: [`Quan_Ly_Cap_Key_Studio_Tong_Hop.exe`](file:///D:/STUDIO_ADMIN_KEYGEN/Quan_Ly_Cap_Key_Studio_Tong_Hop.exe).
- **Kiểm định & Test đã chạy:**
  - `node --check` trên `shell.js`, `channel_bridge.js`, `ui/nhat_drama/app.js`, `ui/padre_mx/app.js`: ĐẠT (`exit 0`).
  - `pytest tests/test_unified_writer.py`: **3/3 PASSED** trên cả Python `3.14.4` (`2.68s`) và Python `3.11.9` (`2.97s`).
  - `code_ontology_guard.py verify`: **`PASS`** (`70/70` file Python, 0 đứt gãy import).

## Cập nhật V2.0.1 — 04/12/2026: Siết Khóa Cứng Màn Hình Bản Quyền & Chặn 100% API Chưa Có Key
- **Frontend Hard Lock Gate ([`frontend/index.html`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/index.html) & [`frontend/shell.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/shell.js)):**
  - Thêm màn hình khóa cứng `#channel-lock-gate.show` mặc định che toàn bộ vùng làm việc ngay khi tải trang; hai iframe kênh mặc định để `src="about:blank"` (`data-src="/ui/..."`) chỉ nạp giao diện thật sau khi kênh tương ứng được kích hoạt hợp lệ.
  - Ẩn nút đóng & chặn phím `ESC` khi chưa mở khóa kênh đang chọn; đồng bộ tự động mỗi `3s` và khi focus cửa sổ với App Render.
- **Backend Middleware ([`backend/server.py`](file:///D:/STUDIO_VIET_KICH_BAN/backend/server.py)):**
  - Bổ sung middleware `enforce_channel_license_and_cache` chặn `HTTP 403` toàn bộ `/api/*` nghiệp vụ (bao gồm `/api/chatgpt/open-login`, `/api/gemini/open-login`, `/api/adas/*`, `/api/projects/*`, `/api/cluster/*`, `/api/title-engine/*`) khi chưa kích hoạt Key đúng kênh, và đóng WebSocket `/ws/status` (`1008`) nếu chưa mở khóa.
- **Kết quả kiểm thử V2.0.1:**
  - `pytest tests/test_unified_writer.py`: **3/3 PASSED** (`2.72s`, Python `3.11.9`).
  - `code_ontology_guard.py verify`: **`PASS`** (`70/70` file Python).

## Cập nhật V2.1.0 — 04/12/2026: Dùng Chung 5 Nick ChatGPT (Cổng 9222–9229) Giữa 2 App & Làm Sạch Profile
- **Module ChatGPT Dùng Chung ([`shared/shared_chatgpt_profiles.py`](file:///D:/STUDIO_VIET_KICH_BAN/shared/shared_chatgpt_profiles.py)):**
  - Thống nhất 5 tài khoản `acc_1..acc_5` (`9222, 9223, 9224, 9228, 9229`) trỏ về `D:\STUDIO_CHATGPT_PROFILES` (`STUDIO_SHARED_CHATGPT_DIR` khi test) và registry `%LOCALAPPDATA%\StudioTongHop\chatgpt_profiles_registry.json`.
  - Đồng bộ trạng thái tab đang chạy liên tiến trình qua `SharedActiveTabMap` (`shared_active_tabs.json`) để App Viết Kịch Bản và App Render không dọn nhầm tab đang mở của app kia; giữ hàm `has_existing_chrome_data` & wrapper `_has_existing_chrome_data` tương thích ngược.
- **Client & Giao Diện 2 Kênh ([`channels/nhat_drama/backend/chatgpt_web_client.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/chatgpt_web_client.py), [`channels/padre_mx/backend/chatgpt_web_client.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/chatgpt_web_client.py), [`channels/padre_mx/backend/gemini_web_client.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/gemini_web_client.py)):**
  - Chuyển cả Writer Nhật & Writer Mexico sang 5 profile & port dùng chung (`9222–9229`), bỏ kế thừa cookie/profile từ app cũ, giữ riêng profile `GEMINI_*` theo kênh; cập nhật nhãn cổng giao diện trên [`frontend/ui/nhat_drama/index.html`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/nhat_drama/index.html) & [`frontend/ui/padre_mx/index.html`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/padre_mx/index.html).
- **Kết quả kiểm thử V2.1.0:**
  - `pytest tests/test_unified_writer.py`: **4/4 PASSED** (`2.60s`, Python `3.11.9`).
  - `code_ontology_guard.py verify`: **`PASS`** (`71/71` file Python).

## Cập nhật V2.1.1 — 04/12/2026: Sửa Lỗi `send_prompt_and_wait(timeout=...)` & Bảo Vệ Kho Trống Cluster Mexico
- **Sửa lỗi tham số `timeout` vs `timeout_sec`:**
  - Chuyển toàn bộ lời gọi sai `timeout=` sang `timeout_sec=` trong [`channels/padre_mx/backend/adas_script_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/adas_script_engine.py), [`story_diversity.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/story_diversity.py) và [`title_research_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/title_research_engine.py).
  - Bổ sung tham số mặc định tương thích ngược `timeout: Optional[int] = None` vào `send_prompt_and_wait` tại cả 4 client ([`padre_mx/chatgpt_web_client.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/chatgpt_web_client.py), [`padre_mx/gemini_web_client.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/gemini_web_client.py), [`nhat_drama/chatgpt_web_client.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/chatgpt_web_client.py), [`nhat_drama/gemini_web_client.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/gemini_web_client.py), kèm `lock_thinking_medium=True` cho `nhat_drama/gemini_web_client.py`).
- **Bảo vệ kho trống tại [`channels/padre_mx/backend/cluster_classifier.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/cluster_classifier.py):**
  - `start_check_and_classify_async` kiểm tra sớm `scan_kho_scripts`, trả thông báo thân thiện (`ok=False`) khi `projects_kho` chưa có kịch bản `>= 1.500` ký tự thay vì sinh traceback vào `error_diagnostic.log`.
- **Kết quả kiểm thử V2.1.1:**
  - `pytest tests/test_unified_writer.py`: **5/5 PASSED** (`2.85s`, Python `3.11.9`).
  - `code_ontology_guard.py verify`: **`PASS`** (`71/71` file Python).

## Cập nhật V2.1.2 — 04/12/2026: Sửa Ghi/Nạp Timestamp Traceback Log & Lưu Trữ Log Cũ Trước Bản Sửa
- **Sửa `_load_recent_logs_from_disk()` & `log()` tại [`channels/padre_mx/backend/logger_service.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/logger_service.py) và [`channels/nhat_drama/backend/logger_service.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/logger_service.py):**
  - Các dòng `    | Traceback...` kế thừa đúng `ts`, `level` và `category` của dòng lỗi gốc (`last_ts`) thay vì bị đóng dấu giờ khởi động app hiện tại khi nạp lại.
  - Chặn `pytest` ghi log giả vào thư mục `logs/` thật của sản phẩm bằng `PYTEST_CURRENT_TEST`, đồng thời chuyển các log lỗi cũ (`16:20` / `16:27`) sang thư mục lưu trữ `logs/archive_pre_fix/`.
- **Kết quả kiểm thử V2.1.2:**
  - `pytest tests/test_unified_writer.py`: **6/6 PASSED** (`3.06s`, Python `3.11.9`).
  - `code_ontology_guard.py verify`: **`PASS`** (`71/71` file Python).

## Cập nhật V2.1.2-UNIFIED (OTA Sync) — 04/12/2026: Đồng Bộ GitHub Public & OTA Ký Ed25519 + Script Update Cả 2 App
- **Hệ Thống OTA Ký Ed25519 Dùng Chung ([`shared/shared_ota.py`](file:///D:/STUDIO_VIET_KICH_BAN/shared/shared_ota.py), [`version.json`](file:///D:/STUDIO_VIET_KICH_BAN/version.json)):**
  - Hợp nhất logic xác thực chữ ký Ed25519 + kiểm tra SHA256 từng file + `build_install_plan` quản lý đầy đủ `backend/`, `frontend/`, `shared/`, `channels/`, `tests/` và khóa bảo vệ dữ liệu người dùng, `config.json`, license, profiles, models và junction/symlink.
  - Bổ sung CLI `extract`, `verify`, `install` phục vụ batch updater ngoại tuyến lẫn in-app API (`/api/update/status`, `/api/update/check`, `/api/update/apply`).
- **Nối API & Giao Diện Topbar ([`backend/server.py`](file:///D:/STUDIO_VIET_KICH_BAN/backend/server.py), [`frontend/index.html`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/index.html), [`frontend/shell.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/shell.js)):**
  - Thêm nút kiểm tra & cập nhật từ GitHub `phamngocthu661-lang/studio-viet-kich-ban` ngay trên thanh topbar ứng dụng.
- **Tự Động Cập Nhật & Bảo Mật GitHub ([`.gitignore`](file:///D:/STUDIO_VIET_KICH_BAN/.gitignore), [`Cap_Nhat_Nhanh.bat`](file:///D:/STUDIO_VIET_KICH_BAN/Cap_Nhat_Nhanh.bat), [`Cap_Nhat_Ca_2_App.bat`](file:///D:/STUDIO_VIET_KICH_BAN/Cap_Nhat_Ca_2_App.bat)):**
  - Tải & xác thực chữ ký cả 2 app trước khi dừng tiến trình (`8900`/`8899`), cài đặt an toàn và tự mở lại đồng thời cả 2 ứng dụng.
  - `.gitignore` & `ADMIN_KEYGEN/push_update_github.py` chặn tuyệt đối khóa ký `.pem`, API keys (`sk-`), `.local_api_token`, `ADMIN_KEYGEN/`, `config.json`, `projects_kho/`, `logs/` và profiles.

## Cập nhật V2.1.3-UNIFIED — 04/12/2026: Sửa Lỗi Kho Hạt Giống V5.2, Guard Kho Trống Nhật & Favicon Console
- **Sửa lỗi `AttributeError: 'list' object has no attribute 'values'` tại [`channels/padre_mx/backend/title_research_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/title_research_engine.py):**
  - `get_seed_catalog()` hỗ trợ chuẩn danh sách 80 trục V5.2 dạng `list` lẫn `dict`, khôi phục 200 OK cho `GET /api/title-engine/seeds` trên kênh Mexico.
- **Đồng bộ Guard Kho Trống tại [`channels/nhat_drama/backend/cluster_classifier.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/cluster_classifier.py) & [`channels/padre_mx/backend/cluster_classifier.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/cluster_classifier.py):**
  - Chặn ngay `start_check_and_classify_async()` và `start_check_outlines_async()` trả HTTP 400 sạch nếu kho kịch bản hoặc dàn ý trống.
- **Khắc phục 404 `/favicon.ico` tại [`frontend/index.html`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/index.html):** giúp trình duyệt đạt 0 console errors.

## Cập nhật V2.1.4-UNIFIED — 04/12/2026: Tối Ưu Portable Máy Khách Hàng, Auto-Python Launcher & Cô Lập Test
- **Portable Launcher & Auto-Python Runtime ([`Chay_Viet_Kich_Ban_Tong_Hop.bat`](file:///D:/STUDIO_VIET_KICH_BAN/Chay_Viet_Kich_Ban_Tong_Hop.bat), [`Chay_9router.bat`](file:///D:/STUDIO_VIET_KICH_BAN/Chay_9router.bat), [`Cap_Nhat_Nhanh.bat`](file:///D:/STUDIO_VIET_KICH_BAN/Cap_Nhat_Nhanh.bat), [`Cap_Nhat_Ca_2_App.bat`](file:///D:/STUDIO_VIET_KICH_BAN/Cap_Nhat_Ca_2_App.bat), [`main.py`](file:///D:/STUDIO_VIET_KICH_BAN/main.py)):**
  - Thay đường dẫn cứng `D:\STUDIO_VIET_KICH_BAN` và `C:\Users\hungp\...` bằng `%~dp0`, dò tự động `python_path.txt` -> `.venv` -> `%LOCALAPPDATA%\Programs\Python\Python311` -> `Program Files` -> `py -3.11` -> `PATH`; bổ sung `_ensure_preferred_python_runtime()` trong `main.py` và tắt tiến trình theo `--port 8900`.
- **Module Đường Dẫn Di Động & Bảo Vệ File Cấu Hình ([`shared/shared_paths.py`](file:///D:/STUDIO_VIET_KICH_BAN/shared/shared_paths.py), [`shared/shared_chatgpt_profiles.py`](file:///D:/STUDIO_VIET_KICH_BAN/shared/shared_chatgpt_profiles.py), `adas_script_engine.py`, `tests/test_unified_writer.py`):**
  - Tự động fallback ChatGPT profile root sang `%LOCALAPPDATA%\StudioTongHop\STUDIO_CHATGPT_PROFILES` khi máy khách không có ổ `D:\`.
  - Bổ sung `resolve_portable_dir()` tự khôi phục về thư mục hiện tại của app khi phát hiện đường dẫn cũ/ổ đĩa không tồn tại/rác `pytest`, đồng thời chặn test ghi đè `storage_paths.json` thật và dọn `value="C:\Users\hungp\Downloads\TES"` trên UI Mexico (`frontend/ui/padre_mx/index.html`).
- **Bảo Vệ Cache OTA ([`shared/shared_ota.py`](file:///D:/STUDIO_VIET_KICH_BAN/shared/shared_ota.py), [`.gitignore`](file:///D:/STUDIO_VIET_KICH_BAN/.gitignore)):** bổ sung `cache/`, `*.nut` vào vùng bảo vệ OTA & Git ignore.

## Cập nhật V2.1.5-UNIFIED — 04/12/2026: Bổ Sung Bộ Cài Đặt Khách Hàng Độc Lập (`STUDIO_Viet_Kich_Ban_Tong_Hop_Bo_Cai.zip`)
- **Trình cài đặt 1-Click cho máy mới ([`Cai_Dat_May_Moi.bat`](file:///D:/STUDIO_VIET_KICH_BAN/Cai_Dat_May_Moi.bat), [`install_setup.py`](file:///D:/STUDIO_VIET_KICH_BAN/install_setup.py), [`requirements.txt`](file:///D:/STUDIO_VIET_KICH_BAN/requirements.txt), [`HUONG_DAN_CAI_DAT_KHACH_HANG.txt`](file:///D:/STUDIO_VIET_KICH_BAN/HUONG_DAN_CAI_DAT_KHACH_HANG.txt)):**
  - Tự động gỡ Mark-of-the-Web, cài Python 3.11.9 nếu máy khách chưa có và chỉ cài bộ gói nhẹ (`fastapi`, `uvicorn`, `websockets`, `cryptography`, `Pillow`, `playwright`, `yt-dlp`) mà không kéo 3 GB PyTorch CUDA.
  - Đóng gói tách biệt ra `D:\STUDIO_Viet_Kich_Ban_Tong_Hop_Bo_Cai.zip` kèm `Studio_Viet_Kich_Ban.exe`, loại bỏ 100% file riêng tư (`license*`, `config.json`, `saved_ideas.json`, `BROWSER_PROFILE*`, `ADMIN_KEYGEN`, `.git`).

## Cập nhật V2.1.6-UNIFIED — 05/12/2026: Sửa Lỗi `StoryCardError` Chặn Luồng Viết Dàn Ý Từ Kho Tiêu Đề Tab 3 Trên Máy Khách
- **Khắc phục triệt để lỗi `[N0026] Ý tưởng này chưa có Thẻ truyện nên không thể bảo đảm không trùng` ([`channels/nhat_drama/backend/adas_script_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/adas_script_engine.py), [`channels/nhat_drama/backend/title_research_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/title_research_engine.py)):**
  - Trên máy khách cài mới (không mang theo `channels/nhat_drama/config.json` chứa `"require_story_card": false`), `require_story_card()` mặc định là `True` trong khi `push_titles_to_outlines()` đẩy các tiêu đề đã qua kiểm trùng 4 tầng từ Tab 3 (`N0001..`) sang Tab 1 bằng `title_engine_story_id` / `title_handoff_context` / `title_handoff_22_fields.txt` thay vì V2 `story_card_id`, dẫn đến việc toàn bộ danh sách `N0001..N0200` bị chặn `StoryCardError` trước khi chạy STEP 3 Dàn Ý.
  - Bổ sung `ADASScriptEngine.is_verified_title_engine_or_existing_idea()` nhận diện các ý tưởng hợp lệ từ Kho Tiêu Đề Tab 3 (cả ý tưởng mới đẩy lẫn các mã `N0001..` đã đẩy từ trước khi cập nhật) để cho phép chạy STEP 3 Dàn Ý bình thường, đồng thời vẫn giữ nguyên chốt chặn `StoryCardError` đối với ý tưởng nhập tay trơn chưa qua kiểm trùng.
  - Cập nhật `TitleResearchService.push_titles_to_outlines()` truyền đầy đủ `seed_card_id`, `seed_category`, `seed_elements_brief`, `style_id`, `mechanism_id` sang `idea_obj`.
- **Kiểm thử hồi quy tự động ([`tests/test_unified_writer.py`](file:///D:/STUDIO_VIET_KICH_BAN/tests/test_unified_writer.py)):**
  - Bổ sung `test_nhat_drama_title_engine_pushed_ideas_bypass_story_card_gate` mô phỏng máy khách sạch (`require_story_card() == True`), xác minh cả ý tưởng mới đẩy (`N0001`) lẫn ý tưởng cũ trước cập nhật (`N0002`) đều chạy STEP 3 tạo `step3_architecture.txt` thành công trong khi ý tưởng nhập tay (`MANUAL01`) vẫn bị chặn `StoryCardError`.

## Cập nhật V2.1.7-UNIFIED — 05/12/2026: Hiển Thị Trực Tiếp & Thông Báo Tiến Độ Viết Dàn Ý Trong Kho Kịch Bản (Tab 1 & Tab 2)
- **Khắc phục lỗi chết polling & mất đồng bộ trạng thái Dàn Ý ở Backend ([`channels/nhat_drama/backend/adas_script_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/adas_script_engine.py), [`channels/padre_mx/backend/adas_script_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/adas_script_engine.py)):**
  - Nhật Drama: `start_run_ideas_async()` phát `_emit(status="running", ...)` và gán trạng thái xếp hàng `RUNNING` ngay lập tức trước khi luồng nền mở Chrome, tránh `pollWriteStatus()` tự tắt ngay giây đầu tiên; tách thông báo hoàn tất riêng cho chế độ `only_outline=True` và cập nhật thanh `%` theo từng mã xong Dàn Ý.
  - Sửa `_reconstruct_idea_from_project_dir()` & `_sync_projects_disk_state()` nhận diện `step3_architecture.txt` chuẩn xác để không ghi đè thành `SAVED_READY` hay bỏ sót dự án chỉ mới xong Dàn Ý.
  - Ông Già Mexico: cập nhật `RUNNING` / `OUTLINE_READY` + `current_step` khi xếp hàng, viết Dàn Ý và khi khôi phục từ ổ đĩa.
- **Hiển thị Dàn Ý trong Kho Kịch Bản Tab 1 & Tab 2 ([`frontend/ui/nhat_drama/index.html`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/nhat_drama/index.html), [`frontend/ui/nhat_drama/app.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/nhat_drama/app.js), [`frontend/ui/padre_mx/index.html`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/padre_mx/index.html), [`frontend/ui/padre_mx/app.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/padre_mx/app.js), `cluster_classifier.py`):**
  - Tab 1 thêm bộ lọc nhanh `⏳ Đang Chạy` và `🧩 Đã Xong DY`, dải thông báo `#ideas-live-banner` ngay đầu bảng, badge nổi bật & ưu tiên đưa dòng đang chạy lên đầu cùng vòng kiểm tra nền tự bắt trạng thái.
  - Bổ sung `outline_items` trong `get_inventory_summary()` và tab/banner `📝 Dàn Ý Có Trong Kho` ngay tại Tab 2 để xem tức thì các Dàn Ý đã xong trước khi chạy Check Trùng 9router.
- **Kiểm thử ([`tests/test_unified_writer.py`](file:///D:/STUDIO_VIET_KICH_BAN/tests/test_unified_writer.py)) & Playwright UI:**
  - Bổ sung `test_outline_running_and_completed_visibility_across_both_channels` (10/10 pytest PASSED) và smoke test Playwright headless trên cả Tab 1 & Tab 2 của 2 kênh (0 lỗi JS console).

## Cập nhật V2.1.8-UNIFIED — 05/12/2026: Sửa Lỗi Tab 2 Check Trùng Dàn Ý Báo "Không Có Dàn Ý Nào" Khi Tab 1 Đã Xong Dàn Ý
- **Nguyên nhân gốc 1 — Bộ lọc file kịch bản nhầm file phụ trợ & ngưỡng kích thước (`cluster_classifier.py` Nhật & Mexico + `adas_script_engine.py` Nhật):**
  - `_find_script_file()` trước đây chưa loại trừ các file handoff/báo cáo (`title_handoff*`, `title_*`, `step4*`, `step6*`, `blueprint*`, `timestamps*`, `trang_thai*`, `bao_cao*`, `tom_tat*`, `cau_sao*`, tên chứa `handoff`/`outline`/`prompt`/`audit`) và ở Nhật chưa kiểm tra mật độ ký tự tiếng Nhật cho nhánh fallback `.txt`. Do đó dự án mới xong Dàn Ý kèm file phụ trợ Latin >= 3.000B (`>= 2.000B` ở Mexico) bị phân nhầm sang `existing_script` thay vì `new_outline`, làm Tab 2 báo 0 Dàn Ý mới.
  - Đã mở rộng danh sách loại trừ ở cả [`channels/nhat_drama/backend/cluster_classifier.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/cluster_classifier.py) và [`channels/padre_mx/backend/cluster_classifier.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/cluster_classifier.py), bổ sung lọc tối thiểu `jp_chars >= 400 or len(sample_txt) >= 15000` cho fallback Nhật, hạ ngưỡng nhận diện `step3_architecture.txt` xuống `>= 500` byte đồng bộ giữa `scan_kho_outlines()` và [`channels/nhat_drama/backend/adas_script_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/adas_script_engine.py), đồng thời bỏ qua các thư mục có marker `.deleted_by_user`.
- **Nguyên nhân gốc 2 — Hiển thị Tab 2 khi chưa có báo cáo Check Trùng hoặc gặp báo cáo rỗng (`frontend/ui/nhat_drama/app.js`, `frontend/ui/padre_mx/app.js`):**
  - Khi bấm `🧩 2. Check Trùng Dàn Ý` (`#btn-go-check-outlines`) hoặc chọn lọc `outline_report`/`all`, giao diện cũ chỉ đọc `latestOutlineReport.chi_tiet_bai` nên báo trống dù `latestOutlineItemsInKho` đang có Dàn Ý.
  - Đã cập nhật [`frontend/ui/nhat_drama/app.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/nhat_drama/app.js) và [`frontend/ui/padre_mx/app.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/padre_mx/app.js): chờ `refreshClusterSummary()` đồng bộ khi bấm chuyển từ Tab 1, bổ sung `_renderPendingOutlinesFallbackJP()` / `_renderPendingOutlinesFallbackMX()` hiển thị ngay danh sách Dàn Ý có trong kho cùng nút chạy nhanh `#btn-inline-check-outlines-jp` / `#btn-inline-check-outlines-mx` và cảnh báo nếu báo cáo cũ bị thiếu mã mới.
- **Kiểm thử hoàn chỉnh sau chỉnh sửa:**
  - Code Ontology `verify`: PASS (`76/76` file Python, 0 lỗi import, 100% tương thích ngược chữ ký).
  - Cú pháp JS (`node --check` trên cả 2 `app.js`): PASS.
  - `pytest tests/test_unified_writer.py -v`: `11 passed` (gồm regression test mới `test_scan_kho_outlines_ignores_long_handoff_and_detects_short_outlines`).
  - Playwright headless Chromium: đã bấm thực tế từ Tab 1 `Nhật Drama` (`N0001`) sang Tab 2 và kiểm tra Tab 2 `Ông Già Mexico` (`MX0001`), cả hai hiển thị đúng Dàn Ý trong kho + nút Check Trùng, `0` lỗi console/page.

## Cập nhật V2.1.9-UNIFIED — 05/12/2026: Sửa Lỗi "Đẩy & Chạy Luôn Dàn Ý" Tự Chạy Nhưng Không Hiển Thị Trong Kho Kịch Bản & Dàn Ý
- **Đồng bộ khóa ghi & tự phục hồi danh sách dự án ở Backend ([`channels/nhat_drama/backend/title_research_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/title_research_engine.py), [`channels/padre_mx/backend/title_research_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/title_research_engine.py), [`channels/nhat_drama/backend/adas_script_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/adas_script_engine.py), [`channels/padre_mx/backend/adas_script_engine.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/adas_script_engine.py), [`backend/server.py`](file:///D:/STUDIO_VIET_KICH_BAN/backend/server.py)):**
  - `push_titles_to_outlines()` ở cả 2 kênh nay giữ khóa `ideas_io_lock` / `_lock` của `ADASScriptEngine` xuyên suốt lúc đọc danh sách, cấp mã, tạo `idea_info.json`, bỏ đánh dấu xóa và lưu `saved_ideas.json` (kèm cập nhật `_last_disk_sync_ts`), tránh tuyệt đối tình trạng luồng chạy nền ghi đè mất các mã vừa đẩy.
  - `_update_idea_record()` và `start_run_ideas_async()` bên Nhật Drama tự nạp (upsert) bản ghi từ `idea_info.json` nếu `ma_id` chưa có trong `saved_ideas.json`; API `GET /api/adas/ideas` gọi `_sync_projects_disk_state()` (có debounce 6 giây + cache `mtime`) để luôn đồng bộ dự án mới trên ổ đĩa.
  - Đồng bộ ngưỡng đọc `step3_architecture.txt >= 500` byte tại 5 vị trí còn sót trong `adas_script_engine.py` (Nhật Drama) và 2 vị trí bên `padre_mx`; bổ sung trường `run_error` khi `run_outlines_now=True` nhưng luồng chưa khởi chạy được.
- **Sửa bộ lọc, tự chuyển tab & hiển thị tức thời trên Tab 1 ([`frontend/ui/nhat_drama/app.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/nhat_drama/app.js), [`frontend/ui/padre_mx/index.html`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/padre_mx/index.html), [`frontend/ui/padre_mx/app.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/padre_mx/app.js)):**
  - Khi bấm `⚡ Đẩy & Chạy Luôn Dàn Ý` (bổ sung thêm cả nút này ở Tab 3 `Ông Già Mexico`), giao diện tự chuyển về Tab 1, tự chuyển bộ lọc `#ideas-filter` từ mọi bộ lọc cũ (`outline_done`, `dispatched`, `done`, `awaiting_approval`...) sang `running_now` (`⏳ Đang Chạy`) hoặc `queue_pending`, cập nhật `#ideas-live-banner` kèm nút nhảy nhanh `⏳ Xem Mã Đang Chạy`, bỏ `alert()` chặn tiến trình polling và tự chuyển sang `outline_done` / `outline_ready` ngay khi viết xong Dàn Ý.
  - Ưu tiên thứ tự sắp xếp đầu bảng Tab 1: `RUNNING` -> mã mới chưa có Dàn Ý -> Đã xong Dàn Ý -> đã xong KB, tránh bị chìm xuống dưới 200 mã cũ; tự làm mới `refreshIdeas()` khi người dùng bấm tab Tab 1 hoặc khi chế độ `write_after` kích hoạt.
- **Kiểm thử sau chỉnh sửa:**
  - Code Ontology `verify`: PASS (`76/76` file Python); `node --check`: PASS trên cả 2 `app.js`.
  - `pytest tests/test_unified_writer.py -v`: **`12 passed`** (gồm test mới `test_push_and_run_outlines_visibility_and_sync_across_both_channels`).
  - Playwright Chromium headless: mô phỏng đang ở bộ lọc `outline_done` / `outline_ready`, qua Tab 3 bấm `#btn-te-push-and-run` trên cả `nhat_drama` (`ST-UI-JP-1` -> `N0001`) và `padre_mx` (`ST-UI-MX-1` -> `MX0001`), xác nhận tự chuyển Tab 1 + thấy ngay `N0001`/`MX0001` đang chạy rồi tự chuyển sang `outline_done`/`outline_ready` khi xong, `0` dialog chặn, `0` lỗi console/page.

## Cập nhật V2.2.0-UNIFIED — 05/12/2026: Phễu Chống Trùng Đa Tầng (300–3.000+ Bài), Khóa Lõi 50%, Fast-Fail 429 & Chuyển Nhanh 5 Nick ChatGPT Web
- **Module Phễu Chống Trùng Đa Tầng Dùng Chung ([`shared/shared_dedup_funnel.py`](file:///D:/STUDIO_VIET_KICH_BAN/shared/shared_dedup_funnel.py)):**
  - Tầng lọc ứng viên `$0` token `select_candidate_pairs()` hợp nhất Reciprocal Rank Fusion (RRF) 3 luồng: Embedding ngữ nghĩa đa ngữ CPU offline (`OfflineSemanticEmbedder` tải `Xenova/multilingual-e5-small` `model_quantized.onnx` + `tokenizer.json` vào `%LOCALAPPDATA%\StudioTongHop\models\multilingual-e5-small-onnx` ngoài thư mục Git và auto-fallback TF-IDF khi ngoại tuyến), TF-IDF trục lõi (`D1+D2+D3+core_spine`), TF-IDF toàn bộ (`D1..D10+title`), kèm chỉ mục đảo 8-gram nguyên văn (`scan_verbatim_8gram_overlaps`) và bộ đệm vector `embedding_cache.npz`.
  - Khóa Lõi Cốt Truyện (`compute_core_overlap_pct` + `pair_is_duplicate`): chặn riêng cặp có `(D1 + D2 + D3) >= 50%` ngay cả khi kẻ gian/AI đổi bối cảnh/vật chứng (`D6..D10 = 0`) làm tổng điểm tụt dưới `30%–35%`, vẫn tương thích ngược hoàn toàn với cache cũ thiếu `dims`/`core_pct`.
  - Bổ sung `backtest_prefilter_recall()` kiểm chứng Recall và `parse_429_reset_seconds()` / `resolve_retry_wait_or_fatal()` để cắt retry ngay khi gặp 429 dài hạn (`reset > 120s`) hoặc chờ chuẩn xác khi ngắn hạn (`<= 65s`).
- **Tối ưu Batch AI, Fast-Fail 429, Bỏ Giới Hạn 50 Dàn Ý & Hỗ Trợ 5 Nick ChatGPT Web Cả 2 Kênh:**
  - Cập nhật [`channels/nhat_drama/backend/nine_router_client.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/nine_router_client.py), [`channels/padre_mx/backend/nine_router_client.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/nine_router_client.py), [`channels/nhat_drama/backend/story_diversity.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/story_diversity.py) và [`channels/padre_mx/backend/story_diversity.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/story_diversity.py): tăng `PAIR_BATCH_SIZE = 8`, truyền `XƯƠNG_SỐNG` + `details_out` (`core_pct`, `dims`), ngắt nhanh 429 quota dài hạn hướng dẫn chuyển model/nick, và kích hoạt đầy đủ chế độ `use_nine_router=False` dùng 5 Nick ChatGPT Web ở kênh Mexico.
  - Cập nhật [`channels/nhat_drama/backend/cluster_classifier.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/cluster_classifier.py), [`channels/padre_mx/backend/cluster_classifier.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/padre_mx/backend/cluster_classifier.py), [`backend/server.py`](file:///D:/STUDIO_VIET_KICH_BAN/backend/server.py) và [`channels/nhat_drama/backend/server.py`](file:///D:/STUDIO_VIET_KICH_BAN/channels/nhat_drama/backend/server.py): bỏ giới hạn cắt 50 dàn ý (`OUTLINE_MAX_COMPARE_SCRIPTS = 5000`, `max_scripts=0` đối chiếu 100% kho), chuẩn hóa ghép cặp recheck theo khóa sắp xếp trong `_score_missing_pairs`, gắn cờ `core_blocked` và thêm API `POST /api/cluster/backtest`.
- **Nâng Cấp Giao Diện Tab 2 & Gói Cài Đặt An Toàn CUDA:**
  - Cập nhật [`frontend/ui/nhat_drama/index.html`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/nhat_drama/index.html), [`frontend/ui/nhat_drama/app.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/nhat_drama/app.js), [`frontend/ui/padre_mx/index.html`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/padre_mx/index.html), [`frontend/ui/padre_mx/app.js`](file:///D:/STUDIO_VIET_KICH_BAN/frontend/ui/padre_mx/app.js): thêm `#nr-provider-mode`, `#sel-cluster-mode`, `#inp-top-k`, `#inp-batch-size`, `#inp-core-lock`, mở `#inp-max-scripts` mặc định `0` (= 100% kho), hiển thị mức tiết kiệm Phễu & Khóa Lõi.
  - Cập nhật [`requirements.txt`](file:///D:/STUDIO_VIET_KICH_BAN/requirements.txt) & [`install_setup.py`](file:///D:/STUDIO_VIET_KICH_BAN/install_setup.py) (`numpy>=1.24.0`, `scikit-learn>=1.3.0`, `onnxruntime>=1.16.0`, `tokenizers>=0.15.0` với `--upgrade-strategy only-if-needed`, giữ nguyên `torch`/`CUDA`).
- **Kiểm thử & Kiểm định Hồi Quy:**
  - `code_ontology_guard.py verify`: **PASS** (`77/77` file Python, 0 lỗi import, 100% tương thích ngược chữ ký).
  - `node --check` cả 2 `app.js`: **PASS**.
  - `pytest tests/test_unified_writer.py -v`: **`14 passed`** (gồm `test_shared_dedup_funnel_hybrid_core_lock_verbatim_and_429` và `test_no_50_outline_limit_core_lock_provider_switch_and_api` kiểm tra vượt mốc 50 dàn ý -> 60 dàn ý, Khóa Lõi 50%, switch ChatGPT Web, FastAPI `/api/cluster/check-outlines` & `/api/cluster/backtest` trên cả 2 kênh).
  - Playwright Chrome headless trên cổng `8900`: xác minh toàn bộ nút và ô cấu hình mới hiển thị đúng mặc định ở Tab 2 cả 2 kênh, `0` lỗi console/HTTP.
