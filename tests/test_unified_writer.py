# -*- coding: utf-8 -*-
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


@pytest.fixture
def isolated_writer_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local_appdata"))
    monkeypatch.setenv("STUDIO_LICENSE_DIR", str(tmp_path / "lic_dir"))
    monkeypatch.setenv("STUDIO_SHARED_CHATGPT_DIR", str(tmp_path / "shared_chatgpt_profiles"))
    cfg_bak = {}
    for rel in (
        "config.json",
        "channels/nhat_drama/config.json",
        "channels/nhat_drama/storage_paths.json",
        "channels/nhat_drama/saved_ideas.json",
        "channels/nhat_drama/lich_su_truyen/chatgpt_projects_registry.json",
        "channels/padre_mx/config.json",
        "channels/padre_mx/lich_su_truyen/saved_ideas.json",
        "channels/padre_mx/lich_su_truyen/chatgpt_projects_registry.json",
    ):
        fp = ROOT_DIR / rel
        if fp.exists():
            cfg_bak[fp] = fp.read_bytes()

    from backend.server import create_app

    app = create_app(ROOT_DIR)
    for ck in ("nhat_drama", "padre_mx"):
        ctx = app.state.contexts[ck]
        sb = tmp_path / ck
        (sb / "projects_kho").mkdir(parents=True, exist_ok=True)
        (sb / "KHO_PHAN_LOAI").mkdir(parents=True, exist_ok=True)
        (sb / "lich_su_truyen").mkdir(parents=True, exist_ok=True)
        ctx["adas_engine"].set_storage_paths(projects_dir=str(sb / "projects_kho"))
        ctx["adas_engine"].ideas_file = sb / "lich_su_truyen" / "saved_ideas.json"
        if hasattr(ctx["adas_engine"], "deleted_file"):
            ctx["adas_engine"].deleted_file = sb / "deleted_ideas.json"
        if hasattr(ctx["adas_engine"], "deleted_ideas_file"):
            ctx["adas_engine"].deleted_ideas_file = sb / "deleted_ideas.json"
        ctx["adas_engine"].cg_project_manager.config_file = sb / "config.json"
        ctx["adas_engine"].cg_project_manager.registry_file = sb / "lich_su_truyen" / "chatgpt_projects_registry.json"
        ctx["adas_engine"].cg_project_manager._state = ctx["adas_engine"].cg_project_manager._load_registry_from_disk()
        ctx["cluster_service"].projects_dir = sb / "projects_kho"
        ctx["cluster_service"].set_classify_output_dir(str(sb / "KHO_PHAN_LOAI"))

    client = TestClient(app)
    try:
        yield app, client, tmp_path
    finally:
        for fp, raw in cfg_bak.items():
            fp.write_bytes(raw)


def test_unified_license_csharp_parity_and_cross_app_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local_appdata"))
    monkeypatch.setenv("STUDIO_LICENSE_DIR", str(tmp_path / "lic_dir"))
    monkeypatch.setenv("STUDIO_SHARED_CHATGPT_DIR", str(tmp_path / "shared_chatgpt_profiles"))
    from shared.shared_license import UnifiedLicenseManager, generate_license_key, get_machine_hwids

    hw = get_machine_hwids()
    exe_path = Path(r"D:\STUDIO_ADMIN_KEYGEN\Quan_Ly_Cap_Key_Studio_Tong_Hop.exe")
    assert exe_path.exists()
    ps_cmd = (
        f'[System.Reflection.Assembly]::LoadFrom("{exe_path}") | Out-Null; '
        f'$t = [StudioTongHopKeygen.MainForm]; '
        f'$tag = $t::NormalizeHwidTag("{hw["hwid"]}", $false); '
        f'$sig = $t::ComputeSignature("20270601", "Y01", $tag, "ABCD", "STUDIO"); '
        f'Write-Output ("STUDIO-20270601-Y01-" + $tag + "-ABCD-" + $sig)'
    )
    cs_key = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", ps_cmd], text=True, encoding="utf-8"
    ).strip()

    writer_mgr = UnifiedLicenseManager(tmp_path / "writer", app_role="writer")
    render_mgr = UnifiedLicenseManager(tmp_path / "render", app_role="render")

    assert writer_mgr.get_license_status()["valid"] is False
    assert render_mgr.get_license_status()["valid"] is False

    act = writer_mgr.activate_license(cs_key)
    assert act["valid"] is True
    assert set(act["unlocked_channels"]) == {"nhat_drama", "padre_mx"}

    st_render = render_mgr.get_license_status()
    assert st_render["valid"] is True
    assert set(st_render["unlocked_channels"]) == {"nhat_drama", "padre_mx"}
    assert render_mgr.verify_channel_access("nhat_drama")[0] is True
    assert render_mgr.verify_channel_access("padre_mx")[0] is True

    tampered = cs_key[:-1] + ("0" if cs_key[-1] != "0" else "1")
    assert writer_mgr.verify_key_string(tampered, check_online_time=False)["status"] == "invalid_signature"
    other_pc = generate_license_key("M01", hwid_input="STD-0000-1111", key_prefix="STUDIO")["key"]
    assert writer_mgr.verify_key_string(other_pc, check_online_time=False)["status"] == "hwid_mismatch"
    expired_k = generate_license_key("VIP", expiry_date_str="20200101", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert writer_mgr.verify_key_string(expired_k, check_online_time=False)["status"] == "expired"


def test_writer_app_routes_license_gates_and_channel_isolation(isolated_writer_env):
    app, c, tmp_path = isolated_writer_env
    from shared.shared_license import generate_license_key, get_machine_hwids

    r_root = c.get("/")
    assert r_root.status_code == 200
    assert 'class="channel-lock-gate show"' in r_root.text
    assert 'id="frame-nhat_drama" src="about:blank"' in r_root.text
    assert 'id="frame-padre_mx" src="about:blank"' in r_root.text

    for p in ("/static/shell.js", "/static/channel_bridge.js", "/ui/nhat_drama/index.html", "/ui/padre_mx/index.html"):
        assert c.get(p).status_code == 200, p

    assert c.post("/api/adas/run-outlines", json={}, headers={"X-Studio-Channel": "nhat_drama"}).status_code == 403
    assert c.post("/api/adas/run-outlines", json={}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 403
    assert c.post("/api/title-engine/generate", json={}, headers={"X-Studio-Channel": "nhat_drama"}).status_code == 403
    assert c.post("/api/cluster/run", json={"reclassify_only": True}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 403
    assert c.post("/api/chatgpt/open-login", json={"acc_id": "acc_1"}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 403
    assert c.post("/api/gemini/open-login", json={"acc_id": "gemini_1"}, headers={"X-Studio-Channel": "nhat_drama"}).status_code == 403
    assert c.post("/api/adas/save-idea", json={"raw_text": "test"}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 403
    assert c.get("/api/adas/ideas", headers={"X-Studio-Channel": "nhat_drama"}).status_code == 403

    hw = get_machine_hwids()
    k_jp = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="DRAMA")["key"]
    assert c.post("/api/license/activate", json={"license_key": k_jp}).status_code == 200
    assert c.post("/api/adas/run-outlines", json={}, headers={"X-Studio-Channel": "nhat_drama"}).status_code == 400
    assert c.post("/api/adas/run-outlines", json={}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 403

    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    act = c.post("/api/license/activate", json={"license_key": k_studio}).json()
    assert set(act["unlocked_channels"]) == {"nhat_drama", "padre_mx"}
    assert c.post("/api/adas/run-outlines", json={}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 400

    # Lưu ý tưởng riêng từng kênh -> KHÔNG trộn lẫn giữa Nhật và Mexico
    r_jp = c.post(
        "/api/adas/save-idea",
        json={"raw_text": "JP01 | 定年後の退職金を通帳ごと隠した息子の秘密"},
        headers={"X-Studio-Channel": "nhat_drama"},
    )
    assert r_jp.status_code == 200, r_jp.text
    r_mx = c.post(
        "/api/adas/save-idea",
        json={"raw_text": "MX01 | Mi hijo me corrió de la casa el día que firmé la herencia"},
        headers={"X-Studio-Channel": "padre_mx"},
    )
    assert r_mx.status_code == 200, r_mx.text

    ideas_jp = c.get("/api/adas/ideas", headers={"X-Studio-Channel": "nhat_drama"}).json()["ideas"]
    ideas_mx = c.get("/api/adas/ideas", headers={"X-Studio-Channel": "padre_mx"}).json()["ideas"]
    assert len(ideas_jp) == 1 and "定年" in json.dumps(ideas_jp[0], ensure_ascii=False)
    assert len(ideas_mx) == 1 and "herencia" in json.dumps(ideas_mx[0], ensure_ascii=False)
    assert "herencia" not in json.dumps(ideas_jp, ensure_ascii=False)
    assert "定年" not in json.dumps(ideas_mx, ensure_ascii=False)


def test_cluster_three_tier_isolation_in_unified_writer(isolated_writer_env):
    app, c, tmp_path = isolated_writer_env
    from channels.padre_mx.backend.cluster_classifier import _pair_key
    from shared.shared_license import generate_license_key, get_machine_hwids

    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert c.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    mx_ctx = app.state.contexts["padre_mx"]
    cs = mx_ctx["cluster_service"]
    proj_dir = cs.projects_dir
    shas = {}
    texts = {
        "S01": "Historia uno en Oaxaca sobre un herrero anciano llamado Don Aurelio. " * 90,
        "S02": "Historia dos en Puebla sobre una panaderia humilde y Doña Rosa. " * 90,
        "S03": "Historia tres en Guadalajara sobre una finca de cafe familiar. " * 90,
        "S04": "Historia cuatro en Guadalajara con escritura notarial escondida. " * 90,
        "S05": "Historia cinco en Merida sobre un relojero y su nieto. " * 90,
    }
    for mid, txt in texts.items():
        p = proj_dir / mid
        p.mkdir(parents=True, exist_ok=True)
        (p / "script_clean.txt").write_text(txt, encoding="utf-8")
        (p / "idea_info.json").write_text(json.dumps({"ma_id": mid, "title_ja": f"Titulo {mid}"}), encoding="utf-8")
        sha = hashlib.sha256(txt.encode()).hexdigest()
        shas[mid] = sha
        (p / "dau_van_tay_noi_dung.json").write_text(
            json.dumps({"sha256": sha, "noi_dung": {f"D{i}": mid for i in range(1, 11)}}),
            encoding="utf-8",
        )

    pair_cache = {}
    ids = sorted(texts.keys())
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            pct = 62.0 if {a, b} == {"S03", "S04"} else (28.0 if {a, b} == {"S02", "S05"} else 8.0)
            pair_cache[_pair_key(shas[a], shas[b])] = {"pct": pct, "provider": "9router"}
    cs.save_pair_cache(pair_cache)

    rep = cs.run_check_and_classify_sync(low_threshold=20.0, cluster_threshold=35.0, reclassify_only=True)
    tiers = {g["tier"] for g in rep["groups"]}
    assert tiers == {"01_HAT_GIONG_DOC_LAP", "02_TRUNG_NHE", "03_CUM_TRUNG"}
    out_dir = cs.get_classify_output_dir()
    assert (out_dir / "01_HAT_GIONG_DOC_LAP_DUOI_20").is_dir()
    assert (out_dir / "02_TRUNG_NHE_20_35").is_dir()
    assert (out_dir / "03_CUM_TRUNG_TREN_35").is_dir()

    jp_sum = c.get("/api/cluster/summary", headers={"X-Studio-Channel": "nhat_drama"}).json()
    assert jp_sum["total_scripts"] == 0



def test_shared_chatgpt_accounts_and_tab_lease(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    root_dir = Path(__file__).resolve().parents[1]
    if str(root_dir) not in sys.path:
        sys.path.insert(0, str(root_dir))

    from shared import shared_chatgpt_profiles as scp
    from channels.nhat_drama.backend import chatgpt_web_client as jp_client
    from channels.padre_mx.backend import chatgpt_web_client as mx_client

    expected_ports = [9222, 9223, 9224, 9228, 9229]
    expected_keys = ["acc_1", "acc_2", "acc_3", "acc_4", "acc_5"]
    assert list(jp_client.ACCOUNTS_CONFIG.keys()) == expected_keys
    assert list(mx_client.ACCOUNTS_CONFIG.keys()) == expected_keys
    assert [jp_client.ACCOUNTS_CONFIG[k]["port"] for k in expected_keys] == expected_ports
    assert [mx_client.ACCOUNTS_CONFIG[k]["port"] for k in expected_keys] == expected_ports
    assert [jp_client.ACCOUNTS_CONFIG[k]["profile_dir"] for k in expected_keys] == [
        mx_client.ACCOUNTS_CONFIG[k]["profile_dir"] for k in expected_keys
    ]

    shared_root = tmp_path / "STUDIO_CHATGPT_PROFILES"
    monkeypatch.setenv("STUDIO_SHARED_CHATGPT_DIR", str(shared_root))
    isolated_cfg = scp.build_shared_chatgpt_accounts_config()
    assert [isolated_cfg[k]["port"] for k in expected_keys] == expected_ports
    for k in expected_keys:
        assert Path(isolated_cfg[k]["profile_dir"]).parent == shared_root.resolve()

    assert Path(jp_client._resolve_persistent_profile_dir("acc_1", "BROWSER_PROFILE")) == (
        shared_root / "BROWSER_PROFILE"
    ).resolve()
    gemini_dir = Path(jp_client._resolve_persistent_profile_dir("gemini_acc_1", "GEMINI_PROFILE"))
    assert gemini_dir.parent != shared_root.resolve()

    jobs_map = scp.create_shared_active_jobs_map(isolated_cfg)
    jobs_map["acc_1"]["tab_writer_1"] = "proj_w1"
    assert scp.get_shared_active_tabs_for_port(9222) == {"tab_writer_1": "proj_w1"}
    jobs_map["acc_1"].pop("tab_writer_1", None)
    assert scp.get_shared_active_tabs_for_port(9222) == {}



def test_padre_mx_send_prompt_and_wait_kwargs_and_empty_cluster_guard(tmp_path):
    import ast
    import inspect
    import sys
    from pathlib import Path

    root_dir = Path(__file__).resolve().parents[1]
    if str(root_dir) not in sys.path:
        sys.path.insert(0, str(root_dir))

    from channels.padre_mx.backend import (
        adas_script_engine as mx_engine_mod,
        chatgpt_web_client as mx_cg,
        cluster_classifier as mx_cluster,
        gemini_web_client as mx_gem,
        story_diversity as mx_sd,
    )
    from channels.nhat_drama.backend import chatgpt_web_client as jp_cg, gemini_web_client as jp_gem

    for cls in (
        mx_cg.ChatGPTWebSession,
        mx_gem.GeminiWebSession,
        jp_cg.ChatGPTWebSession,
        jp_gem.GeminiWebSession,
    ):
        sig = inspect.signature(cls.send_prompt_and_wait)
        assert "timeout_sec" in sig.parameters
        assert "timeout" in sig.parameters

    # Verify AST of padre_mx backend has zero legacy timeout= kwargs on send_prompt_and_wait
    mx_backend = root_dir / "channels" / "padre_mx" / "backend"
    for py_file in mx_backend.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "send_prompt_and_wait"
            ):
                kw_names = {k.arg for k in node.keywords if k.arg}
                assert "timeout" not in kw_names, f"{py_file.name}:{node.lineno} still passes timeout="

    # Real signature binding test for story_diversity.send_complete + ADASScriptEngine._ask_writer_ai
    sig_cg = inspect.signature(mx_cg.ChatGPTWebSession.send_prompt_and_wait)

    class _SigCheckedSession:
        def start_fresh_chat(self, *args, **kwargs):
            return True

        def send_prompt_and_wait(self, *args, **kwargs):
            sig_cg.bind(self, *args, **kwargs)
            return f"ok\n{mx_sd.END_MARK}"

        def close_session_tab(self, keep_open=False):
            return True

    # Force isinstance check in _ask_writer_ai to accept dummy subclass of ChatGPTWebSession
    class _DummyCG(mx_cg.ChatGPTWebSession):
        def __init__(self):
            pass

        def start_fresh_chat(self, *args, **kwargs):
            return True

        def send_prompt_and_wait(self, *args, **kwargs):
            bound = sig_cg.bind(self, *args, **kwargs)
            bound.apply_defaults()
            return f"outline_ok|{bound.arguments['timeout_sec']}"

        def close_session_tab(self, keep_open=False):
            return True

    cleaned, has_mark = mx_sd.send_complete(_SigCheckedSession(), "hola", "STEP_TEST")
    assert cleaned == "ok"
    assert has_mark is True

    fake_engine = object.__new__(mx_engine_mod.ADASScriptEngine)
    fake_engine.should_stop = False
    out = fake_engine._ask_writer_ai(
        ma_id="MX0001",
        prompt="test",
        step_label="OUTLINE_MX0001",
        ai_provider="chatgpt_web",
        session=_DummyCG(),
        force_new_chat=True,
    )
    assert out == "outline_ok|1800"

    # Empty kho check should fail cleanly without launching failing background thread
    empty_kho = tmp_path / "empty_kho"
    empty_kho.mkdir()
    fake_cluster_engine = type("E", (), {"projects_dir": empty_kho})()
    svc = mx_cluster.ClusterClassifierService(tmp_path, fake_cluster_engine, story_service=None)
    res = svc.start_check_and_classify_async()
    assert res["ok"] is False
    assert "trống" in res["message"].lower()



def test_logger_load_recent_logs_preserves_parent_ts_on_traceback(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    root_dir = Path(__file__).resolve().parents[1]
    if str(root_dir) not in sys.path:
        sys.path.insert(0, str(root_dir))

    from channels.padre_mx.backend import logger_service as mx_log
    from channels.nhat_drama.backend import logger_service as jp_log

    fake_runtime = tmp_path / "system_runtime.log"
    fake_runtime.write_text(
        "[2026-12-04 16:27:52] [ERROR] [SCRIPT] [MX0001] Sample error\n"
        "    | Traceback (most recent call last):\n"
        "    | TypeError: sample\n",
        encoding="utf-8",
    )
    for mod in (mx_log, jp_log):
        monkeypatch.setattr(mod, "RUNTIME_LOG_FILE", fake_runtime)
        logger = object.__new__(mod.SystemLogger)
        logger.entries = []
        logger.max_entries = 600
        logger.subscribers = []
        logger._load_recent_logs_from_disk()
        assert len(logger.entries) == 3
        assert all(e["ts"] == "2026-12-04 16:27:52" for e in logger.entries)
        assert all(e["level"] == "ERROR" and e["category"] == "SCRIPT" for e in logger.entries)


def test_signed_ota_verification_install_protection_and_api(tmp_path, monkeypatch):
    import base64
    import hashlib
    import json
    import sys
    from pathlib import Path
    import pytest
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from fastapi.testclient import TestClient

    root_dir = Path(__file__).resolve().parents[1]
    if str(root_dir) not in sys.path:
        sys.path.insert(0, str(root_dir))

    from backend.server import create_app
    from shared import shared_ota

    priv = Ed25519PrivateKey.generate()
    pub_b64 = base64.b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")
    monkeypatch.setattr(shared_ota, "OTA_PUBLIC_KEY_B64", pub_b64)

    pkg = tmp_path / "pkg"
    dst = tmp_path / "dst_app"
    for p, txt in (
        ("version.json", json.dumps({"version": "V2.1.3-UNIFIED", "build_number": 213, "app": "STUDIO_VIET_KICH_BAN", "repo": "phamngocthu661-lang/studio-viet-kich-ban"})),
        ("backend/server.py", "# new backend\n"),
        ("shared/shared_ota.py", "# new shared ota\n"),
        ("channels/nhat_drama/backend/mod_a.py", "# new jp\n"),
        ("channels/padre_mx/adas_skills/skill.md", "# new skill\n"),
        ("channels/nhat_drama/config.json", '{"api_key": "FAKE_SHOULD_NOT_OVERWRITE"}'),
    ):
        fp = pkg / p
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(txt, encoding="utf-8")

    # Dữ liệu khách ở máy đích không được phép mất
    for p, txt in (
        ("channels/nhat_drama/config.json", '{"api_key": "CUSTOMER_REAL"}'),
        ("channels/padre_mx/projects_kho/story.txt", "My private story"),
        ("channels/nhat_drama/backend/obsolete_file.py", "# should be cleaned"),
        ("ADMIN_KEYGEN/priv.pem", "KEEP_ADMIN"),
        ("config/license.json", '{"valid": true}'),
    ):
        dp = dst / p
        dp.parent.mkdir(parents=True, exist_ok=True)
        dp.write_text(txt, encoding="utf-8")

    files_meta = {}
    for f in pkg.rglob("*"):
        if f.is_file():
            raw = f.read_bytes()
            files_meta[f.relative_to(pkg).as_posix()] = {
                "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }

    manifest = {
        "format": 1,
        "manifest_version": 1,
        "algorithm": "Ed25519",
        "app": "STUDIO_VIET_KICH_BAN",
        "repo": "phamngocthu661-lang/studio-viet-kich-ban",
        "version": "V2.1.3-UNIFIED",
        "build_number": 213,
        "files": files_meta,
    }
    m_bytes = shared_ota.canonical_manifest_bytes(manifest)
    (pkg / shared_ota.MANIFEST_FILENAME).write_bytes(m_bytes)
    (pkg / shared_ota.SIGNATURE_FILENAME).write_bytes(base64.b64encode(priv.sign(m_bytes)))

    verified = shared_ota.verify_update_package(pkg, expected_repo="phamngocthu661-lang/studio-viet-kich-ban")
    assert verified["build_number"] == 213

    plan = shared_ota.build_install_plan(pkg, dst, verified)
    res = shared_ota.apply_install_plan(plan, dst)
    assert res["copied"] >= 5
    assert res["deleted"] == 1
    assert (dst / "channels" / "nhat_drama" / "config.json").read_text(encoding="utf-8") == '{"api_key": "CUSTOMER_REAL"}'
    assert (dst / "channels" / "padre_mx" / "projects_kho" / "story.txt").read_text(encoding="utf-8") == "My private story"
    assert (dst / "ADMIN_KEYGEN" / "priv.pem").exists()
    assert not (dst / "channels" / "nhat_drama" / "backend" / "obsolete_file.py").exists()

    # Chèn file lậu -> phải từ chối
    (pkg / "backend" / "tampered.py").write_text("bad", encoding="utf-8")
    with pytest.raises(shared_ota.UpdateVerificationError):
        shared_ota.verify_update_package(pkg, expected_repo="phamngocthu661-lang/studio-viet-kich-ban")

    # Kiểm tra API /api/update/status & /api/update/check trên FastAPI app
    next_build = max(220, int(shared_ota.get_local_version_info(root_dir).get("build_number", 0)) + 1)
    monkeypatch.setattr(shared_ota, "_fetch_remote_version_json", lambda repo, branch="main": {
        "version": f"V2.{next_build}-UNIFIED",
        "build_number": next_build,
        "changelog": "Test release",
    })
    app = create_app(root_dir)
    c = TestClient(app)
    st = c.get("/api/update/status")
    assert st.status_code == 200
    assert st.json()["repo"] == "phamngocthu661-lang/studio-viet-kich-ban"
    chk = c.get("/api/update/check?force=true")
    assert chk.status_code == 200
    assert chk.json()["update_available"] is True
    assert chk.json()["latest_build"] == next_build


def test_padre_mx_v52_seeds_and_both_channels_empty_cluster_guards(isolated_writer_env):
    from shared.shared_license import generate_license_key, get_machine_hwids

    _, client, _ = isolated_writer_env
    hw = get_machine_hwids()
    k = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k}).status_code == 200

    # V5.2 DIVERSITY_AXES_80.json lưu axes dưới dạng list -> /api/title-engine/seeds phải xử lý chuẩn không lỗi values()
    r_seeds = client.get("/api/title-engine/seeds", headers={"X-Studio-Channel": "padre_mx"})
    assert r_seeds.status_code == 200
    assert r_seeds.json()["v52_axis_count"] == 80
    assert r_seeds.json()["v52_option_count"] > 0

    # Cả 2 kênh đều chặn 400 sạch khi kho kịch bản hoặc dàn ý trống
    for ck in ("nhat_drama", "padre_mx"):
        hdr = {"X-Studio-Channel": ck}
        assert client.post("/api/cluster/run", headers=hdr, json={}).status_code == 400
        assert client.post("/api/cluster/check-outlines", headers=hdr, json={}).status_code == 400


def test_nhat_drama_title_engine_pushed_ideas_bypass_story_card_gate(isolated_writer_env, monkeypatch: pytest.MonkeyPatch):
    """
    Hồi quy bug v2.1.5: Khi cài đặt sạch thiếu channels/nhat_drama/config.json, require_story_card()
    mặc định là True khiến tiêu đề đẩy từ Tab 3 Kho Tiêu Đề (N0001..) bị chặn StoryCardError.
    Phải cho phép các ý tưởng hợp lệ từ Tab 3 chạy STEP 3 Dàn Ý, trong khi vẫn chặn ý tưởng nhập tay trơn.
    """
    from channels.nhat_drama.backend import adas_script_engine as nhat_adas_mod
    from channels.nhat_drama.backend.story_diversity import StoryCardError

    app, _, tmp_path = isolated_writer_env
    ctx = app.state.contexts["nhat_drama"]
    engine = ctx["adas_engine"]
    title_eng = ctx["title_engine"]
    sb = tmp_path / "nhat_drama"

    # Cô lập TitleResearchService & CGProjectManager vào tmp_path
    title_eng.history_dir = sb / "lich_su_truyen"
    title_eng.archive_file = sb / "lich_su_truyen" / "title_archive.json"
    title_eng.batches_dir = sb / "lich_su_truyen" / "batches_tieu_de"
    title_eng.batches_dir.mkdir(parents=True, exist_ok=True)
    title_eng.config_file = sb / "config.json"
    title_eng._archive = title_eng._load_archive()

    engine.cg_project_manager.config_file = sb / "config.json"
    engine.cg_project_manager.registry_file = sb / "lich_su_truyen" / "chatgpt_projects_registry.json"
    engine.cg_project_manager._state = engine.cg_project_manager._load_registry_from_disk()

    # 1. Xác nhận máy khách sạch (chưa có config.json) -> require_story_card() mặc định trả về True
    clean_dummy = type("DummyCleanRoot", (), {"root_dir": sb})()
    assert nhat_adas_mod.ADASScriptEngine.require_story_card(clean_dummy) is True
    monkeypatch.setattr(engine, "require_story_card", lambda: True)

    # 2. Đẩy 1 tiêu đề hợp lệ từ Kho Tiêu Đề Tab 3 sang Danh sách ý tưởng -> N0001
    title_eng._archive["items"]["ST-TEST-001"] = {
        "story_id": "ST-TEST-001",
        "batch_id": "BATCH-TEST-01",
        "title_ja": "定年後、義母が隠していた一通の預金通帳の真実",
        "title_vi": "Sau nghỉ hưu, sự thật về cuốn sổ tiết kiệm mẹ chồng giấu kín",
        "mini_outline_vi": "Nhân vật phát hiện sổ tiết kiệm cùng bức thư cũ hé lộ ân nghĩa năm xưa.",
        "status": "APPROVED",
        "pillar": "secret_gratitude",
        "style_id": "S03",
        "mechanism_id": "found_object",
        "seed_card_id": "S00001",
        "seed_category": "A",
        "seed_elements_brief": "Sổ tiết kiệm cũ + thư viết tay",
        "fingerprint": {},
    }
    push_res = title_eng.push_titles_to_outlines(["ST-TEST-001"], run_outlines_now=False)
    assert push_res["ok"] is True
    assert push_res["ma_ids"] == ["N0001"]
    ideas_after_push = engine.load_saved_ideas()
    n1_idea = next(it for it in ideas_after_push if it["ma_id"] == "N0001")
    assert n1_idea["seed_card_id"] == "S00001"
    assert (engine.projects_dir / "N0001" / "title_handoff_22_fields.txt").exists()

    # 3. Thêm 1 ý tưởng N0002 kiểu đã đẩy trước khi cập nhật (không có seed_card_id, chỉ có title_engine_story_id)
    #    và 1 ý tưởng MANUAL01 nhập tay không thẻ, không nguồn Kho Tiêu Đề
    (engine.projects_dir / "N0002").mkdir(parents=True, exist_ok=True)
    (engine.projects_dir / "N0002" / "title_handoff_22_fields.txt").write_text("LOCKED_TITLE: テストタイトル2\n", encoding="utf-8")
    (engine.projects_dir / "MANUAL01").mkdir(parents=True, exist_ok=True)
    engine.save_ideas_list(
        ideas_after_push
        + [
            {
                "ma_id": "N0002",
                "draft_title_ja": "60歳の誕生日に娘が黙って差し出した古い鍵の理由",
                "locked_title": "60歳の誕生日に娘が黙って差し出した古い鍵の理由",
                "title_engine_story_id": "ST-LEGACY-002",
                "title_engine_batch_id": "BATCH-OLD",
                "title_handoff_context": "LOCKED_TITLE: 60歳の誕生日に娘が黙って差し出した古い鍵の理由",
                "needs_manual_approval": True,
                "approved_for_script": False,
                "has_outline": False,
                "status": "SAVED",
            },
            {
                "ma_id": "MANUAL01",
                "draft_title_ja": "Tiêu đề nhập tay chưa qua kiểm trùng",
                "has_outline": False,
                "status": "SAVED",
            },
        ]
    )

    class FakeChatGPTWebSession:
        def __init__(self, project_id="", acc_id="acc_1", exclude_accs=None, cg_project_url=None):
            self.project_id = project_id
            self.acc_id = acc_id or "acc_1"
            self.port = 9222
            self.cfg = {"label": f"Mock-{self.acc_id}", "port": 9222}
            self.cg_project_url = cg_project_url

        def open_session_tab(self, force_new_chat=False, lock_thinking_medium=True):
            return True

        def create_project_only_on_chatgpt(self, project_name="ProjTest", should_stop_cb=None):
            return {
                "cg_project_id": "g-p-testmock01",
                "project_url": "https://chatgpt.com/g/g-p-testmock01/project",
                "project_name": project_name,
            }

        def set_project_url(self, url):
            self.cg_project_url = url

        def start_fresh_chat(self, step_name="", lock_thinking_medium=True):
            return True

        def send_prompt_and_wait(self, prompt, step_label="", timeout_sec=600, progress_cb=None, should_stop_cb=None):
            assert "LOCKED_TITLE" in prompt or "STORY" in prompt or len(prompt) > 50
            return "STORY BIBLE\nLOGIC LEDGER\n" + ("感動的な家族の物語と論理構成。" * 250)

        def close_session_tab(self, keep_open=False):
            return True

    monkeypatch.setattr(nhat_adas_mod, "ChatGPTWebSession", FakeChatGPTWebSession)
    monkeypatch.setattr(nhat_adas_mod, "select_best_available_account", lambda *a, **kw: "acc_1")
    monkeypatch.setattr(engine, "_acquire_acc_tab_slot", lambda acc_id="acc_1": 1)
    monkeypatch.setattr(engine, "_release_acc_tab_slot", lambda *a, **kw: None)

    # 4. Cả N0001 (mới đẩy) lẫn N0002 (đẩy trước khi fix) đều phải chạy STEP 3 Dàn Ý thành công
    res1 = engine.run_single_idea_pipeline_sync("N0001", auto_produce_video=False, only_outline=True)
    assert res1["has_outline"] is True
    assert (engine.projects_dir / "N0001" / "step3_architecture.txt").exists()

    res2 = engine.run_single_idea_pipeline_sync("N0002", auto_produce_video=False, only_outline=True)
    assert res2["has_outline"] is True
    assert (engine.projects_dir / "N0002" / "step3_architecture.txt").exists()

    # 5. Ý tưởng nhập tay trơn MANUAL01 vẫn phải bị chặn StoryCardError
    with pytest.raises(StoryCardError):
        engine.run_single_idea_pipeline_sync("MANUAL01", auto_produce_video=False, only_outline=True)


def test_outline_running_and_completed_visibility_across_both_channels(isolated_writer_env, monkeypatch: pytest.MonkeyPatch):
    """
    Xác minh sửa triệt để lỗi giao diện/kho bị "tàng hình" khi đang viết Dàn Ý & khi đã xong Dàn Ý:
    - Nhật Drama: ngay khi start_run_ideas_async(only_outline=True) vừa trả về (kể cả khi Chrome đang mở chậm),
      state.status == 'running' & bản ghi ý tưởng đã đánh dấu RUNNING; khi xong báo 'Hoàn tất Dàn Ý';
      _reconstruct_idea_from_project_dir() khôi phục đúng OUTLINE_DONE và cluster summary trả outline_items.
    - Ông Già Mexico: _sync_projects_disk_state() & cluster summary hiển thị đầy đủ Dàn Ý đang có.
    """
    import threading
    import time
    from channels.nhat_drama.backend import adas_script_engine as nhat_adas_mod
    from channels.nhat_drama.backend import chatgpt_web_client as nhat_cgweb
    from shared.shared_license import generate_license_key, get_machine_hwids

    app, client, tmp_path = isolated_writer_env
    hw = get_machine_hwids()
    k = generate_license_key("Y01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k}).status_code == 200

    # --- 1) NHẬT DRAMA ---
    ctx_jp = app.state.contexts["nhat_drama"]
    eng_jp = ctx_jp["adas_engine"]
    cls_jp = ctx_jp["cluster_service"]
    sb_jp = tmp_path / "nhat_drama"

    eng_jp.cg_project_manager.config_file = sb_jp / "config.json"
    eng_jp.cg_project_manager.registry_file = sb_jp / "lich_su_truyen" / "chatgpt_projects_registry.json"
    eng_jp.cg_project_manager._state = eng_jp.cg_project_manager._load_registry_from_disk()
    monkeypatch.setattr(eng_jp, "require_story_card", lambda: False)

    (eng_jp.projects_dir / "N0010").mkdir(parents=True, exist_ok=True)
    eng_jp.save_ideas_list(
        [
            {
                "ma_id": "N0010",
                "draft_title_ja": "定年後に見つけた古い家計簿の秘密",
                "locked_title": "定年後に見つけた古い家計簿の秘密",
                "title_engine_story_id": "ST-VIS-10",
                "title_handoff_context": "LOCKED_TITLE: 定年後に見つけた古い家計簿の秘密",
                "needs_manual_approval": True,
                "approved_for_script": False,
                "has_outline": False,
                "status": "SAVED",
                "current_step": "Chờ chạy",
            }
        ]
    )

    chrome_gate = threading.Event()

    class FakeSessionJP:
        def __init__(self, project_id="", acc_id="acc_1", exclude_accs=None, cg_project_url=None):
            self.port = 9222
            self.cfg = {"label": "Mock-1", "port": 9222}

        def open_session_tab(self, force_new_chat=False, lock_thinking_medium=True):
            return True

        def create_project_only_on_chatgpt(self, project_name="ProjMock", should_stop_cb=None):
            return {
                "cg_project_id": "g-p-vis01",
                "project_url": "https://chatgpt.com/g/g-p-vis01/project",
                "project_name": project_name,
            }

        def set_project_url(self, url):
            pass

        def start_fresh_chat(self, step_name="", lock_thinking_medium=True):
            return True

        def send_prompt_and_wait(self, prompt, step_label="", timeout_sec=600, progress_cb=None, should_stop_cb=None):
            return "STORY BIBLE\nLOGIC LEDGER\n" + ("感動的な家族の記録。" * 350)

        def close_session_tab(self, keep_open=False):
            return True

    def _slow_open_chrome(*args, **kwargs):
        chrome_gate.wait(timeout=5.0)
        return {}

    monkeypatch.setattr(nhat_cgweb, "ensure_all_saved_chatgpt_accounts_open", _slow_open_chrome)
    monkeypatch.setattr(nhat_cgweb, "check_all_web_accounts_status", lambda force_refresh=False: {"accounts": {"acc_1": {"logged_in": True}}})
    monkeypatch.setattr(nhat_cgweb, "sweep_completed_and_idle_tabs_across_all_accounts", lambda: 0)
    monkeypatch.setattr(nhat_adas_mod, "ChatGPTWebSession", FakeSessionJP)
    monkeypatch.setattr(nhat_adas_mod, "select_best_available_account", lambda *a, **kw: "acc_1")
    monkeypatch.setattr(eng_jp, "_acquire_acc_tab_slot", lambda acc_id="acc_1": 1)
    monkeypatch.setattr(eng_jp, "_release_acc_tab_slot", lambda *a, **kw: None)

    try:
        res_start = eng_jp.start_run_ideas_async(
            ma_ids=["N0010"],
            auto_produce_video=False,
            only_outline=True,
        )
        assert res_start["ok"] is True
        assert "Dàn Ý" in res_start["message"]

        # Ngay lập tức trước khi Chrome mở xong: poll status PHẢI là running để UI không tự tắt polling
        st_immediately = eng_jp.get_state()
        assert st_immediately["status"] == "running"
        assert "Dàn Ý" in st_immediately["current_step"]

        ideas_mid = eng_jp.load_saved_ideas()
        n10_mid = next(x for x in ideas_mid if x["ma_id"] == "N0010")
        assert n10_mid["status"] == "RUNNING"
        assert "Dàn Ý" in n10_mid["current_step"]
    finally:
        chrome_gate.set()

    deadline = time.time() + 10.0
    while time.time() < deadline:
        if not eng_jp.is_running and eng_jp.get_state().get("status") == "completed":
            break
        time.sleep(0.05)

    st_done = eng_jp.get_state()
    assert st_done["status"] == "completed"
    assert "Dàn Ý" in st_done["current_step"]
    assert "Dàn Ý" in st_done["message"]

    # Kiểm tra API /api/adas/ideas & /api/cluster/summary hiển thị đầy đủ Dàn Ý đã xong
    ideas_resp = client.get("/api/adas/ideas", headers={"X-Studio-Channel": "nhat_drama"}).json()
    n10_done = next(x for x in ideas_resp["ideas"] if x["ma_id"] == "N0010")
    assert n10_done["has_outline"] is True
    assert n10_done["status"] == "OUTLINE_DONE"

    sum_jp = client.get("/api/cluster/summary", headers={"X-Studio-Channel": "nhat_drama"}).json()
    assert sum_jp["new_outlines_count"] == 1
    assert any(it["ma_id"] == "N0010" for it in sum_jp["outline_items"])

    # Giả lập idea_info.json bị xóa/quét lại từ đĩa -> _reconstruct_idea_from_project_dir() vẫn phải khôi phục OUTLINE_DONE
    (eng_jp.projects_dir / "N0010" / "idea_info.json").unlink(missing_ok=True)
    rec = eng_jp._reconstruct_idea_from_project_dir(eng_jp.projects_dir / "N0010")
    assert rec is not None
    assert rec["has_outline"] is True
    assert rec["status"] == "OUTLINE_DONE"

    # --- 2) ÔNG GIÀ MEXICO ---
    ctx_mx = app.state.contexts["padre_mx"]
    eng_mx = ctx_mx["adas_engine"]
    mx_dir = eng_mx.projects_dir / "MX0099"
    mx_dir.mkdir(parents=True, exist_ok=True)
    (mx_dir / "step3_architecture.txt").write_text("CANON_TABLE\nPART_LOCK\n" + ("Resumen novela mexicana. " * 120), encoding="utf-8")
    eng_mx._last_disk_sync_ts = 0.0
    ideas_mx = client.get("/api/adas/ideas", headers={"X-Studio-Channel": "padre_mx"}).json()
    mx99 = next(x for x in ideas_mx["ideas"] if x["ma_id"] == "MX0099")
    assert mx99["has_outline"] is True
    assert mx99["status"] == "OUTLINE_READY"
    assert "Dàn ý" in mx99["current_step"]

    sum_mx = client.get("/api/cluster/summary", headers={"X-Studio-Channel": "padre_mx"}).json()
    assert sum_mx["new_outlines_count"] == 1
    assert any(it["ma_id"] == "MX0099" for it in sum_mx["outline_items"])


def test_scan_kho_outlines_ignores_long_handoff_and_detects_short_outlines(isolated_writer_env, monkeypatch: pytest.MonkeyPatch):
    import collections
    import time as _time

    app, client, _tmp_path = isolated_writer_env
    from channels.nhat_drama.backend.cluster_classifier import (
        _find_script_file as find_script_jp,
        scan_kho_outlines as scan_outlines_jp,
    )
    from channels.padre_mx.backend.cluster_classifier import (
        _find_script_file as find_script_mx,
        scan_kho_outlines as scan_outlines_mx,
    )
    from shared.shared_license import generate_license_key, get_machine_hwids

    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    # --- 1) NHẬT DRAMA: Dàn ý ngắn (~1.5KB < 2.5KB) + nhiều file phụ trợ dài (>= 3.8KB chữ Latin) ---
    ctx_jp = app.state.contexts["nhat_drama"]
    eng_jp = ctx_jp["adas_engine"]
    cs_jp = ctx_jp["cluster_service"]

    n50_dir = eng_jp.projects_dir / "N0050"
    n50_dir.mkdir(parents=True, exist_ok=True)
    short_outline_jp = (
        "CANON_LOCK\n定年後の退職金をめぐる家族の葛藤。\n"
        + ("第1部から第7部までの構成メモ。主人公は退職後に真実を知る。" * 18)
    )
    assert 500 <= len(short_outline_jp.encode("utf-8")) < 2500
    (n50_dir / "step3_architecture.txt").write_text(short_outline_jp, encoding="utf-8")
    (n50_dir / "title_handoff_22_fields.txt").write_text("HANDOFF FIELD RECORD: " * 220, encoding="utf-8")
    (n50_dir / "step4_draft_note.txt").write_text("AUDIT CHECKLIST NOTE: " * 220, encoding="utf-8")
    (n50_dir / "bao_cao_trang_thai.txt").write_text("STATUS SUMMARY LOG: " * 220, encoding="utf-8")

    # Thư mục có marker .deleted_by_user phải bị bỏ qua
    n_del = eng_jp.projects_dir / "N0052"
    n_del.mkdir(parents=True, exist_ok=True)
    (n_del / "step3_architecture.txt").write_text(short_outline_jp, encoding="utf-8")
    (n_del / ".deleted_by_user").write_text("1", encoding="utf-8")

    assert find_script_jp(n50_dir, "N0050") is None
    scan_jp = scan_outlines_jp(cs_jp.projects_dir)
    n50_rows = [r for r in scan_jp if r["ma_id"] == "N0050"]
    assert len(n50_rows) == 1 and n50_rows[0]["kind"] == "new_outline"
    assert all(r["ma_id"] != "N0052" for r in scan_jp)

    sum_jp = client.get("/api/cluster/summary", headers={"X-Studio-Channel": "nhat_drama"}).json()
    assert sum_jp["new_outlines_count"] == 1
    assert sum_jp["total_scripts"] == 0
    assert any(it["ma_id"] == "N0050" for it in sum_jp["outline_items"])

    # API /api/cluster/check-outlines không được báo lỗi "Chưa có Dàn Ý mới"
    monkeypatch.setattr(cs_jp, "run_check_outlines_sync", lambda **_kw: collections.defaultdict(int, {"tong_dan_y_moi": 1, "so_dat": 1, "so_dan_y_dat": 1}))
    r_chk_jp = client.post("/api/cluster/check-outlines", headers={"X-Studio-Channel": "nhat_drama"}, json={})
    assert r_chk_jp.status_code == 200, r_chk_jp.text
    assert r_chk_jp.json().get("ok") is True
    for _ in range(40):
        if not cs_jp.state.get("running"):
            break
        _time.sleep(0.05)

    # Khi có kịch bản tiếng Nhật thực sự -> find_script_jp nhận đúng file và chuyển sang existing_script
    n51_dir = eng_jp.projects_dir / "N0051"
    n51_dir.mkdir(parents=True, exist_ok=True)
    (n51_dir / "step3_architecture.txt").write_text(short_outline_jp, encoding="utf-8")
    (n51_dir / "FULL_SCRIPT.txt").write_text(
        "定年を迎えた父が銀行通帳と家族の嘘に向き合い静かに真実を明かす長編物語。" * 60,
        encoding="utf-8",
    )
    assert find_script_jp(n51_dir, "N0051") is not None
    scan_jp2 = scan_outlines_jp(cs_jp.projects_dir)
    n51_row = next(r for r in scan_jp2 if r["ma_id"] == "N0051")
    assert n51_row["kind"] == "existing_script"

    # --- 2) ÔNG GIÀ MEXICO: Dàn ý ngắn (~750B < 1.5KB) + file handoff dài (>= 2.5KB) ---
    ctx_mx = app.state.contexts["padre_mx"]
    eng_mx = ctx_mx["adas_engine"]
    cs_mx = ctx_mx["cluster_service"]

    mx50_dir = eng_mx.projects_dir / "MX0050"
    mx50_dir.mkdir(parents=True, exist_ok=True)
    short_outline_mx = "CANON_TABLE\nPART 1-7\n" + ("Resumen breve de conflicto familiar en Guadalajara. " * 14)
    assert 500 <= len(short_outline_mx.encode("utf-8")) < 1500
    (mx50_dir / "step3_architecture.txt").write_text(short_outline_mx, encoding="utf-8")
    (mx50_dir / "title_handoff_22_fields.txt").write_text("MX HANDOFF RECORD: " * 180, encoding="utf-8")
    (mx50_dir / "bao_cao_abc.txt").write_text("MX REPORT LOG: " * 180, encoding="utf-8")

    assert find_script_mx(mx50_dir, "MX0050") is None
    scan_mx = scan_outlines_mx(cs_mx.projects_dir)
    mx50_rows = [r for r in scan_mx if r["ma_id"] == "MX0050"]
    assert len(mx50_rows) == 1 and mx50_rows[0]["kind"] == "new_outline"

    sum_mx2 = client.get("/api/cluster/summary", headers={"X-Studio-Channel": "padre_mx"}).json()
    assert sum_mx2["new_outlines_count"] == 1
    assert sum_mx2["total_scripts"] == 0
    assert any(it["ma_id"] == "MX0050" for it in sum_mx2["outline_items"])

    monkeypatch.setattr(cs_mx, "run_check_outlines_sync", lambda **_kw: collections.defaultdict(int, {"tong_dan_y_moi": 1, "so_dan_y_dat": 1, "so_dan_y_trung": 0}))
    r_chk_mx = client.post("/api/cluster/check-outlines", headers={"X-Studio-Channel": "padre_mx"}, json={})
    assert r_chk_mx.status_code == 200, r_chk_mx.text
    assert r_chk_mx.json().get("ok") is True
    for _ in range(40):
        if not cs_mx.state.get("running"):
            break
        _time.sleep(0.05)


def test_push_and_run_outlines_visibility_and_sync_across_both_channels(isolated_writer_env, monkeypatch: pytest.MonkeyPatch):
    import threading as _threading
    import time as _time
    from shared.shared_license import generate_license_key, get_machine_hwids

    app, client, tmp_path = isolated_writer_env
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    # --- 1) NHẬT DRAMA: Đẩy & chạy luôn Dàn Ý -> Tab 1 /api/adas/ideas phải thấy ngay & tự hồi phục nếu index bị lệch ---
    ctx_jp = app.state.contexts["nhat_drama"]
    eng_jp = ctx_jp["adas_engine"]
    te_jp = ctx_jp["title_engine"]
    sb_jp = tmp_path / "nhat_drama"
    te_jp.history_dir = sb_jp / "lich_su_truyen"
    te_jp.archive_file = sb_jp / "lich_su_truyen" / "title_archive.json"
    te_jp.batches_dir = sb_jp / "lich_su_truyen" / "batches_tieu_de"
    te_jp.batches_dir.mkdir(parents=True, exist_ok=True)
    te_jp.config_file = sb_jp / "config.json"
    te_jp._archive = te_jp._load_archive()

    te_jp._archive["items"]["ST-PUSH-JP-1"] = {
        "story_id": "ST-PUSH-JP-1",
        "batch_id": "BATCH-JP-PUSH",
        "title_ja": "定年後、母が残した古い通帳の最後のページに書かれた名前",
        "title_vi": "Sau nghỉ hưu, cái tên ở trang cuối sổ tiết kiệm cũ",
        "mini_outline_vi": "Người con phát hiện sự thật qua trang cuối sổ tiết kiệm cũ.",
        "status": "ACCEPTED",
        "pillar": "secret_gratitude",
        "style_id": "S02",
        "mechanism_id": "found_object",
        "seed_card_id": "S00099",
        "seed_category": "A",
        "seed_elements_brief": "Sổ tiết kiệm cũ",
        "fingerprint": {},
    }

    gate_jp = _threading.Event()

    def _fake_jp_pipe(ma_id: str, *_args, only_outline: bool = False, **_kwargs):
        assert only_outline is True
        gate_jp.wait(timeout=3.0)
        pdir = eng_jp.projects_dir / ma_id
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "step3_architecture.txt").write_text(
            "STORY BIBLE\nSCENE LIST\nPART A\n" + ("第1部から第7部までの短い構成。" * 24),
            encoding="utf-8",
        )
        eng_jp._update_idea_record(ma_id, has_outline=True, status="OUTLINE_DONE", current_step="✅ Đã xong Dàn Ý Step 3 (900B)")
        return {"ma_id": ma_id, "only_outline": True, "has_outline": True}

    monkeypatch.setattr(eng_jp, "run_single_idea_pipeline_sync", _fake_jp_pipe)
    monkeypatch.setattr(eng_jp.video_pipeline, "is_running", False, raising=False) if eng_jp.video_pipeline else None
    from channels.nhat_drama.backend import chatgpt_web_client as jp_cgw

    monkeypatch.setattr(jp_cgw, "ensure_all_saved_chatgpt_accounts_open", lambda **_kw: None)
    monkeypatch.setattr(jp_cgw, "check_all_web_accounts_status", lambda **_kw: {"accounts": {"acc_1": {"logged_in": True}}})
    monkeypatch.setattr(jp_cgw, "sweep_completed_and_idle_tabs_across_all_accounts", lambda **_kw: None)

    r_jp = client.post(
        "/api/title-engine/push-to-outlines",
        headers={"X-Studio-Channel": "nhat_drama"},
        json={"story_ids": ["ST-PUSH-JP-1"], "run_outlines_now": True, "ai_provider": "chatgpt_web"},
    )
    assert r_jp.status_code == 200, r_jp.text
    d_jp = r_jp.json()
    assert d_jp["ma_ids"] == ["N0001"]
    assert d_jp["run_started"] is True
    assert d_jp.get("run_error", "") == ""

    ideas_live = client.get("/api/adas/ideas", headers={"X-Studio-Channel": "nhat_drama"}).json()["ideas"]
    n1 = next((x for x in ideas_live if x["ma_id"] == "N0001"), None)
    assert n1 is not None and n1["status"] == "RUNNING"

    # Giả lập index bị ghi đè trống trong lúc chạy -> _update_idea_record & GET /api/adas/ideas vẫn tự khôi phục N0001
    eng_jp.save_ideas_list([])
    eng_jp._last_disk_sync_ts = 0.0
    eng_jp._update_idea_record("N0001", current_step="STEP 3: Đang chạy lại từ idea_info")
    ideas_healed = client.get("/api/adas/ideas", headers={"X-Studio-Channel": "nhat_drama"}).json()["ideas"]
    assert any(x["ma_id"] == "N0001" for x in ideas_healed)

    gate_jp.set()
    for _ in range(80):
        st_j = client.get("/api/adas/status", headers={"X-Studio-Channel": "nhat_drama"}).json()
        if st_j.get("status") != "running":
            break
        _time.sleep(0.05)

    ideas_done = client.get("/api/adas/ideas", headers={"X-Studio-Channel": "nhat_drama"}).json()["ideas"]
    n1_done = next(x for x in ideas_done if x["ma_id"] == "N0001")
    assert n1_done["has_outline"] is True
    assert n1_done["status"] == "OUTLINE_DONE"

    # Kiểm tra trả run_error rõ khi dây chuyền bận Thumbnail riêng (không tự chạy được)
    te_jp._archive["items"]["ST-PUSH-JP-2"] = {
        "story_id": "ST-PUSH-JP-2",
        "batch_id": "BATCH-JP-PUSH",
        "title_ja": "二通目の遺言書に残された父の本当の住所",
        "status": "ACCEPTED",
        "fingerprint": {},
    }
    eng_jp.is_running = True
    eng_jp._run_worker_active = False
    try:
        r_blk = client.post(
            "/api/title-engine/push-to-outlines",
            headers={"X-Studio-Channel": "nhat_drama"},
            json={"story_ids": ["ST-PUSH-JP-2"], "run_outlines_now": True},
        )
        assert r_blk.status_code == 200
        db = r_blk.json()
        assert db["pushed_count"] == 1
        assert db["run_started"] is False
        assert db["run_error"]
    finally:
        eng_jp.is_running = False

    # --- 2) ÔNG GIÀ MEXICO: Đẩy & Chạy Luôn Dàn Ý (run_outlines_now=True) ---
    ctx_mx = app.state.contexts["padre_mx"]
    eng_mx = ctx_mx["adas_engine"]
    te_mx = ctx_mx["title_engine"]
    sb_mx = tmp_path / "padre_mx"
    te_mx.history_dir = sb_mx / "lich_su_truyen"
    te_mx.archive_file = sb_mx / "lich_su_truyen" / "title_archive.json"
    te_mx.batches_dir = sb_mx / "lich_su_truyen" / "batches_tieu_de"
    te_mx.batches_dir.mkdir(parents=True, exist_ok=True)
    te_mx.config_file = sb_mx / "config.json"
    te_mx._archive = te_mx._load_archive()

    te_mx._archive["items"]["ST-PUSH-MX-1"] = {
        "story_id": "ST-PUSH-MX-1",
        "batch_id": "BATCH-MX-PUSH",
        "title_es": "Mi nuera cambió la cerradura mientras yo pagaba las deudas de la casa en Puebla",
        "title_vi": "Con dâu đổi khóa nhà khi tôi đang trả nợ thay gia đình ở Puebla",
        "status": "ACCEPTED",
        "candidate_v52": {"branch": "herencia_oculta"},
    }

    gate_mx = _threading.Event()

    def _fake_mx_proj(ma_id: str, *_args, only_outline: bool = False, **_kwargs):
        assert only_outline is True
        gate_mx.wait(timeout=3.0)
        pdir = eng_mx.projects_dir / ma_id
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "step3_architecture.txt").write_text(
            "CANON_TABLE\nPART 1-7\n" + ("Resumen breve de conflicto en Puebla. " * 20),
            encoding="utf-8",
        )
        eng_mx._update_idea_record(ma_id, has_outline=True, status="OUTLINE_READY", current_step="👀 Đã xong Dàn ý — Chờ kiểm tra/Duyệt")
        return {"ma_id": ma_id, "ok": True, "mode": "OUTLINE_ONLY"}

    monkeypatch.setattr(eng_mx, "run_single_project", _fake_mx_proj)
    r_mx = client.post(
        "/api/title-engine/push-to-outlines",
        headers={"X-Studio-Channel": "padre_mx"},
        json={"story_ids": ["ST-PUSH-MX-1"], "run_outlines_now": True, "ai_provider": "chatgpt_web"},
    )
    assert r_mx.status_code == 200, r_mx.text
    d_mx = r_mx.json()
    assert d_mx["ma_ids"] == ["MX0001"]
    assert d_mx["run_started"] is True
    assert d_mx.get("run_error", "") == ""

    ideas_mx_live = client.get("/api/adas/ideas", headers={"X-Studio-Channel": "padre_mx"}).json()["ideas"]
    mx1 = next((x for x in ideas_mx_live if x["ma_id"] == "MX0001"), None)
    assert mx1 is not None and mx1["status"] == "RUNNING"

    gate_mx.set()
    for _ in range(80):
        st_m = client.get("/api/adas/status", headers={"X-Studio-Channel": "padre_mx"}).json()
        if not st_m.get("running"):
            break
        _time.sleep(0.05)

    ideas_mx_done = client.get("/api/adas/ideas", headers={"X-Studio-Channel": "padre_mx"}).json()["ideas"]
    mx1_done = next(x for x in ideas_mx_done if x["ma_id"] == "MX0001")
    assert mx1_done["has_outline"] is True
    assert mx1_done["status"] == "OUTLINE_READY"


def test_shared_dedup_funnel_hybrid_core_lock_verbatim_and_429(tmp_path: Path):
    import importlib

    sc_jp = importlib.import_module("channels.nhat_drama.adas_skills.01_story_title_history.scripts.story_cards")
    from channels.padre_mx.backend import story_cards_mx as sc_mx
    from shared import shared_dedup_funnel as df

    items = []
    fps = {}
    script_texts = {}
    topics = [
        ("nurse hospital night shift", "pension bank card audit", "rural clinic emergency"),
        ("retired carpenter workshop", "bridge blueprint scandal", "mountain village landslide"),
        ("ramen shop apprentice", "secret broth recipe ledger", "downtown eviction notice"),
        ("high school janitor", "lost scholarship envelope", "graduation auditorium speech"),
        ("lighthouse keeper retirement", "harbor storm rescue boat", "coast guard medal"),
    ]
    for i in range(1, 66):
        mid = f"N{i:04d}"
        t = topics[i % len(topics)]
        fp = {
            "XƯƠNG_SỐNG": f"Nhân vật chính thứ {i} làm nghề {t[0]} phát hiện {t[1]} trong vụ {t[2]}.",
            "D1": f"Nhân vật chính làm {t[0]} số {i}",
            "D2": f"Biến cố {t[1]} ở vùng số {i % 7}",
            "D3": f"Động lực điều tra {t[2]} vào năm thứ {i % 9 + 1}",
            "D6": f"Vật chứng hồ sơ số {i}A và băng ghi âm {i}B",
            "D7": f"Bối cảnh khu phố {i}",
        }
        if i == 7:
            fp = {
                "XƯƠNG_SỐNG": "Ông lão giả vờ phá sản bán nhà để thử lòng ba đứa con ruột và phát hiện chỉ cô con dâu út lén trả viện phí.",
                "D1": "Cha già từng làm chủ xưởng in giả vờ trắng tay ở tuổi bảy mươi hai",
                "D2": "Các con ruột đòi chia tài sản rồi bỏ rơi cha ngày xuất viện",
                "D3": "Thử lòng hiếu thảo bằng tin giả phá sản và sang tên sổ tiết kiệm cho người thật lòng",
                "D6": "Hợp đồng thế chấp nhà máy in cũ",
                "D7": "Bệnh viện thành phố Osaka",
            }
        elif i == 51:
            fp = {
                "XƯƠNG_SỐNG": "Người cha cao tuổi đóng kịch vỡ nợ mất hết tài sản nhằm kiểm tra tấm lòng đàn con, lộ mặt đứa con cả tham lam và con dâu nghèo cưu mang.",
                "D1": "Bố già cựu giám đốc đồn điền đóng vai phá sản năm bảy mươi lăm tuổi",
                "D2": "Đám con đẻ quay lưng không cho ở nhờ khi tưởng ông hết tiền",
                "D3": "Thử thách lòng hiếu thảo bằng kịch bản vỡ nợ giả và trao gia sản cho người chăm sóc",
                "D6": "Chứng thư đất vườn trà ở Kyoto",
                "D7": "Nhà trọ cũ ngoại ô Sapporo",
            }
        sha = hashlib.sha256(mid.encode()).hexdigest()
        items.append({"ma_id": mid, "sha256": sha, "title_ja": f"Titulo {mid}"})
        fps[mid] = fp
        script_texts[mid] = f"Bài {mid} kể chuyện {t[0]} {t[1]} " * 25

    shared_copy = "Đúng vào đêm mưa tầm tã năm hai nghìn không trăm hai mươi hai khi bản di chúc được mở trước mặt cả họ hàng " * 8
    script_texts["N0010"] = shared_copy + "phần kết của bài mười riêng biệt hoàn toàn."
    script_texts["N0042"] = "Phần mở đầu hoàn toàn khác biệt. " + shared_copy

    verbatim_hits = {}
    selected, stats = df.select_candidate_pairs(
        query_items=items,
        pool_items=items,
        fps=fps,
        existing_cache={},
        top_k=16,
        prefilter_mode="hybrid",
        embed_cache_path=tmp_path / "emb.npz",
        allow_embed_download=False,
        script_texts=script_texts,
        verbatim_out=verbatim_hits,
    )
    sel_set = {tuple(sorted(p)) for p in selected}
    assert stats["raw_possible_pairs"] == 65 * 64 // 2
    assert stats["savings_pct"] > 30.0
    assert ("N0007", "N0051") in sel_set
    assert ("N0010", "N0042") in verbatim_hits
    assert ("N0010", "N0042") in sel_set

    # Khóa Lõi (D1 + D2 + D3 >= 50%) chặn ca đổi vỏ D6..D10 khiến tổng < 30%
    dims_disguised = {f"D{k}": 0 for k in range(1, 11)}
    dims_disguised["D1"] = 2
    dims_disguised["D2"] = 1
    dims_disguised["D3"] = 1
    core_jp = df.compute_core_overlap_pct(dims_disguised, sc_jp.CONTENT_DIMS)
    core_mx = df.compute_core_overlap_pct(dims_disguised, sc_mx.CONTENT_DIMS)
    assert core_jp is not None and core_jp >= 50.0
    assert core_mx is not None and core_mx >= 50.0
    assert df.pair_is_duplicate(28.0, core_jp, cluster_threshold=30.0, core_lock_pct=50.0) == (True, "core_lock")
    assert df.pair_is_duplicate(22.0, None, cluster_threshold=30.0, core_lock_pct=50.0) == (False, "")

    # Kiểm chứng Backtest Recall trên cặp trùng giả lập
    rec_cache = {
        df.pair_key(items[6]["sha256"], items[50]["sha256"]): {"pct": 68.0, "core_pct": 85.0},
    }
    bt = df.backtest_prefilter_recall(
        items=items,
        fps=fps,
        full_cache=rec_cache,
        min_positive_pct=25.0,
        top_k=16,
        prefilter_mode="tfidf",
        allow_embed_download=False,
    )
    assert bt["positives_count"] == 1
    assert bt["recall_pct"] == 100.0

    # Phân tích 429 reset & fast-fail
    assert df.parse_429_reset_seconds("Quota exceeded (reset after 29m)") == 1740.0
    assert df.parse_429_reset_seconds("Rate limit reset after 1m 59s") == 119.0
    assert df.parse_429_reset_seconds("retry in 2s") == 2.0
    fatal, wait_long, msg_long = df.resolve_retry_wait_or_fatal(
        "HTTP 503 [codex/gpt-5.6-sol] [429] (reset after 29m)", "cx/gpt-5.6-sol", 1
    )
    assert fatal is True and wait_long == 0 and "ChatGPT Web" in msg_long
    fatal_s, wait_s, _ = df.resolve_retry_wait_or_fatal("HTTP 503 [429] (reset after 2s)", "gemini", 1)
    assert fatal_s is False and wait_s == 4


def test_no_50_outline_limit_core_lock_provider_switch_and_api(isolated_writer_env, monkeypatch):
    import time as _time
    from channels.nhat_drama.backend import nine_router_client as nr_jp
    from channels.nhat_drama.backend import story_diversity as sd_jp
    from channels.padre_mx.backend import nine_router_client as nr_mx
    from channels.padre_mx.backend import story_diversity as sd_mx
    from shared import shared_dedup_funnel as df
    from shared.shared_license import generate_license_key, get_machine_hwids

    app, client, tmp_path = isolated_writer_env
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    # 1) Test fast-fail 429 dài hạn (>120s) qua đường chat_completion() -> _ask_nine_router() và fallback ChatGPT Web ở cả 2 kênh
    ss_jp = app.state.contexts["nhat_drama"]["story_service"]
    ss_mx = app.state.contexts["padre_mx"]["story_service"]
    nr_jp.save_nine_router_config(ss_jp.root_dir, {"model": "cx/gpt-5.6-sol", "auto_rotate": False})
    nr_mx.save_nine_router_config(ss_mx.root_dir, {"model": "cx/gpt-5.6-sol", "auto_rotate": False})

    jp_calls = {"n": 0}
    mx_calls = {"n": 0}

    def _http_429_jp(*_args, **_kwargs):
        jp_calls["n"] += 1
        raise nr_jp.NineRouterError('HTTP 503 từ 9router: [codex/gpt-5.6-sol] [429] (reset after 29m)')

    def _http_429_mx(*_args, **_kwargs):
        mx_calls["n"] += 1
        raise nr_mx.NineRouterError('HTTP 503 từ 9router: [codex/gpt-5.6-sol] [429] (reset after 29m)')

    monkeypatch.setattr(nr_jp, "_http_json", _http_429_jp)
    monkeypatch.setattr(nr_mx, "_http_json", _http_429_mx)
    with pytest.raises(nr_jp.NineRouterError, match="tạm hết hạn mức") as e_jp:
        ss_jp._ask_nine_router("JOB_JP", "sys\nusr", lambda s: s)
    assert "5 Nick ChatGPT Web" in str(e_jp.value) and jp_calls["n"] == 1
    with pytest.raises(nr_mx.NineRouterError, match="tạm hết hạn mức") as e_mx:
        ss_mx._ask_nine_router("JOB_MX", "sys\nusr", lambda s: s)
    assert "5 Nick ChatGPT Web" in str(e_mx.value) and mx_calls["n"] == 1

    from channels.nhat_drama.backend import chatgpt_web_client as cwc_jp
    from channels.padre_mx.backend import chatgpt_web_client as cwc_mx

    class _FakeWebSession:
        def __init__(self, *args, **kwargs):
            self.acc_id = "acc_1"
            self.cfg = {"label": "Nick 1"}

        def open_session_tab(self) -> bool:
            return True

        def close_session_tab(self, keep_open: bool = False):
            return None

    monkeypatch.setattr(cwc_jp, "ChatGPTWebSession", _FakeWebSession)
    monkeypatch.setattr(cwc_mx, "ChatGPTWebSession", _FakeWebSession)
    monkeypatch.setattr(sd_jp, "send_complete", lambda *_a, **_k: ('{"scores": []}', None))
    monkeypatch.setattr(sd_mx, "send_complete", lambda *_a, **_k: ('{"scores": []}', None))
    assert ss_jp._ask("JOB_JP", "prompt", json.loads, use_nine_router=False) == {"scores": []}
    assert ss_mx._ask("JOB_MX", "prompt", json.loads, use_nine_router=False) == {"scores": []}

    # 2) Test vượt mốc 50 dàn ý (60 dàn ý) + Khóa Lõi + Phễu Top-K + API /check-outlines & /backtest cho CẢ 2 KÊNH
    emb_cleanup: list[Path] = []
    try:
        for ch_key, prefix in (("nhat_drama", "JP"), ("padre_mx", "MX")):
            ctx = app.state.contexts[ch_key]
            cs = ctx["cluster_service"]
            sb = tmp_path / ch_key
            emb_p = cs.root_dir / "lich_su_truyen" / "embedding_cache.npz"
            if not emb_p.exists():
                emb_cleanup.append(emb_p)
            cs.cache_path = sb / "lich_su_truyen" / "pair_scores_cache.json"
            cs.outline_cache_path = sb / "lich_su_truyen" / "pair_outline_cache.json"
            cs.outline_report_path = sb / "lich_su_truyen" / "BAO_CAO_TRUNG_DAN_Y.json"
            cs.registry_path = sb / "lich_su_truyen" / "cluster_registry.json"

            # Lưu & kiểm tra config mở rộng qua HTTP API
            r_cfg = client.post(
                "/api/nine-router/config",
                headers={"X-Studio-Channel": ch_key},
                json={
                    "base_url": "http://127.0.0.1:20128/v1",
                    "model": "oc/deepseek-v4.1-flash-free",
                    "workers": 4,
                    "provider_mode": "chatgpt_web",
                    "prefilter_mode": "tfidf",
                    "top_k": 16,
                    "batch_size": 8,
                    "core_lock_pct": 50.0,
                },
            )
            assert r_cfg.status_code == 200, r_cfg.text
            got_raw = client.get("/api/nine-router/config", headers={"X-Studio-Channel": ch_key}).json()
            got_cfg = got_raw.get("config") if isinstance(got_raw.get("config"), dict) else got_raw
            assert got_cfg["provider_mode"] == "chatgpt_web"
            assert got_cfg["top_k"] == 16 and got_cfg["batch_size"] == 8 and got_cfg["core_lock_pct"] == 50.0

            # Tạo 60 Dàn Ý mới + 3 Kịch bản kho cũ
            items_created = []
            for idx in range(1, 61):
                mid = f"{prefix}D{idx:04d}"
                pdir = cs.projects_dir / mid
                pdir.mkdir(parents=True, exist_ok=True)
                s3_txt = (
                    f"PART 1..7 outline {mid} about unique case #{idx} in district {idx % 11}. " * 18
                )
                if idx in (1, 58):
                    s3_txt = (
                        "PART 1..7 hidden will forged bank guarantee estranged son hospital betrayal test. " * 18
                    )
                (pdir / "step3_architecture.txt").write_text(s3_txt, encoding="utf-8")
                (pdir / "idea_info.json").write_text(
                    json.dumps({"ma_id": mid, "locked_title": f"Titulo {mid}"}), encoding="utf-8"
                )
                sha = hashlib.sha256(s3_txt.encode("utf-8")).hexdigest()
                fp_body = {
                    "XƯƠNG_SỐNG": (
                        "Cha giả bệnh nặng thử lòng con trai với bản di chúc giấu trong tủ cũ"
                        if idx in (1, 58)
                        else f"Cốt truyện độc lập số {idx} nghề nghiệp {idx * 7}"
                    ),
                    "D1": "Cha già thử lòng con bằng tin phá sản" if idx in (1, 58) else f"Nhân vật {idx}",
                    "D2": "Con trưởng đuổi cha ra khỏi cửa" if idx in (1, 58) else f"Biến cố {idx}",
                    "D3": "Lật tẩy âm mưu thừa kế" if idx in (1, 58) else f"Động cơ {idx}",
                    "D6": f"Vật chứng riêng số {idx}",
                }
                (pdir / "dau_van_tay_dan_y.json").write_text(
                    json.dumps({"sha256": sha, "noi_dung": fp_body}, ensure_ascii=False),
                    encoding="utf-8",
                )
                items_created.append((mid, sha))

            # Cho mock ChatGPT Web sẵn sàng không cần Chrome thật & mock _judge_blocks trên story_service
            monkeypatch.setattr(cs, "_ensure_ai_provider_ready", lambda *a, **k: (False, {}))
            bct_dir = cs.root_dir / "lich_su_truyen" / "bao_cao_trung"
            existing_bct = {p.name for p in bct_dir.iterdir()} if bct_dir.exists() else set()
            seen_batch_flags = []

            def _fake_judge_blocks(anchor, others, _formatted, _tag, _out_dir, **_kwargs):
                assert _kwargs.get("use_nine_router") is False
                assert len(others) <= 8
                seen_batch_flags.append((len(others), _kwargs.get("use_nine_router")))
                details_out = _kwargs.get("details_out")
                res = {}
                for b in others:
                    key_sorted = tuple(sorted((anchor, b)))
                    if set(key_sorted) == {f"{prefix}D0001", f"{prefix}D0058"}:
                        pct = 26.0
                        dims = {"D1": 2, "D2": 2, "D3": 0, **{f"D{k}": 0 for k in range(4, 11)}}
                        core = 66.7
                    else:
                        pct = 8.0
                        dims = {f"D{k}": 0 for k in range(1, 11)}
                        core = 0.0
                    res[key_sorted] = pct
                    if isinstance(details_out, dict):
                        details_out[key_sorted] = {"pct": pct, "core_pct": core, "dims": dims}
                return res

            monkeypatch.setattr(cs.story_service, "_judge_blocks", _fake_judge_blocks)

            r_run = client.post(
                "/api/cluster/check-outlines",
                headers={"X-Studio-Channel": ch_key},
                json={
                    "cluster_threshold": 30.0,
                    "max_scripts": 0,
                    "mode": "tfidf",
                    "top_k": 16,
                    "batch_size": 8,
                    "core_lock_pct": 50.0,
                    "provider_mode": "chatgpt_web",
                },
            )
            assert r_run.status_code == 200, r_run.text
            for _ in range(400):
                st = client.get("/api/cluster/status", headers={"X-Studio-Channel": ch_key}).json()
                if not st.get("running"):
                    break
                _time.sleep(0.05)

            assert not st.get("running"), f"{ch_key} vẫn đang chạy: {st}"
            assert not (isinstance(st.get("result"), dict) and st["result"].get("error")), f"{ch_key} worker lỗi: {st}"
            raw_rep = client.get("/api/cluster/outline-report", headers={"X-Studio-Channel": ch_key}).json()
            rep = raw_rep.get("outline_report") if isinstance(raw_rep, dict) and "outline_report" in raw_rep else raw_rep
            assert isinstance(rep, dict) and rep.get("tong_dan_y_moi") == 60, f"{ch_key} rep={raw_rep} st={st}"
            assert rep.get("core_lock_pct") == 50.0
            assert rep.get("prefilter_stats", {}).get("savings_pct", 0) > 20.0
            by_mid = {x["ma_id"]: x for x in rep.get("chi_tiet_bai", [])}
            assert by_mid[f"{prefix}D0058"]["outline_pass"] is False
            assert by_mid[f"{prefix}D0058"].get("core_blocked") is True
            # V2.4.0 đồng bộ cả 2 kênh: cụm Dàn Ý không đụng Kịch Bản cũ sẽ giữ 1 đại diện ở 01_DAT (59 Đạt / 1 Bị chặn)
            # đồng thời gom cả 2 bài trùng nhau vào chung 1 folder CUM_ ở 02_TRUNG.
            assert by_mid[f"{prefix}D0001"]["outline_pass"] is True
            assert by_mid[f"{prefix}D0001"].get("cluster_id")
            assert by_mid[f"{prefix}D0001"].get("cluster_id") == by_mid[f"{prefix}D0058"].get("cluster_id")
            assert rep.get("so_dan_y_dat") == 59
            assert rep.get("so_dan_y_trung") == 1
            assert rep.get("so_cum_trung") == 1

            # Kiểm chứng Backtest API trên chính cache vừa tạo
            bt_res = client.post(
                "/api/cluster/backtest?kind=outlines&min_positive_pct=20&prefilter_mode=tfidf",
                headers={"X-Studio-Channel": ch_key},
            )
            assert bt_res.status_code == 200, bt_res.text
            assert bt_res.json()["recall_pct"] == 100.0
            assert len(seen_batch_flags) > 0
            if bct_dir.exists():
                import shutil as _shutil
                for sub in bct_dir.iterdir():
                    if sub.name not in existing_bct:
                        _shutil.rmtree(sub, ignore_errors=True)
    finally:
        for p in emb_cleanup:
            if p.exists():
                p.unlink(missing_ok=True)


def test_smart_model_auto_selection_rotation_and_web_fallback(isolated_writer_env, monkeypatch):
    from channels.nhat_drama.backend import chatgpt_web_client as cwc_jp
    from channels.nhat_drama.backend import nine_router_client as nr_jp
    from channels.nhat_drama.backend import story_diversity as sd_jp
    from channels.padre_mx.backend import chatgpt_web_client as cwc_mx
    from channels.padre_mx.backend import nine_router_client as nr_mx
    from channels.padre_mx.backend import story_diversity as sd_mx
    from shared import shared_model_rotator as mr
    from shared.shared_license import generate_license_key, get_machine_hwids

    mr.clear_all_model_rotators()
    app, client, tmp_path = isolated_writer_env
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    # 1) Kiểm tra tự nâng cấp model lỗi thời & xếp hạng ưu tiên thông minh
    assert mr._resolve_model_for_read("ag/gemini-4-hydrogen-medium", {"model": "ag/gemini-4-hydrogen-medium"}) == "auto"
    assert mr._resolve_model_for_read("cx/gpt-6-luna", {"model": "cx/gpt-6-luna", "auto_rotate": True}) == "cx/gpt-6-luna"

    ranked = mr.sort_models_smart([
        "oc/deepseek-v4.1-flash-free",
        "ag/gemini-4-hydrogen-medium",
        "cx/gpt-6-luna",
        "gemini/gemini-3.5-flash-lite",
        "gemini/gemini-3.6-flash",
        "check-300",
    ])
    assert ranked[0] == "check-300"
    assert ranked[1] == "gemini/gemini-3.6-flash"
    assert ranked[2] == "gemini/gemini-3.5-flash-lite"
    assert ranked.index("cx/gpt-6-luna") < ranked.index("ag/gemini-4-hydrogen-medium")
    assert ranked.index("ag/gemini-4-hydrogen-medium") < ranked.index("oc/deepseek-v4.1-flash-free")

    # 2) Mô phỏng xoay vòng model sống trên cả 2 kênh + API /test + /status + nối tiếp 5 Nick ChatGPT Web khi cạn sạch
    cg_dir = tmp_path / "cg_profiles"
    (cg_dir / "BROWSER_PROFILE" / "Default").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STUDIO_SHARED_CHATGPT_DIR", str(cg_dir))

    catalog = [
        "ag/gemini-4-hydrogen-medium",
        "ag/claude-sonnet-4-6",
        "gemini/gemini-3-flash-preview",
        "gemini/gemini-3.6-flash",
        "gemini/gemini-3.5-flash-lite",
        "cx/gpt-6-luna",
        "oc/deepseek-v4.1-flash-free",
    ]
    fail_state = {"exhaust_36": False, "exhaust_35": False, "exhaust_all": False}
    seen_models = []

    def _make_mock_http(nr_mod):
        def _mock_http(method: str, url: str, headers: dict, payload=None, timeout_sec: float = 30.0):
            if method.upper() == "GET" and url.endswith("/models"):
                return {"data": [{"id": m} for m in catalog]}
            m = str((payload or {}).get("model") or "")
            seen_models.append(m)
            if m.startswith("ag/"):
                raise nr_mod.NineRouterError(f"HTTP 503 từ 9router: [antigravity/{m}] [403]: HTTP 403")
            if m.startswith("oc/"):
                raise nr_mod.NineRouterError("HTTP 429 từ 9router: Rate limit exceeded")
            if m == "gemini/gemini-3-flash-preview":
                raise nr_mod.NineRouterError("HTTP 503 từ 9router: [429] (reset after 10m)")
            if fail_state["exhaust_all"]:
                raise nr_mod.NineRouterError("HTTP 503 từ 9router: [429] (reset after 29m)")
            if m == "gemini/gemini-3.6-flash" and fail_state["exhaust_36"]:
                raise nr_mod.NineRouterError("HTTP 503 từ 9router: [429] (reset after 29m)")
            if m == "gemini/gemini-3.5-flash-lite" and fail_state["exhaust_35"]:
                raise nr_mod.NineRouterError("HTTP 503 từ 9router: [429] (reset after 29m)")
            return {"choices": [{"message": {"content": json.dumps({"ok_model": m})}}]}
        return _mock_http

    monkeypatch.setattr(nr_jp, "_http_json", _make_mock_http(nr_jp))
    monkeypatch.setattr(nr_mx, "_http_json", _make_mock_http(nr_mx))

    try:
        for ch_key, nr_mod, sd_mod, cwc_mod in (
            ("nhat_drama", nr_jp, sd_jp, cwc_jp),
            ("padre_mx", nr_mx, sd_mx, cwc_mx),
        ):
            mr.clear_all_model_rotators()
            fail_state["exhaust_36"] = False
            fail_state["exhaust_35"] = False
            fail_state["exhaust_all"] = False

            ss = app.state.contexts[ch_key]["story_service"]
            ss.reset_runtime_fallback()

            # Lưu auto & test API /api/nine-router/test dò model sống
            r_save = client.post(
                "/api/nine-router/config",
                headers={"X-Studio-Channel": ch_key},
                json={
                    "base_url": f"http://rot-{ch_key}.local:20128/v1",
                    "model": "auto",
                    "workers": 3,
                    "auto_rotate": True,
                    "auto_fallback_web": True,
                },
            )
            assert r_save.status_code == 200, r_save.text

            r_test = client.post(
                "/api/nine-router/test",
                headers={"X-Studio-Channel": ch_key},
                json={},
            )
            assert r_test.status_code == 200, r_test.text
            td = r_test.json()
            assert td["tested_model"] == "gemini/gemini-3.6-flash"
            assert "gemini/gemini-3.5-flash-lite" in td["healthy_models"]
            assert "cx/gpt-6-luna" in td["healthy_models"]

            r_st = client.get("/api/nine-router/status", headers={"X-Studio-Channel": ch_key})
            assert r_st.status_code == 200
            assert r_st.json()["active_model"] == "gemini/gemini-3.6-flash"

            # Lần 1: chạy mượt trên gemini/gemini-3.6-flash
            out1 = nr_mod.chat_completion("hello", root_dir=ss.root_dir)
            assert json.loads(out1)["ok_model"] == "gemini/gemini-3.6-flash"

            # Lần 2: gemini-3.6-flash hết 429 -> tự xoay ngay sang gemini-3.5-flash-lite trong cùng lệnh
            fail_state["exhaust_36"] = True
            out2 = nr_mod.chat_completion("hello 2", root_dir=ss.root_dir)
            assert json.loads(out2)["ok_model"] == "gemini/gemini-3.5-flash-lite"

            # Lần 3: gemini-3.5-flash-lite hết 429 -> tự xoay ngay sang cx/gpt-6-luna
            fail_state["exhaust_35"] = True
            out3 = nr_mod.chat_completion("hello 3", root_dir=ss.root_dir)
            assert json.loads(out3)["ok_model"] == "cx/gpt-6-luna"

            # Lần 4: tất cả 9router cạn sạch -> _ask tự nối tiếp sang 5 Nick ChatGPT Web!
            class _FakeWeb:
                def __init__(self, *a, **k):
                    self.acc_id = "acc_1"
                    self.cfg = {"label": "Nick 1"}

                def open_session_tab(self):
                    return True

                def close_session_tab(self, keep_open=False):
                    return None

            monkeypatch.setattr(cwc_mod, "ChatGPTWebSession", _FakeWeb)
            monkeypatch.setattr(sd_mod, "send_complete", lambda *_a, **_k: ('{"from_web": true}', None))
            fail_state["exhaust_all"] = True
            res_web = ss._ask(f"ROT_JOB_{ch_key}", "prompt", json.loads, use_nine_router=True)
            assert res_web == {"from_web": True}
            assert ss._auto_switched_to_web is True
    finally:
        mr.clear_all_model_rotators()


def test_cluster_progress_and_logger_cluster_category(isolated_writer_env, monkeypatch):
    """Đảm bảo category CLUSTER không bị nuốt log, progress nhảy từng bài >22%, và cooldown backoff 429 hoạt động."""
    import time as _t
    from shared import shared_model_rotator as mr
    from channels.nhat_drama.backend import logger_service as nd_log
    from channels.padre_mx.backend import logger_service as mx_log

    # 1) Category CLUSTER phải giữ nguyên nội dung thật ở cả 2 kênh
    for lmod in (nd_log, mx_log):
        msg, cat = lmod._normalize_cat_and_msg("CLUSTER", "🔄 Tự động xoay model thành công")
        assert cat == "CLUSTER"
        assert msg == "🔄 Tự động xoay model thành công"

    # 2) Exponential backoff khi cùng 1 model gặp quota_429 liên tiếp
    rot = mr.ModelRotator("http://backoff-test.local:20128/v1")
    _, cd1, _ = rot.record_failure("gemini/gemini-3.6-flash", "HTTP 429 quota exceeded")
    _, cd2, _ = rot.record_failure("gemini/gemini-3.6-flash", "HTTP 429 quota exceeded")
    _, cd3, _ = rot.record_failure("gemini/gemini-3.6-flash", "HTTP 429 quota exceeded")
    assert 299.0 <= cd1 <= 301.0
    assert 599.0 <= cd2 <= 601.0
    assert 1199.0 <= cd3 <= 1201.0
    rot.record_success("gemini/gemini-3.6-flash", 0.5)
    _, cd_after, _ = rot.record_failure("gemini/gemini-3.6-flash", "HTTP 429 quota exceeded")
    assert 299.0 <= cd_after <= 301.0

    # 3) _parallel gọi on_done ngay theo as_completed & giữ nguyên thứ tự trả về
    app, _client, tmp_path = isolated_writer_env
    cs = app.state.contexts["nhat_drama"]["cluster_service"]
    ss = cs.story_service
    done_order = []

    def _slow_first():
        _t.sleep(0.12)
        return "FIRST"

    def _fast_second():
        return "SECOND"

    res = ss._parallel(
        [_slow_first, _fast_second],
        workers=2,
        on_done=lambda d, tot, val: done_order.append((d, tot, val)),
    )
    assert res == ["FIRST", "SECOND"]
    assert done_order[0][2] == "SECOND"
    assert len(done_order) == 2

    # 4) _ensure_outline_and_ref_fingerprints phải cập nhật progress tăng dần 22 -> 31 theo từng dàn ý
    items = []
    for idx in range(4):
        d = tmp_path / f"ol_{idx}"
        d.mkdir(parents=True, exist_ok=True)
        src = d / f"outline_{idx}.txt"
        src.write_text(f"Noi dung dan y so {idx}", encoding="utf-8")
        items.append({
            "ma_id": f"N000{idx}",
            "kind": "new_outline",
            "dir": str(d),
            "source_path": str(src),
            "title_ja": f"Title {idx}",
            "has_fingerprint": False,
        })

    prog_trace = []
    orig_set = cs._set

    def _spy_set(**kwargs):
        if "progress" in kwargs:
            prog_trace.append((kwargs["progress"], kwargs.get("message", "")))
        return orig_set(**kwargs)

    monkeypatch.setattr(cs, "_set", _spy_set)
    monkeypatch.setattr(
        cs,
        "_extract_outline_fingerprint",
        lambda ma_id, txt, title_ja="", force=False, use_nine_router=True: {"D1": ma_id},
    )
    fps = cs._ensure_outline_and_ref_fingerprints(items, use_nine_router=False)
    assert len(fps) == 4
    nums = [p for p, _ in prog_trace]
    assert nums[0] == 22
    assert nums[-1] == 31
    assert len(set(nums)) >= 4, f"Progress bị đứng im: {prog_trace}"


def test_in_chat_web_d1_d10_extraction_for_outlines_and_scripts(isolated_writer_env, monkeypatch):
    """Kiểm chứng ChatGPT Web tự rút D1-D10 + Xương sống cho cả Dàn Ý & Kịch Bản ở 2 kênh, khớp SHA256 và 0 call 9router."""
    from shared import shared_dedup_funnel as df
    from shared.shared_license import generate_license_key, get_machine_hwids
    from channels.nhat_drama.backend import adas_script_engine as eng_jp_mod
    from channels.nhat_drama.backend import cluster_classifier as cc_jp
    from channels.nhat_drama.backend import story_diversity as sd_jp
    from channels.padre_mx.backend import adas_script_engine as eng_mx_mod
    from channels.padre_mx.backend import cluster_classifier as cc_mx
    from channels.padre_mx.backend import story_cards_mx as sc_mx

    app, client, _tmp_path = isolated_writer_env
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    # 1) Kiểm tra config mặc định auto_extract_d1_d10_web=True và API cập nhật qua /api/projects/config cả 2 kênh
    for ch in ("nhat_drama", "padre_mx"):
        r_cfg = client.get("/api/projects/config", headers={"X-Studio-Channel": ch})
        assert r_cfg.status_code == 200
        d_cfg = r_cfg.json().get("config", r_cfg.json())
        assert d_cfg.get("auto_extract_d1_d10_web") is True
        r_upd = client.post(
            "/api/projects/config",
            headers={"X-Studio-Channel": ch},
            json={"auto_extract_d1_d10_web": False},
        )
        assert r_upd.status_code == 200
        r_rst = client.post(
            "/api/projects/config",
            headers={"X-Studio-Channel": ch},
            json={"auto_extract_d1_d10_web": True},
        )
        assert r_rst.status_code == 200

    sample_d1_d10_json = json.dumps({
        "XƯƠNG_SỐNG": "Người cha già làm thợ mộc giấu sổ đỏ thật -> con dâu làm giả giấy bán nhà -> bước ngoặt công chứng viên kiểm tra dấu -> trả giá pháp lý.",
        "D1": "Cha già nhẫn nhịn và con dâu tham lam mưu chiếm căn nhà tổ tiên.",
        "D2": "Khế ước ủy quyền cũ đã bị hủy từ trước nhưng con dâu tưởng còn hiệu lực.",
        "D3": "Mở đầu ăn bữa cơm lạnh -> con dâu ép ký giấy -> cha giả vờ lú lẫn -> công chứng viên tới -> lộ bản hủy -> cảnh sát điều tra -> con dâu phá sản -> cha về xưởng cũ.",
        "D4": "Con dâu mất quyền thừa kế và bị truy tố giả mạo chữ ký.",
        "D5": "Khoảnh khắc đưa cuốn sổ đóng dấu treo tường trước mặt thông gia.",
        "D6": "Thợ đóng tủ gỗ ở vùng quê và gia đình ba thế hệ.",
        "D7": "Vi bằng công chứng có dấu niêm phong năm 2022 và sao kê ngân hàng.",
        "D8": "Sự tử tế âm thầm luôn thắng lòng tham tính toán.",
        "D9": "Đứa cháu nội âm thầm quay lại video ép ký hợp đồng.",
        "D10": "Chiếc đồng hồ quả lắc khắc ngày mất của người vợ.",
    }, ensure_ascii=False)

    # 2) Kênh Nhật Drama: Dàn Ý (STEP 3) + Kịch Bản hoàn chỉnh (STEP 4-6) rút D1-D10 trên Web
    eng_jp = app.state.contexts["nhat_drama"]["adas_engine"]
    cs_jp = app.state.contexts["nhat_drama"]["cluster_service"]
    eng_jp.skip_thumbnail_generation = True
    n1_dir = eng_jp.projects_dir / "N_WEB_01"
    n1_dir.mkdir(parents=True, exist_ok=True)
    n1_idea = {
        "ma_id": "N_WEB_01",
        "draft_title_ja": "七十二歳の父が残した古い時計の真実",
        "locked_title": "七十二歳の父が残した古い時計の真実",
        "title_engine_story_id": "TE-JP-WEB-01",
        "title_handoff_context": "LOCKED_TITLE: 七十二歳の父が残した古い時計の真実",
    }
    (n1_dir / "idea_info.json").write_text(json.dumps(n1_idea, ensure_ascii=False), encoding="utf-8")
    (n1_dir / "title_handoff_22_fields.txt").write_text("LOCKED_TITLE: 七十二歳の父が残した古い時計の真実\n", encoding="utf-8")
    eng_jp.save_ideas_list([n1_idea])

    jp_chat_log = []
    jp_fail_d10 = {"script": False}

    class _FakeWebSessionJP:
        def __init__(self, project_id="", acc_id="acc_1", exclude_accs=None, cg_project_url=None, **kwargs):
            self.project_id = project_id
            self.acc_id = acc_id or "acc_1"
            self.port = 9222
            self.cfg = {"label": f"Mock-{self.acc_id}", "port": 9222}
            self.cg_project_url = cg_project_url
            self.cur_chat = ""

        def open_session_tab(self, *a, **k):
            return True

        def create_project_only_on_chatgpt(self, project_name="ProjTest", should_stop_cb=None):
            return {
                "cg_project_id": "g-p-testmock01",
                "project_url": "https://chatgpt.com/g/g-p-testmock01/project",
                "project_name": project_name,
            }

        def set_project_url(self, url):
            self.cg_project_url = url

        def start_fresh_chat(self, step_name="", label="", lock_thinking_medium=True):
            self.cur_chat = step_name or label
            jp_chat_log.append(("NEW_CHAT", self.cur_chat))
            return True

        def close_session_tab(self, keep_open=False):
            return True

        def send_prompt_and_wait(self, prompt, **kwargs):
            lbl = kwargs.get("step_label", "")
            jp_chat_log.append(("PROMPT", lbl, self.cur_chat))
            if lbl.startswith("STEP_3"):
                return "STORY BIBLE: 72-year-old carpenter\nLOGIC LEDGER\nPART_A_SCENE_PLAN\n" + ("設定詳細" * 200)
            if lbl.startswith("D1_D10_DY"):
                return f"```json\n{sample_d1_d10_json}\n```"
            if lbl.startswith("D1_D10_KB"):
                if jp_fail_d10["script"]:
                    return "Không phải JSON hợp lệ đâu"
                return sample_d1_d10_json
            if "PART_A" in lbl or "PART_B" in lbl or "PART_C" in lbl:
                return "私は七十二歳の木工職人だった。" * 1000
            if lbl.startswith("STEP_6"):
                return "TITLE: Test\nDESCRIPTION: Test SEO metadata content " + ("詳細説明" * 80)
            return "OK"

    monkeypatch.setattr(eng_jp_mod, "ChatGPTWebSession", _FakeWebSessionJP)
    monkeypatch.setattr(eng_jp_mod, "select_best_available_account", lambda *a, **kw: "acc_1")
    monkeypatch.setattr(eng_jp, "_acquire_acc_tab_slot", lambda acc_id="acc_1": 1)
    monkeypatch.setattr(eng_jp, "_release_acc_tab_slot", lambda *a, **kw: None)

    # 2a) Chạy only_outline=True: rút D1-D10 ngay trong chính Chat #2 STEP_3 (không mở chat mới)
    res_ol_jp = eng_jp.run_single_idea_pipeline_sync("N_WEB_01", auto_produce_video=False, only_outline=True)
    assert res_ol_jp["has_outline"] is True
    assert (eng_jp.projects_dir / "N_WEB_01" / cc_jp.OUTLINE_FINGERPRINT_FILE).is_file()
    dy_steps = [e for e in jp_chat_log if e[0] == "PROMPT" and e[1].startswith("D1_D10_DY")]
    assert len(dy_steps) == 1 and dy_steps[0][2] == "STEP_3_ARCHITECTURE"

    kho_ol_jp = cc_jp.scan_kho_outlines(eng_jp.projects_dir)
    ol_item_jp = next(x for x in kho_ol_jp if x["ma_id"] == "N_WEB_01")
    assert ol_item_jp["has_fingerprint"] is True

    # Check Trùng Dàn Ý phải gọi 0 lần lên 9router
    monkeypatch.setattr(
        cs_jp.story_service,
        "_ask",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("Không được gọi 9router khi D1-D10 đã có sẵn từ Web!")),
    )
    fps_ol_jp = cs_jp._ensure_outline_and_ref_fingerprints([ol_item_jp], use_nine_router=True)
    assert fps_ol_jp["N_WEB_01"]["D1"].startswith("Cha già")

    # 2b) Chạy tiếp viết Kịch Bản hoàn chỉnh: rút luôn dau_van_tay_noi_dung.json
    res_sc_jp = eng_jp.run_single_idea_pipeline_sync("N_WEB_01", auto_produce_video=False, only_outline=False)
    assert res_sc_jp["success"] is True
    assert (eng_jp.projects_dir / "N_WEB_01" / sd_jp.FINGERPRINT_FILE).is_file()
    kho_sc_jp = cc_jp.scan_kho_scripts(eng_jp.projects_dir)
    sc_item_jp = next(x for x in kho_sc_jp if x["ma_id"] == "N_WEB_01")
    assert sc_item_jp["has_fingerprint"] is True
    fps_sc_jp = cs_jp._ensure_fingerprints([sc_item_jp], use_nine_router=True)
    assert fps_sc_jp["N_WEB_01"]["XƯƠNG_SỐNG"].startswith("Người cha già")

    # 2c) Nếu D1-D10 trên Web trả rác (non-blocking), pipeline viết Kịch Bản vẫn thành công 100%
    jp_fail_d10["script"] = True
    (eng_jp.projects_dir / "N_WEB_01" / sd_jp.FINGERPRINT_FILE).unlink()
    n2_dir = eng_jp.projects_dir / "N_WEB_02"
    n2_dir.mkdir(parents=True, exist_ok=True)
    n2_idea = {
        "ma_id": "N_WEB_02",
        "draft_title_ja": "七十五歳の母と古い工場の秘密",
        "locked_title": "七十五歳の母と古い工場の秘密",
        "title_engine_story_id": "TE-JP-WEB-02",
        "title_handoff_context": "LOCKED_TITLE: 七十五歳の母と古い工場の秘密",
    }
    (n2_dir / "idea_info.json").write_text(json.dumps(n2_idea, ensure_ascii=False), encoding="utf-8")
    (n2_dir / "title_handoff_22_fields.txt").write_text("LOCKED_TITLE: 七十五歳の母と古い工場の秘密\n", encoding="utf-8")
    eng_jp.save_ideas_list([n1_idea, n2_idea])
    res_nonblock = eng_jp.run_single_idea_pipeline_sync("N_WEB_02", auto_produce_video=False, only_outline=True)
    assert res_nonblock["has_outline"] is True
    jp_fail_d10["script"] = False

    # 3) Kênh Ông Già Mexico V5.2: Dàn Ý 7 Part + Kịch Bản 3 Stage A/B/C rút D1-D10 nối tiếp trong cùng chat
    eng_mx = app.state.contexts["padre_mx"]["adas_engine"]
    cs_mx = app.state.contexts["padre_mx"]["cluster_service"]
    mx1_dir = eng_mx.projects_dir / "MX_WEB_01"
    mx1_dir.mkdir(parents=True, exist_ok=True)
    mx1_idea = {
        "ma_id": "MX_WEB_01",
        "locked_title": "El reloj del carpintero que desenmascaró la estafa",
        "title_es": "El reloj del carpintero que desenmascaró la estafa",
        "approved_for_script": True,
    }
    (mx1_dir / "idea_info.json").write_text(json.dumps(mx1_idea, ensure_ascii=False), encoding="utf-8")
    eng_mx.save_ideas_list([mx1_idea])

    mx_chat_calls = []

    class _FakeWebSessionMX:
        def __init__(self, *a, **k):
            self.acc_id = "acc_1"
            self.chat_seq = 0

        def open_session_tab(self, *a, **k):
            return True

        def start_fresh_chat(self, label=""):
            self.chat_seq += 1
            mx_chat_calls.append(("NEW_CHAT", self.chat_seq))

        def close_session_tab(self, keep_open=False):
            return None

        def send_prompt_and_wait(self, prompt, **kwargs):
            lbl = kwargs.get("step_label", "")
            mx_chat_calls.append(("PROMPT", lbl, self.chat_seq))
            if lbl.startswith("OUTLINE_"):
                return "[PART 1] CANON_TABLE PAYOFF_LEDGER RETENTION_LEDGER\n" + ("Detalle de la historia del padre carpintero. " * 40)
            if lbl.startswith("D1_D10_"):
                return sample_d1_d10_json
            if lbl.startswith("STAGE_A_"):
                return "[PART 1]\n" + ("El padre trabajaba en silencio en su taller de madera. " * 220) + "\n[PART 2]\n" + ("Nadie sabia del documento escondido. " * 320)
            if lbl.startswith("STAGE_B_"):
                return "[PART 3]\n" + ("La nuera intento falsificar la firma ante el notario. " * 250) + "\n[PART 4]\n" + ("El nieto grabo la verdad. " * 250) + "\n[PART 5]\n" + ("El acta original salio a la luz. " * 250)
            if lbl.startswith("STAGE_C_"):
                return "[PART 6]\n" + ("Los culpables enfrentaron la ley en la audiencia publica. " * 250) + "\n[PART 7]\n" + ("El padre recupero su dignidad y su hogar. " * 280)
            if lbl.startswith("SEO_"):
                return "TITULO: El reloj del carpintero\nDESCRIPCION: " + ("Resumen emotivo en espanol mexicano. " * 15)
            return "OK"

    monkeypatch.setattr(eng_mx_mod.cgweb, "ChatGPTWebSession", _FakeWebSessionMX)
    monkeypatch.setattr(eng_mx.cg_project_manager, "ensure_slot_project_ready", lambda *a, **k: {})

    # 3a) Dàn ý Mexico: phải chạy follow-up ở cùng chat_seq với OUTLINE_MX_WEB_01
    res_ol_mx = eng_mx.run_single_project("MX_WEB_01", only_outline=True, generate_green_override=False)
    assert res_ol_mx["ok"] is True
    assert (eng_mx.projects_dir / "MX_WEB_01" / cc_mx.OUTLINE_FINGERPRINT_FILE).is_file()
    ol_mx_call = next(c for c in mx_chat_calls if c[0] == "PROMPT" and c[1].startswith("OUTLINE_"))
    dy_mx_call = next(c for c in mx_chat_calls if c[0] == "PROMPT" and c[1].startswith("D1_D10_DY"))
    assert ol_mx_call[2] == dy_mx_call[2]

    kho_ol_mx = cc_mx.scan_kho_outlines(eng_mx.projects_dir)
    ol_item_mx = next(x for x in kho_ol_mx if x["ma_id"] == "MX_WEB_01")
    assert ol_item_mx["has_fingerprint"] is True

    # 3b) Kịch bản Mexico: follow-up ở cùng chat với Stage A/B/C & khớp SHA256 -> scan_kho_scripts has_fingerprint=True
    res_sc_mx = eng_mx.run_single_project("MX_WEB_01", only_outline=False, run_qa_override=False, generate_green_override=False)
    assert res_sc_mx["ok"] is True
    assert (eng_mx.projects_dir / "MX_WEB_01" / "dau_van_tay_noi_dung.json").is_file()
    kho_sc_mx = cc_mx.scan_kho_scripts(eng_mx.projects_dir)
    sc_item_mx = next(x for x in kho_sc_mx if x["ma_id"] == "MX_WEB_01")
    assert sc_item_mx["has_fingerprint"] is True
    monkeypatch.setattr(
        cs_mx.story_service,
        "_ask",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("Không được gọi 9router bên MX khi D1-D10 đã có sẵn!")),
    )
    fps_sc_mx = cs_mx._ensure_fingerprints([sc_item_mx], use_nine_router=True)
    assert len(fps_sc_mx["MX_WEB_01"]) == len(sc_mx.CONTENT_DIMS) + 1

    # 4) Kiểm tra sync_fingerprint_sha256 giữ nguyên D1-D10 khi Gate lọc bỏ dòng metadata cuối file script_clean.txt
    sc_file_jp = eng_jp.projects_dir / "N_WEB_01" / "script_clean.txt"
    (eng_jp.projects_dir / "N_WEB_01" / sd_jp.FINGERPRINT_FILE).write_text(
        json.dumps({"sha256": "old_pre_gate_sha", "noi_dung": fps_sc_jp["N_WEB_01"]}, ensure_ascii=False),
        encoding="utf-8",
    )
    assert df.sync_fingerprint_sha256(eng_jp.projects_dir / "N_WEB_01", sd_jp.FINGERPRINT_FILE, sc_file_jp) is True
    assert next(x for x in cc_jp.scan_kho_scripts(eng_jp.projects_dir) if x["ma_id"] == "N_WEB_01")["has_fingerprint"] is True


def test_tight_clustering_separates_distinct_groups_and_exports_folders(isolated_writer_env):
    """Kiểm chứng gom cụm chặt tách riêng từng nhóm trùng (chống bắc cầu) & xuất cụm Kịch bản + Dàn ý cả 2 kênh."""
    import hashlib
    from pathlib import Path
    from shared import shared_dedup_funnel as df
    from shared.shared_license import generate_license_key, get_machine_hwids
    from channels.nhat_drama.backend import cluster_classifier as cc_jp
    from channels.padre_mx.backend import cluster_classifier as cc_mx

    # 1) Chống bắc cầu domino: Nhóm A (10 bài) + Nhóm B (10 bài) có cầu nối yếu A10<->B01=31%, nhưng A<->B khác = 5%
    g1 = [f"A{i:02d}" for i in range(1, 11)]
    g2 = [f"B{i:02d}" for i in range(1, 11)]
    pair_scores = {}
    for i, u in enumerate(g1):
        for v in g1[i + 1 :]:
            pair_scores[(u, v)] = 42.0
    for i, u in enumerate(g2):
        for v in g2[i + 1 :]:
            pair_scores[(u, v)] = 45.0
    for u in g1:
        for v in g2:
            pair_scores[(u, v)] = 31.0 if (u == "A10" and v == "B01") else 5.0

    clusters_meta, singles = df.cluster_tight_groups(
        g1 + g2,
        pair_scores,
        cluster_threshold=30.0,
        core_lock_pct=50.0,
    )
    assert singles == []
    assert len(clusters_meta) == 2, f"Phải tách đúng 2 cụm 10+10, thay vì dồn hết: {clusters_meta}"
    assert sorted(len(c["members"]) for c in clusters_meta) == [10, 10]

    # 2) Kiểm chứng Check Dàn Ý & Check Kho Kịch Bản tách cụm chuẩn + chứa trọn bộ bài trùng ở CẢ 2 kênh
    app, client, tmp_path = isolated_writer_env
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    for ch_key, cc_mod, body_sample in (
        ("nhat_drama", cc_jp, "七十二歳の父は古い工場で毎日真面目に働き続けていた。" * 60),
        ("padre_mx", cc_mx, "El anciano padre guardaba el documento original debajo de la mesa del taller. " * 60),
    ):
        ctx = app.state.contexts[ch_key]
        eng = ctx["adas_engine"]
        cs = ctx["cluster_service"]
        pdir = eng.projects_dir
        out_cls = cs.get_classify_output_dir()

        def _mk_outline(mid: str, title: str):
            d = pdir / mid
            d.mkdir(parents=True, exist_ok=True)
            ol_txt = f"STORY BIBLE CANON_TABLE {mid}\n" + ("Chi tiet dan y " * 60)
            (d / "step3_architecture.txt").write_text(ol_txt, encoding="utf-8")
            (d / "idea_info.json").write_text(
                json.dumps({"ma_id": mid, "locked_title": title, "has_outline": True}, ensure_ascii=False),
                encoding="utf-8",
            )
            return hashlib.sha256(ol_txt.encode("utf-8")).hexdigest()

        def _mk_script(mid: str, title: str):
            d = pdir / mid
            d.mkdir(parents=True, exist_ok=True)
            (d / "script_clean.txt").write_text(body_sample + f"\n{mid}", encoding="utf-8")
            (d / "idea_info.json").write_text(
                json.dumps({"ma_id": mid, "locked_title": title, "has_script": True}, ensure_ascii=False),
                encoding="utf-8",
            )
            return hashlib.sha256((body_sample + f"\n{mid}").encode("utf-8")).hexdigest()

        sha_k1 = _mk_script("K_REF_01", "Script K_REF_01")
        sha_o1 = _mk_outline("OL_01", "Outline 1")
        sha_o2 = _mk_outline("OL_02", "Outline 2")
        sha_o3 = _mk_outline("OL_03", "Outline 3")
        sha_o4 = _mk_outline("OL_04", "Outline 4")
        sha_o5 = _mk_outline("OL_05", "Outline 5")
        sha_clean = _mk_outline("OL_CLEAN", "Outline Clean")

        def _pk(a, b):
            sa, sb = sorted((a, b))
            return f"{sa}|{sb}"

        # Cụm 1: K_REF_01 trùng 44% với OL_01 & OL_02 -> cả 3 bài phải chung 1 folder CUM_
        # Cụm 2: OL_03, OL_04, OL_05 trùng 48% với nhau (nhóm khác) -> chung 1 folder CUM_ khác + 1 đại diện sang 01_DAT
        # OL_CLEAN: <= 15% -> vào riêng 01_DAN_Y_DAT
        ol_cache = {}
        for o_sha in (sha_o1, sha_o2):
            ol_cache[_pk(sha_k1, o_sha)] = {"pct": 44.0, "core_pct": 60.0}
        ol_cache[_pk(sha_o1, sha_o2)] = {"pct": 41.0, "core_pct": 55.0}

        c2_shas = [sha_o3, sha_o4, sha_o5]
        for i in range(len(c2_shas)):
            for j in range(i + 1, len(c2_shas)):
                ol_cache[_pk(c2_shas[i], c2_shas[j])] = {"pct": 48.0, "core_pct": 62.0}
        # Cầu nối yếu 31% từ OL_02 sang OL_03 nhưng các cặp khác chỉ 6% -> không được dồn thành 1 cụm
        ol_cache[_pk(sha_o2, sha_o3)] = {"pct": 31.0, "core_pct": 25.0}
        for s_a in (sha_k1, sha_o1, sha_o2):
            for s_b in (sha_o4, sha_o5):
                ol_cache[_pk(s_a, s_b)] = {"pct": 6.0, "core_pct": 10.0}
        for s_any in (sha_k1, sha_o1, sha_o2, sha_o3, sha_o4, sha_o5):
            ol_cache[_pk(sha_clean, s_any)] = {"pct": 12.0, "core_pct": 15.0}

        items_ol = cc_mod.scan_kho_outlines(pdir)
        cs.save_outline_cache(ol_cache)
        rep = cs.evaluate_outlines_from_cache(items_ol, ol_cache, cluster_threshold=30.0, core_lock_pct=50.0)
        assert rep["so_cum_trung"] == 2, f"{ch_key} phải tách đúng 2 cụm trùng: {rep['clusters_summary']}"
        assert rep["outline_split_dir"]

        dup_dir = Path(rep["outline_split_dir"]) / "02_DAN_Y_TRUNG_TREN_30"
        cum_dirs = sorted(d for d in dup_dir.iterdir() if d.is_dir() and d.name.startswith("CUM_"))
        assert len(cum_dirs) == 2
        # Cụm chứa K_REF_01 phải có trọn bộ K_REF_01 + OL_01 + OL_02 trong cùng 1 folder CUM_
        c_k1 = next(d for d in cum_dirs if (d / "K_REF_01").is_dir())
        assert sorted(p.name for p in c_k1.iterdir() if p.is_dir()) == ["K_REF_01", "OL_01", "OL_02"]
        assert (c_k1 / "_TOM_TAT_CUM.txt").is_file()
        # Cụm kia chứa đủ cả 3 dàn ý trùng OL_03, OL_04, OL_05
        c_o3 = next(d for d in cum_dirs if d != c_k1)
        assert sorted(p.name for p in c_o3.iterdir() if p.is_dir()) == ["OL_03", "OL_04", "OL_05"]

        # 01_DAN_Y_DAT_DUOI_30 phải có OL_CLEAN + đúng 1 đại diện từ cụm 2
        dat_dir = Path(rep["outline_split_dir"]) / "01_DAN_Y_DAT_DUOI_30"
        dat_names = sorted(p.name for p in dat_dir.iterdir() if p.is_dir())
        assert "OL_CLEAN" in dat_names
        assert len(dat_names) == 2

        # 3) Test API chia lại không tốn AI (/api/cluster/check-outlines với reclassify_only=True)
        r_re = client.post(
            "/api/cluster/check-outlines",
            headers={"X-Studio-Channel": ch_key},
            json={"cluster_threshold": 30, "reclassify_only": True, "core_lock_pct": 50},
        )
        assert r_re.status_code == 200, r_re.text

        # 4) Check Kho Kịch Bản cũng chia 2 cụm riêng biệt không bắc cầu
        sk_shas = {mid: _mk_script(mid, f"Title {mid}") for mid in ("S1", "S2", "S3", "S4", "S5", "S6")}
        sc_cache = {
            _pk(sk_shas["S1"], sk_shas["S2"]): {"pct": 50.0, "core_pct": 65.0},
            _pk(sk_shas["S1"], sk_shas["S3"]): {"pct": 48.0, "core_pct": 60.0},
            _pk(sk_shas["S2"], sk_shas["S3"]): {"pct": 46.0, "core_pct": 58.0},
            _pk(sk_shas["S4"], sk_shas["S5"]): {"pct": 52.0, "core_pct": 70.0},
            _pk(sk_shas["S4"], sk_shas["S6"]): {"pct": 49.0, "core_pct": 65.0},
            _pk(sk_shas["S5"], sk_shas["S6"]): {"pct": 51.0, "core_pct": 68.0},
            _pk(sk_shas["S3"], sk_shas["S4"]): {"pct": 36.0, "core_pct": 25.0},  # cầu nối yếu
        }
        for sa in ("S1", "S2"):
            for sb in ("S4", "S5", "S6"):
                sc_cache[_pk(sk_shas[sa], sk_shas[sb])] = {"pct": 6.0, "core_pct": 10.0}
        items_sc = cc_mod.scan_kho_scripts(pdir)
        sc_items_only = [it for it in items_sc if it["ma_id"].startswith("S")]
        rep_sc = cs.classify_and_export_from_cache(
            sc_items_only, sc_cache, low_threshold=20.0, cluster_threshold=35.0, core_lock_pct=50.0
        )
        assert rep_sc["so_cum_trung"] == 2
        sc_cluster_dirs = [d for d in (out_cls / "03_CUM_TRUNG_TREN_35").iterdir() if d.is_dir()]
        assert len(sc_cluster_dirs) == 2


def test_cluster_max_50_cap_and_auto_delete_overflow_outlines(isolated_writer_env):
    """Kiểm chứng giới hạn tối đa 50 bài/folder cụm trùng + tự động xóa dàn ý trùng nặng dư (>50) ở cả 2 kênh."""
    import hashlib
    from pathlib import Path
    from shared import shared_dedup_funnel as df
    from shared.shared_license import generate_license_key, get_machine_hwids
    from channels.nhat_drama.backend import cluster_classifier as cc_jp
    from channels.padre_mx.backend import cluster_classifier as cc_mx

    app, client, tmp_path = isolated_writer_env
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    # 1) Chốt bảo vệ safe_purge_outline_project_dir: tuyệt đối không xóa KB viết xong / .mp4 / ngoài kho
    guard_root = tmp_path / "guard_kho"
    guard_root.mkdir(parents=True, exist_ok=True)
    p_kb = guard_root / "KB_SAFE"
    p_kb.mkdir()
    (p_kb / "script_clean.txt").write_text("noi dung kich ban dai " * 20, encoding="utf-8")
    assert df.safe_purge_outline_project_dir(p_kb, projects_dir=guard_root) is False
    assert p_kb.exists()

    p_mp4 = guard_root / "MP4_SAFE"
    (p_mp4 / "renders").mkdir(parents=True)
    (p_mp4 / "renders" / "video.mp4").write_bytes(b"\x00" * 60_000)
    assert df.safe_purge_outline_project_dir(p_mp4, projects_dir=guard_root) is False
    assert p_mp4.exists()

    outside = tmp_path / "outside_dir"
    outside.mkdir()
    assert df.safe_purge_outline_project_dir(outside, projects_dir=guard_root) is False
    assert outside.exists()

    for ch_key, cc_mod, body_sample in (
        ("nhat_drama", cc_jp, "七十二歳の父は古い工場で毎日真面目に働き続けていた。" * 60),
        ("padre_mx", cc_mx, "El anciano padre guardaba el documento original debajo de la mesa del taller. " * 60),
    ):
        ctx = app.state.contexts[ch_key]
        eng = ctx["adas_engine"]
        cs = ctx["cluster_service"]
        pdir = eng.projects_dir

        # Test lưu max_cluster_size=0 giữ đúng 0 (không biến thành 50) rồi đặt lại 50
        r_cfg0 = client.post("/api/nine-router/config", headers={"X-Studio-Channel": ch_key}, json={"max_cluster_size": 0})
        assert r_cfg0.status_code == 200, r_cfg0.text
        r_get0 = client.get("/api/nine-router/config", headers={"X-Studio-Channel": ch_key}).json()
        cfg0 = r_get0.get("config") if "config" in r_get0 else r_get0
        assert cfg0["max_cluster_size"] == 0
        r_cfg50 = client.post("/api/nine-router/config", headers={"X-Studio-Channel": ch_key}, json={"max_cluster_size": 50})
        assert r_cfg50.status_code == 200

        def _pk(a: str, b: str) -> str:
            sa, sb = sorted((a, b))
            return f"{sa}|{sb}"

        def _mk_sc(mid: str) -> str:
            d = pdir / mid
            d.mkdir(parents=True, exist_ok=True)
            txt = body_sample + f"\n{mid}"
            (d / "script_clean.txt").write_text(txt, encoding="utf-8")
            (d / "idea_info.json").write_text(
                json.dumps({"ma_id": mid, "locked_title": f"Title {mid}", "has_script": True}, ensure_ascii=False),
                encoding="utf-8",
            )
            return hashlib.sha256(txt.encode("utf-8")).hexdigest()

        def _mk_ol(mid: str, approved: bool = False) -> str:
            d = pdir / mid
            d.mkdir(parents=True, exist_ok=True)
            txt = f"STORY BIBLE {mid}\n" + ("Dan y drama gia dinh " * 60)
            (d / "step3_architecture.txt").write_text(txt, encoding="utf-8")
            (d / "idea_info.json").write_text(
                json.dumps(
                    {"ma_id": mid, "locked_title": f"Outline {mid}", "has_outline": True, "approved_for_script": approved},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            return hashlib.sha256(txt.encode("utf-8")).hexdigest()

        # 2) Cụm A (đụng 1 KB cũ K_OLD + 1 bài đã duyệt OL_APPR + 55 dàn ý trùng -> tổng 57 bài, vượt 7 bài):
        #    - OL_A001..OL_A048 có mức trùng 36% (giữ đủ 50 chỗ)
        #    - OL_A049..OL_A055 có mức trùng 78% (7 bài trùng nặng dư thứ 51+ -> phải bị xóa khỏi CUM_ và projects_kho)
        sha_kold = _mk_sc("K_OLD")
        sha_appr = _mk_ol("OL_APPR", approved=True)
        a_shas = {}
        for idx in range(1, 56):
            mid = f"OL_A{idx:03d}"
            a_shas[mid] = _mk_ol(mid, approved=False)

        # 3) Cụm B (chỉ toàn dàn ý mới không đụng KB cũ: 53 dàn ý trùng nhau -> giữ keep_id ở 01_DAT + max 50 trong CUM_, xóa 3 bài nặng)
        b_shas = {}
        for idx in range(1, 54):
            mid = f"OL_B{idx:03d}"
            b_shas[mid] = _mk_ol(mid, approved=False)

        # Lưu thêm vào saved_ideas.json để kiểm chứng dọn sạch saved_ideas khi tự xóa
        eng.save_ideas_list(
            [{"ma_id": mid, "locked_title": f"Title {mid}"} for mid in ["K_OLD", "OL_APPR", *a_shas.keys(), *b_shas.keys()]]
        )

        ol_cache = {}
        # Ma trận Cụm A: tất cả đều nối trực tiếp với K_OLD (Tâm) > 30%
        ol_cache[_pk(sha_kold, sha_appr)] = {"pct": 42.0, "core_pct": 55.0}
        a_list = list(a_shas.items())
        for idx, (mid, sha_m) in enumerate(a_list, 1):
            pct_val = 78.0 if idx >= 49 else 36.0
            ol_cache[_pk(sha_kold, sha_m)] = {"pct": pct_val, "core_pct": 52.0}
            ol_cache[_pk(sha_appr, sha_m)] = {"pct": 38.0, "core_pct": 52.0}
        for i in range(len(a_list)):
            for j in range(i + 1, len(a_list)):
                ol_cache[_pk(a_list[i][1], a_list[j][1])] = {"pct": 40.0, "core_pct": 52.0}

        # Ma trận Cụm B: OL_B001..OL_B050 trùng 42%, OL_B051..OL_B053 trùng 82% (bị xóa nặng)
        b_list = list(b_shas.items())
        for i, (m1, s1) in enumerate(b_list):
            for j in range(i + 1, len(b_list)):
                m2, s2 = b_list[j]
                is_heavy = int(m1[-3:]) >= 51 or int(m2[-3:]) >= 51
                ol_cache[_pk(s1, s2)] = {"pct": 82.0 if is_heavy else 42.0, "core_pct": 60.0}

        # Giữa Cụm A và Cụm B hoàn toàn khác nhau (4%)
        for sa in [sha_kold, sha_appr, *a_shas.values()]:
            for sb in b_shas.values():
                ol_cache[_pk(sa, sb)] = {"pct": 4.0, "core_pct": 5.0}

        items_ol = cc_mod.scan_kho_outlines(pdir)
        cs.save_outline_cache(ol_cache)
        rep = cs.evaluate_outlines_from_cache(items_ol, ol_cache, cluster_threshold=30.0, core_lock_pct=50.0)

        assert rep["max_cluster_size"] == 50
        assert rep["so_cum_trung"] == 2
        # Tổng cộng 7 bài dư ở Cụm A (OL_A049..055) + 3 bài dư ở Cụm B (OL_B051..053) = 10 bài bị tự xóa
        deleted_ids = set(rep.get("deleted_overflow_ids") or [])
        assert rep["so_dan_y_tu_dong_xoa"] == 10, f"{ch_key} deleted={deleted_ids}"
        assert {f"OL_A{i:03d}" for i in range(49, 56)}.issubset(deleted_ids)
        assert {f"OL_B{i:03d}" for i in range(51, 54)}.issubset(deleted_ids)

        # Thư mục gốc trong projects_kho của 10 bài dư PHẢI biến mất, nhưng K_OLD, OL_APPR, OL_A001..048, OL_B001..050 vẫn CÒN
        assert (pdir / "K_OLD" / "script_clean.txt").exists()
        assert (pdir / "OL_APPR" / "step3_architecture.txt").exists()
        for did in deleted_ids:
            assert not (pdir / did).exists(), f"{ch_key}: thư mục gốc {did} phải được tự động xóa"
        assert (pdir / "OL_A048" / "step3_architecture.txt").exists()
        assert (pdir / "OL_B001" / "step3_architecture.txt").exists()
        assert (pdir / "OL_B050" / "step3_architecture.txt").exists()

        # saved_ideas.json cũng phải gỡ sạch 10 bài đã tự xóa
        saved_after = {x["ma_id"] for x in eng.load_saved_ideas()}
        assert saved_after.isdisjoint(deleted_ids)
        assert "K_OLD" in saved_after and "OL_APPR" in saved_after

        # Mỗi folder CUM_ trong 02_DAN_Y_TRUNG_TREN_30 chỉ có ĐÚNG tối đa 50 folder con + có file _TOM_TAT_CUM.txt
        dup_dir = Path(rep["outline_split_dir"]) / "02_DAN_Y_TRUNG_TREN_30"
        cum_dirs = sorted(d for d in dup_dir.iterdir() if d.is_dir() and d.name.startswith("CUM_"))
        assert len(cum_dirs) == 2
        for cd in cum_dirs:
            sub_items = [p.name for p in cd.iterdir() if p.is_dir()]
            assert len(sub_items) <= 50, f"{ch_key} {cd.name} vượt 50 bài: {len(sub_items)}"
            assert len(sub_items) == 50
            assert (cd / "_TOM_TAT_CUM.txt").is_file()

        # 4) Kiểm chứng Check Kho Kịch Bản với 55 kịch bản hoàn chỉnh chung 1 cụm:
        #    Folder CUM_ chỉ copy tối đa 50 bản, KHÔNG XÓA bất kỳ KB gốc nào trong projects_kho
        sc_shas = {f"SC{idx:03d}": _mk_sc(f"SC{idx:03d}") for idx in range(1, 56)}
        sc_cache = {}
        sc_list = list(sc_shas.items())
        for i in range(len(sc_list)):
            for j in range(i + 1, len(sc_list)):
                m1, s1 = sc_list[i]
                m2, s2 = sc_list[j]
                is_heavy = int(m1[-3:]) >= 51 or int(m2[-3:]) >= 51
                sc_cache[_pk(s1, s2)] = {"pct": 85.0 if is_heavy else 45.0, "core_pct": 65.0}

        sc_items = [it for it in cc_mod.scan_kho_scripts(pdir) if it["ma_id"].startswith("SC")]
        assert len(sc_items) == 55
        rep_sc = cs.classify_and_export_from_cache(
            sc_items, sc_cache, low_threshold=20.0, cluster_threshold=35.0, core_lock_pct=50.0, max_cluster_size=50
        )
        assert rep_sc["max_cluster_size"] == 50
        assert rep_sc["so_cum_trung"] == 1
        assert rep_sc["so_bai_bo_copy_vuot_gioi_han"] == 5
        sc_cum_dirs = [d for d in (cs.get_classify_output_dir() / "03_CUM_TRUNG_TREN_35").iterdir() if d.is_dir()]
        assert len(sc_cum_dirs) == 1
        assert len([p for p in sc_cum_dirs[0].iterdir() if p.is_dir()]) == 50
        # Mọi kịch bản gốc đã viết vẫn an toàn 100% trong projects_kho
        for sid in sc_shas:
            assert (pdir / sid / "script_clean.txt").exists()


def test_batch_approve_and_unapprove_outlines_syncs_report_and_disk(isolated_writer_env):
    """Kiểm chứng duyệt/hoàn duyệt hàng loạt nhiều mã ID đồng bộ saved_ideas, idea_info, DAN_Y_CHIA_FOLDER & outline_report.json."""
    from shared.shared_license import generate_license_key, get_machine_hwids

    app, client, _ = isolated_writer_env
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    for ch_key in ("nhat_drama", "padre_mx"):
        ctx = app.state.contexts[ch_key]
        eng = ctx["adas_engine"]
        cs = ctx["cluster_service"]
        pdir = eng.projects_dir

        mids = ["BATCH_A1", "BATCH_A2", "BATCH_A3"]
        for mid in mids:
            d = pdir / mid
            d.mkdir(parents=True, exist_ok=True)
            (d / "step3_architecture.txt").write_text(f"OUTLINE {mid}\n" + ("Noi dung dan y " * 45), encoding="utf-8")
            (d / "idea_info.json").write_text(
                json.dumps({"ma_id": mid, "locked_title": f"Tieu de {mid}", "has_outline": True, "approved_for_script": False}),
                encoding="utf-8",
            )
        # Đặt intentionally thiếu BATCH_A3 trong saved_ideas để test hydrate từ đĩa + báo cáo Tab 2
        eng.save_ideas_list([{"ma_id": "BATCH_A1", "locked_title": "Tieu de BATCH_A1", "has_outline": True}])
        cs.outline_report_path.parent.mkdir(parents=True, exist_ok=True)
        cs.outline_report_path.write_text(
            json.dumps({
                "chi_tiet_bai": [{"ma_id": m, "approved_for_script": False, "outline_pass": True} for m in mids],
                "items": [{"ma_id": m, "approved_for_script": False, "outline_pass": True} for m in mids],
            }),
            encoding="utf-8",
        )

        # Duyệt hàng loạt 3 mã
        r_app = client.post(
            "/api/adas/approve-outline",
            headers={"X-Studio-Channel": ch_key},
            json={"ma_ids": mids, "approved": True},
        )
        assert r_app.status_code == 200, r_app.text
        assert r_app.json()["updated_count"] == 3

        rep_after = json.loads(cs.outline_report_path.read_text(encoding="utf-8"))
        assert all(x["approved_for_script"] is True for x in rep_after["chi_tiet_bai"])
        ideas_after = {x["ma_id"]: x for x in eng.load_saved_ideas()}
        for m in mids:
            assert ideas_after[m]["approved_for_script"] is True
            info_disk = json.loads((pdir / m / "idea_info.json").read_text(encoding="utf-8-sig"))
            assert info_disk["approved_for_script"] is True

        # Hoàn duyệt hàng loạt 2 mã đầu
        r_un = client.post(
            "/api/adas/approve-outline",
            headers={"X-Studio-Channel": ch_key},
            json={"ma_ids": ["BATCH_A1", "BATCH_A2"], "approved": False},
        )
        assert r_un.status_code == 200
        rep_un = json.loads(cs.outline_report_path.read_text(encoding="utf-8"))
        by_m = {x["ma_id"]: x["approved_for_script"] for x in rep_un["chi_tiet_bai"]}
        assert by_m == {"BATCH_A1": False, "BATCH_A2": False, "BATCH_A3": True}











def test_title_project_per_account_isolation_and_archive_upload_both_channels(isolated_writer_env, monkeypatch):
    """
    Kiểm chứng cả nhat_drama & padre_mx:
    - Sửa lỗi gọi sai create_project_only_on_chatgpt ở padre_mx.
    - Đổi tài khoản (acc_1 -> acc_2) KHÔNG dùng nhầm Project URL của tài khoản cũ.
    - Mỗi Project mới tạo chỉ tự động xuất & nạp BANG_TIEU_DE_DA_LUU.txt đúng 1 lần (Tier 1 project_files & Tier 2 seed_chat_attachment fallback).
    - Nút đồng bộ thủ công POST /api/title-engine/sync-project-archive hoạt động trên cả 2 kênh.
    """
    from pathlib import Path
    from shared.shared_license import generate_license_key, get_machine_hwids

    app, client, _ = isolated_writer_env
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    for ch_key in ("nhat_drama", "padre_mx"):
        ctx = app.state.contexts[ch_key]
        te = ctx["title_engine"]
        tre_mod = __import__(f"channels.{ch_key}.backend.title_research_engine", fromlist=["cgweb"])

        # Nạp sẵn 3 tiêu đề đã lưu vào archive trên máy
        t_field = "title_ja" if ch_key == "nhat_drama" else "title_es"
        with te._lock:
            te._archive["items"] = {
                f"{ch_key.upper()}_001": {
                    "story_id": f"{ch_key.upper()}_001",
                    t_field: f"[{ch_key}] Tiêu đề cũ số 1 trong kho",
                    "title_vi": "Ban dich tieng Viet 1",
                    "pillar": "sacrificio_oculto",
                    "score_total": 94,
                    "status": "ACCEPTED",
                    "created_at": "2026-12-01 10:00:00",
                },
                f"{ch_key.upper()}_002": {
                    "story_id": f"{ch_key.upper()}_002",
                    t_field: f"[{ch_key}] Tiêu đề cũ số 2 trong kho",
                    "title_vi": "Ban dich tieng Viet 2",
                    "pillar": "ingratitud_filial",
                    "score_total": 92,
                    "status": "LOCKED",
                    "created_at": "2026-12-02 10:00:00",
                },
                f"{ch_key.upper()}_003": {
                    "story_id": f"{ch_key.upper()}_003",
                    t_field: f"[{ch_key}] Tiêu đề cũ số 3 trong kho",
                    "title_vi": "Ban dich tieng Viet 3",
                    "pillar": "herencia_trampa",
                    "score_total": 91,
                    "status": "PROVISIONAL",
                    "created_at": "2026-12-03 10:00:00",
                },
            }
            te._save_archive()

        tracker = {"created": [], "tier1_uploads": [], "tier2_attachments": [], "tier2_files": []}

        class _FakeCGWeb:
            ACCOUNTS_CONFIG = {
                "acc_1": {"label": "Acc #1", "port": 9222},
                "acc_2": {"label": "Acc #2", "port": 9223},
                "acc_3": {"label": "Acc #3", "port": 9224},
            }

            class AccountRateLimitError(RuntimeError):
                def __init__(self, acc_id, message="", real_limit=True):
                    super().__init__(message)
                    self.acc_id = acc_id
                    self.real_limit = real_limit

            @staticmethod
            def ensure_chrome_debug_browser_open(**kwargs):
                return True

            @staticmethod
            def check_all_web_accounts_status(force_refresh=False):
                return {
                    "accounts": {
                        "acc_1": {"acc_id": "acc_1", "label": "Acc #1", "browser_open": True, "logged_in": True},
                        "acc_2": {"acc_id": "acc_2", "label": "Acc #2", "browser_open": True, "logged_in": True},
                        "acc_3": {"acc_id": "acc_3", "label": "Acc #3", "browser_open": True, "logged_in": False},
                    }
                }

            @staticmethod
            def is_account_in_cooldown(acc_id):
                return (False, 0, "")

            @staticmethod
            def mark_account_rate_limited(acc_id, reason="", cooldown_sec=1800):
                return 0.0

            class ChatGPTWebSession:
                def __init__(self, project_id="TITLE_RESEARCH", acc_id="acc_1", exclude_accs=None, cg_project_url=None):
                    self.project_id = project_id
                    self.acc_id = acc_id
                    self.excluded_accs = set(exclude_accs or set())
                    self.cfg = _FakeCGWeb.ACCOUNTS_CONFIG[acc_id]
                    self.port = self.cfg["port"]
                    self.cg_project_url = cg_project_url
                    self.tab_id = f"tab_{acc_id}"
                    self.ws_url = f"ws://127.0.0.1:{self.port}/devtools/page/1"

                def set_project_url(self, u):
                    self.cg_project_url = u

                def open_session_tab(self, **kwargs):
                    self.tab_id = f"tab_{self.acc_id}"
                    self.ws_url = f"ws://127.0.0.1:{self.port}/devtools/page/1"
                    return True

                def close_session_tab(self, keep_open=False):
                    return True

                def check_project_url_accessible(self, project_url=None, navigate_first=True):
                    return {"accessible": True, "auth_expired": False, "not_found": False, "reason": "OK"}

                def create_project_only_on_chatgpt(self, project_name, should_stop_cb=None):
                    pid = f"g-p-{ch_key}-{self.acc_id}-{len(tracker['created']) + 1}"
                    url = f"https://chatgpt.com/g/{pid}/project"
                    tracker["created"].append((self.acc_id, url))
                    self.cg_project_url = url
                    return {"cg_project_id": pid, "project_url": url, "name": project_name, "memory_mode": "project-only"}

                def attach_file_to_project_sources(self, file_path, project_url=None, should_stop_cb=None):
                    # nhat_drama: thành công ở Tầng 1 Project Files; padre_mx: thử nghiệm rớt sang Tầng 2 Seed Chat!
                    if ch_key == "nhat_drama":
                        tracker["tier1_uploads"].append((self.acc_id, project_url, Path(file_path).read_text(encoding="utf-8")))
                        return {"ok": True, "method": "project_files", "file_name": Path(file_path).name}
                    return {"ok": False, "method": "project_files_unavailable", "error": "UI fallback test"}

                def start_fresh_chat(self, step_name="", lock_thinking_medium=True):
                    return True

                def send_prompt_and_wait(self, prompt_text, **kwargs):
                    att = kwargs.get("attachment_path")
                    if att:
                        tracker["tier2_attachments"].append((self.acc_id, self.cg_project_url, att))
                        tracker["tier2_files"].append(Path(att).read_text(encoding="utf-8"))
                        return "DA_TIEP_NHAN_BANG_TIEU_DE"
                    return "OK"

        monkeypatch.setattr(tre_mod, "cgweb", _FakeCGWeb)

        # 1. Tạo Project cho acc_1 -> tự động tạo + tải 3 tiêu đề lên Project
        r1 = client.post(
            "/api/title-engine/ensure-project",
            headers={"X-Studio-Channel": ch_key},
            json={"acc_id": "acc_1", "project_name": "PROJ_TEST", "force_new": True},
        )
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["ok"] is True
        assert d1["created"] is True
        assert d1["acc_id"] == "acc_1"
        assert d1["synced"] is True
        assert d1["synced_count"] == 3
        url_acc1 = d1["project_url"]
        assert f"{ch_key}-acc_1" in url_acc1

        # Kiểm tra đúng phương thức 2 tầng
        if ch_key == "nhat_drama":
            assert d1["sync_method"] == "project_files"
            assert len(tracker["tier1_uploads"]) == 1
            assert "Tiêu đề cũ số 1 trong kho" in tracker["tier1_uploads"][0][2]
        else:
            assert d1["sync_method"] == "seed_chat_attachment"
            assert len(tracker["tier2_attachments"]) == 1
            assert "Tiêu đề cũ số 2 trong kho" in tracker["tier2_files"][0]

        # 2. Gọi ensure-project lần nữa trên acc_1 (không force_new) -> KHÔNG tạo mới, KHÔNG nạp trùng
        r1_again = client.post(
            "/api/title-engine/ensure-project",
            headers={"X-Studio-Channel": ch_key},
            json={"acc_id": "acc_1", "project_name": "PROJ_TEST", "force_new": False},
        )
        assert r1_again.status_code == 200
        assert r1_again.json()["created"] is False
        assert r1_again.json()["project_url"] == url_acc1
        assert len(tracker["created"]) == 1

        # 3. Đổi từ acc_1 -> acc_2 (mô phỏng UI gửi kèm URL cũ của acc_1) -> không được giữ URL của acc_1!
        r_cfg = client.post(
            "/api/title-engine/config",
            headers={"X-Studio-Channel": ch_key},
            json={"chatgpt_acc_id": "acc_2", "title_project_url": url_acc1},
        )
        assert r_cfg.status_code == 200
        cfg_after_switch = r_cfg.json()["config"]
        assert cfg_after_switch["chatgpt_acc_id"] == "acc_2"
        assert cfg_after_switch["title_project_url"] == ""
        assert cfg_after_switch["title_projects_by_acc"]["acc_1"] == url_acc1

        # 4. Ensure project cho acc_2 -> tự tạo Project riêng cho acc_2 + tự nạp bảng tiêu đề đã lưu ở máy!
        r2 = client.post(
            "/api/title-engine/ensure-project",
            headers={"X-Studio-Channel": ch_key},
            json={"acc_id": "acc_2", "project_name": "PROJ_TEST", "force_new": False},
        )
        assert r2.status_code == 200, r2.text
        d2 = r2.json()
        assert d2["created"] is True
        assert d2["acc_id"] == "acc_2"
        assert d2["project_url"] != url_acc1
        assert f"{ch_key}-acc_2" in d2["project_url"]
        assert d2["synced"] is True
        assert d2["synced_count"] == 3

        # 5. Bấm nút đồng bộ thủ công lại -> chạy thành công và cập nhật số lượng upload
        prev_up_cnt = len(tracker["tier1_uploads"]) + len(tracker["tier2_attachments"])
        r_sync = client.post(
            "/api/title-engine/sync-project-archive",
            headers={"X-Studio-Channel": ch_key},
            json={"acc_id": "acc_2", "force_new": False},
        )
        assert r_sync.status_code == 200, r_sync.text
        assert r_sync.json()["synced"] is True
        assert (len(tracker["tier1_uploads"]) + len(tracker["tier2_attachments"])) == prev_up_cnt + 1


def test_title_ai_auto_rotates_on_account_expiry_and_uploads_saved_titles(isolated_writer_env, monkeypatch):
    """
    Kiểm chứng tự động xoay tài khoản khi tài khoản cũ hết hạn / bị đăng xuất / Rate Limit giữa chừng:
    1) acc_1 đăng xuất ngay đầu phiên -> tự xoay sang acc_2, tạo Project mới + tải BANG_TIEU_DE_DA_LUU.txt lên Project acc_2.
    2) acc_1 gặp lỗi hết hạn giữa lúc gọi _ask_title_ai -> tự xoay sang acc_2, tạo Project acc_2, nạp bảng tiêu đề đã lưu, và hoàn tất prompt.
    """
    from pathlib import Path
    from shared.shared_license import generate_license_key, get_machine_hwids

    app, client, _ = isolated_writer_env
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert client.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    for ch_key in ("nhat_drama", "padre_mx"):
        ctx = app.state.contexts[ch_key]
        te = ctx["title_engine"]
        tre_mod = __import__(f"channels.{ch_key}.backend.title_research_engine", fromlist=["cgweb"])

        t_field = "title_ja" if ch_key == "nhat_drama" else "title_es"
        with te._lock:
            te._archive["items"] = {
                f"OLD_{i}": {
                    "story_id": f"OLD_{i}",
                    t_field: f"[{ch_key}] Tieu de da luu #{i}",
                    "title_vi": f"Nghia tieng Viet #{i}",
                    "score_total": 90 + i,
                    "status": "ACCEPTED",
                }
                for i in range(1, 6)
            }
            te._save_archive()

        events = []
        cooldowns = set()
        acc1_logged_in = {"val": False}

        class _FakeCGWebRotate:
            ACCOUNTS_CONFIG = {
                "acc_1": {"label": "Acc #1", "port": 9222},
                "acc_2": {"label": "Acc #2", "port": 9223},
            }

            class AccountRateLimitError(RuntimeError):
                def __init__(self, acc_id, message="", real_limit=True):
                    super().__init__(message)
                    self.acc_id = acc_id
                    self.real_limit = real_limit

            @staticmethod
            def ensure_chrome_debug_browser_open(**kwargs):
                return True

            @staticmethod
            def check_all_web_accounts_status(force_refresh=False):
                return {
                    "accounts": {
                        "acc_1": {"acc_id": "acc_1", "label": "Acc #1", "browser_open": True, "logged_in": acc1_logged_in["val"]},
                        "acc_2": {"acc_id": "acc_2", "label": "Acc #2", "browser_open": True, "logged_in": True},
                    }
                }

            @staticmethod
            def is_account_in_cooldown(acc_id):
                return (acc_id in cooldowns, 1800 if acc_id in cooldowns else 0, "expired" if acc_id in cooldowns else "")

            @staticmethod
            def mark_account_rate_limited(acc_id, reason="", cooldown_sec=1800):
                cooldowns.add(acc_id)
                events.append(("cooldown", acc_id, reason))
                return 9999999999.0

            class ChatGPTWebSession:
                def __init__(self, project_id="TITLE_RESEARCH", acc_id="acc_1", exclude_accs=None, cg_project_url=None):
                    self.project_id = project_id
                    self.acc_id = acc_id
                    self.excluded_accs = set(exclude_accs or set())
                    self.cfg = _FakeCGWebRotate.ACCOUNTS_CONFIG[acc_id]
                    self.port = self.cfg["port"]
                    self.cg_project_url = cg_project_url
                    self.tab_id = f"tab_{acc_id}"
                    self.ws_url = f"ws://127.0.0.1:{self.port}/devtools/page/1"

                def set_project_url(self, u):
                    self.cg_project_url = u

                def open_session_tab(self, **kwargs):
                    self.tab_id = f"tab_{self.acc_id}"
                    self.ws_url = f"ws://127.0.0.1:{self.port}/devtools/page/1"
                    return True

                def close_session_tab(self, keep_open=False):
                    return True

                def check_project_url_accessible(self, project_url=None, navigate_first=True):
                    if self.acc_id == "acc_1" and not acc1_logged_in["val"]:
                        return {"accessible": False, "auth_expired": True, "not_found": False, "reason": "AUTH_EXPIRED"}
                    return {"accessible": True, "auth_expired": False, "not_found": False, "reason": "OK"}

                def create_project_only_on_chatgpt(self, project_name, should_stop_cb=None):
                    url = f"https://chatgpt.com/g/g-p-rot-{ch_key}-{self.acc_id}/project"
                    events.append(("create_proj", self.acc_id, url))
                    self.cg_project_url = url
                    return {"cg_project_id": f"g-p-rot-{self.acc_id}", "project_url": url, "name": project_name, "memory_mode": "project-only"}

                def attach_file_to_project_sources(self, file_path, project_url=None, should_stop_cb=None):
                    txt = Path(file_path).read_text(encoding="utf-8")
                    events.append(("upload_t1", self.acc_id, project_url, "Tieu de da luu #5" in txt))
                    return {"ok": True, "method": "project_files", "file_name": Path(file_path).name}

                def start_fresh_chat(self, step_name="", lock_thinking_medium=True):
                    return True

                def send_prompt_and_wait(self, prompt_text, **kwargs):
                    if self.acc_id == "acc_1":
                        events.append(("expired_mid_run", self.acc_id))
                        raise _FakeCGWebRotate.AccountRateLimitError("acc_1", "Phiên đăng nhập ChatGPT đã hết hạn (/auth/login)")
                    events.append(("prompt_ok", self.acc_id, self.cg_project_url))
                    return '{"items": [{"title_ok": true}]}'

        monkeypatch.setattr(tre_mod, "cgweb", _FakeCGWebRotate)

        # Case 1: acc_1 đã hết hạn ngay từ lúc ensure_title_project -> tự xoay sang acc_2 + nạp bảng tiêu đề
        r_rot = te.ensure_title_project(acc_id="acc_1", project_name="TEST_ROTATE")
        assert r_rot["ok"] is True
        assert r_rot["auto_rotated"] is True
        assert r_rot["from_acc_id"] == "acc_1"
        assert r_rot["acc_id"] == "acc_2"
        assert r_rot["created"] is True
        assert r_rot["synced"] is True
        assert r_rot["synced_count"] == 5
        assert any(ev[0] == "upload_t1" and ev[1] == "acc_2" and ev[3] is True for ev in events)

        # Case 2: Reset sạch state, giả lập acc_1 ban đầu đang sống & có Project riêng,
        # nhưng đúng lúc _ask_title_ai chạy thì acc_1 bị hết hạn -> tự tạo Project cho acc_2 + nạp 5 tiêu đề + hoàn tất prompt!
        events.clear()
        cooldowns.clear()
        acc1_logged_in["val"] = True
        te.save_config(
            {
                "chatgpt_acc_id": "acc_1",
                "title_project_acc_id": "acc_1",
                "title_project_url": f"https://chatgpt.com/g/g-p-old-{ch_key}-acc1/project",
                "title_projects_by_acc": {
                    "acc_1": f"https://chatgpt.com/g/g-p-old-{ch_key}-acc1/project",
                    "acc_2": "",
                },
                "synced_title_projects": {
                    f"https://chatgpt.com/g/g-p-old-{ch_key}-acc1/project": {"synced_at": "2026-12-01 00:00:00", "count": 5}
                },
                "auto_rotate_account": True,
                "auto_upload_archive_on_new_project": True,
            }
        )

        # Kiểm tra rằng từ acc_1 chết giữa chừng, _ask_title_ai tự nhảy qua acc_2 và trả lời thành công
        shared_sess = _FakeCGWebRotate.ChatGPTWebSession(
            project_id="TITLE_RESEARCH",
            acc_id="acc_1",
            cg_project_url=f"https://chatgpt.com/g/g-p-old-{ch_key}-acc1/project",
        )
        ans = te._ask_title_ai("Hay tao 5 tieu de moi", step_label="GEN_ROTATE", cg_session=shared_sess, use_chatgpt_web=True, acc_id="acc_1")
        assert '"title_ok": true' in ans
        assert shared_sess.acc_id == "acc_2"
        assert any(ev[0] == "expired_mid_run" and ev[1] == "acc_1" for ev in events)
        assert any(ev[0] == "create_proj" and ev[1] == "acc_2" for ev in events)
        assert any(ev[0] == "upload_t1" and ev[1] == "acc_2" and ev[3] is True for ev in events)
        assert any(ev[0] == "prompt_ok" and ev[1] == "acc_2" and "acc_2" in (ev[2] or "") for ev in events)
        # Config cũng đã lưu acc_2 & URL mới của acc_2 để lần kế tiếp chạy thẳng trên acc_2
        cfg_now = te.get_config()
        assert cfg_now["chatgpt_acc_id"] == "acc_2"
        assert "acc_2" in cfg_now["title_project_url"]


def test_three_parallel_tabs_three_projects_and_rebalance_both_channels(isolated_writer_env, monkeypatch):
    """
    Kiểm chứng thực tế với threading.Barrier(3) trên CẢ hai kênh (PADRE MX & Nhật Drama):
    - Viết song song 3 bài trên 1 Nick (`acc_1`) BẮT BUỘC mở đồng thời 3 Tab với 3 ChatGPT Project URL khác nhau.
    - Fix triệt để lỗi padre_mx: create_project_only -> create_project_only_on_chatgpt + acquire_project_for_item.
    - Nếu 3 Dàn ý từ trước vô tình gắn chung vào CÙNG 1 Project, khi bấm viết Kịch bản hàng loạt:
      2 bài sau tự chuyển sang Tab 2 & Tab 3 (2 Project mới), chạm Barrier(3) cùng lúc thay vì kẹt còn 1 Tab!
    """
    import threading
    import time

    app, _, _ = isolated_writer_env

    # ------------------------------------------------------------------
    # 1. KÊNH PADRE MX: 3 bài mới + trường hợp 3 bài trót chung 1 Project
    # ------------------------------------------------------------------
    ctx_mx = app.state.contexts["padre_mx"]
    eng_mx = ctx_mx["adas_engine"]
    eng_mx_mod = __import__("channels.padre_mx.backend.adas_script_engine", fromlist=["cgweb"])

    eng_mx.cg_project_manager.save_workflow_config(
        {"use_project_only_workflow": True, "tabs_per_account": 3, "max_items_per_cg_project": 10, "auto_extract_d1_d10_web": False}
    )

    mx_ids = ["MX_PAR_1", "MX_PAR_2", "MX_PAR_3"]
    mx_ideas = []
    for mid in mx_ids:
        d = eng_mx.projects_dir / mid
        d.mkdir(parents=True, exist_ok=True)
        ol_txt = "[PART 1] CANON_TABLE PAYOFF_LEDGER RETENTION_LEDGER\n" + ("Esquema completo del padre carpintero. " * 30)
        (d / "step3_architecture.txt").write_text(ol_txt, encoding="utf-8")
        info = {
            "ma_id": mid,
            "locked_title": f"Titulo paralelo {mid}",
            "title_es": f"Titulo paralelo {mid}",
            "has_outline": True,
            "approved_for_script": True,
            # Cố tình gán cả 3 Dàn ý vào CÙNG 1 Project cũ -> bắt buộc phải rebalance sang Tab 2 & Tab 3!
            "bound_acc_id": "acc_1",
            "bound_cg_project_id": "g-p-mx-shared0",
            "bound_cg_project_url": "https://chatgpt.com/g/g-p-mx-shared0/project",
            "bound_project_name": "MX_N1_Tab1_P01",
            "bound_tab_index": 0,
        }
        (d / "idea_info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        mx_ideas.append(info)
    eng_mx.save_ideas_list(mx_ideas)
    eng_mx.cg_project_manager.register_manual_project(
        "acc_1", "https://chatgpt.com/g/g-p-mx-shared0/project", name="MX_N1_Tab1_P01", tab_index=0
    )

    mx_barrier = threading.Barrier(3, timeout=8.0)
    mx_lock = threading.Lock()
    mx_created_counter = {"n": 1}
    mx_concurrent_urls = set()

    class _FakeCGWebMXPar:
        ACCOUNTS_CONFIG = {"acc_1": {"label": "Acc #1", "port": 9222}}

        @staticmethod
        def ensure_all_saved_chatgpt_accounts_open(run_hidden=False):
            return ["acc_1"]

        @staticmethod
        def check_all_web_accounts_status(force_refresh=False):
            return {"accounts": {"acc_1": {"acc_id": "acc_1", "logged_in": True}}}

        @staticmethod
        def is_account_in_cooldown(acc_id):
            return (False, 0, "")

        class ChatGPTWebSession:
            def __init__(self, project_id="P", acc_id="acc_1", exclude_accs=None, cg_project_url=None):
                self.project_id = project_id
                self.acc_id = acc_id
                self.cg_project_url = cg_project_url
                self.cfg = {"label": "Acc #1", "port": 9222}
                self.port = 9222
                self.tab_id = None
                self.ws_url = None
                self.rebalanced_chat_check = []

            def set_project_url(self, u):
                self.cg_project_url = u

            def open_session_tab(self, **kwargs):
                with mx_lock:
                    self.tab_id = f"tab_{self.project_id}"
                    self.ws_url = f"ws://127.0.0.1:9222/{self.tab_id}"
                return True

            def close_session_tab(self, keep_open=False):
                return True

            def create_project_only_on_chatgpt(self, project_name, should_stop_cb=None):
                with mx_lock:
                    mx_created_counter["n"] += 1
                    pid = f"g-p-mx-new{mx_created_counter['n']}"
                url = f"https://chatgpt.com/g/{pid}/project"
                self.cg_project_url = url
                return {"cg_project_id": pid, "project_url": url, "name": project_name, "memory_mode": "project-only"}

            def start_fresh_chat(self, step_name="", lock_thinking_medium=True):
                self.rebalanced_chat_check.append(step_name)
                return True

            def send_prompt_and_wait(self, prompt_text, **kwargs):
                lbl = str(kwargs.get("step_label") or "")
                if lbl.startswith("STAGE_A_"):
                    with mx_lock:
                        mx_concurrent_urls.add(self.cg_project_url)
                    mx_barrier.wait()
                    return "[PART 1]\n" + ("El padre carpintero guardaba cada recibo original en silencio. " * 220) + "\n[PART 2]\n" + ("La nuera mintio ante toda la familia. " * 320)
                if lbl.startswith("STAGE_B_"):
                    return "[PART 3]\n" + ("El nieto descubrio el expediente notarial. " * 250) + "\n[PART 4]\n" + ("Las pruebas cuadraban dia por dia. " * 250) + "\n[PART 5]\n" + ("El abogado confirmo la validez legal. " * 250)
                if lbl.startswith("STAGE_C_"):
                    return "[PART 6]\n" + ("La audiencia revelo la verdad frente al pueblo. " * 250) + "\n[PART 7]\n" + ("El padre camino en paz hacia su taller. " * 280)
                if lbl.startswith("SEO_"):
                    return "TITULO: El taller del padre\nDESCRIPCION: " + ("Historia mexicana emotiva. " * 15)
                return "OK"

    monkeypatch.setattr(eng_mx_mod, "cgweb", _FakeCGWebMXPar)
    r_mx_start = eng_mx.start_run_ideas_async(
        ma_ids=mx_ids,
        preferred_acc_id="acc_1",
        ai_provider="chatgpt_web",
        only_outline=False,
        run_qa_step5=False,
        generate_green_only=False,
    )
    assert r_mx_start["ok"] is True

    deadline = time.time() + 15.0
    while eng_mx.get_state().get("running") and time.time() < deadline:
        time.sleep(0.1)
    assert eng_mx.get_state().get("running") is False
    assert len(mx_concurrent_urls) == 3, f"PADRE MX chỉ mở {len(mx_concurrent_urls)} Project: {mx_concurrent_urls}"
    mx_ideas_after = {x["ma_id"]: x for x in eng_mx.load_saved_ideas()}
    mx_proj_urls_after = {mx_ideas_after[m]["bound_cg_project_url"] for m in mx_ids}
    assert len(mx_proj_urls_after) == 3
    mx_tab_idxs = {int(mx_ideas_after[m]["bound_tab_index"]) for m in mx_ids}
    assert mx_tab_idxs == {0, 1, 2}, f"PADRE MX tab_index bị trùng: {mx_tab_idxs}"
    mx_reg_pids = [p["cg_project_id"] for p in eng_mx.cg_project_manager.list_projects()]
    assert len(mx_reg_pids) == len(set(mx_reg_pids)) == 3, f"PADRE MX registry bị trùng Project: {mx_reg_pids}"

    # 1b. PADRE MX: Rebalance cả khi chạy CHỈ VIẾT DÀN Ý (only_outline=True) với 3 mã trót gắn chung Project!
    mx_ol_ids = ["MX_OL_1", "MX_OL_2", "MX_OL_3"]
    mx_ol_barrier = threading.Barrier(3, timeout=8.0)
    mx_ol_urls = set()
    _orig_send_mx = _FakeCGWebMXPar.ChatGPTWebSession.send_prompt_and_wait

    def _send_mx_ol_aware(self_s, prompt_text, **kwargs):
        lbl = str(kwargs.get("step_label") or "")
        if lbl.startswith("OUTLINE_"):
            with mx_lock:
                mx_ol_urls.add(self_s.cg_project_url)
            mx_ol_barrier.wait()
            return "[PART 1] CANON_TABLE PAYOFF_LEDGER RETENTION_LEDGER\n" + ("Esquema completo del padre. " * 30)
        return _orig_send_mx(self_s, prompt_text, **kwargs)

    monkeypatch.setattr(_FakeCGWebMXPar.ChatGPTWebSession, "send_prompt_and_wait", _send_mx_ol_aware)
    mx_ol_infos = []
    for mid in mx_ol_ids:
        d = eng_mx.projects_dir / mid
        d.mkdir(parents=True, exist_ok=True)
        info = {
            "ma_id": mid,
            "locked_title": f"Titulo outline {mid}",
            "title_es": f"Titulo outline {mid}",
            "has_outline": False,
            "bound_acc_id": "acc_1",
            "bound_cg_project_id": "g-p-mx-shared0",
            "bound_cg_project_url": "https://chatgpt.com/g/g-p-mx-shared0/project",
            "bound_project_name": "MX_N1_Tab1_P01",
            "bound_tab_index": 0,
        }
        (d / "idea_info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        mx_ol_infos.append(info)
    eng_mx.save_ideas_list(list(mx_ideas_after.values()) + mx_ol_infos)
    r_mx_ol = eng_mx.start_run_ideas_async(
        ma_ids=mx_ol_ids,
        preferred_acc_id="acc_1",
        ai_provider="chatgpt_web",
        only_outline=True,
        run_qa_step5=False,
        generate_green_only=False,
    )
    assert r_mx_ol["ok"] is True
    deadline_ol = time.time() + 15.0
    while eng_mx.get_state().get("running") and time.time() < deadline_ol:
        time.sleep(0.1)
    assert eng_mx.get_state().get("running") is False
    assert len(mx_ol_urls) == 3, f"PADRE MX only_outline chỉ mở {len(mx_ol_urls)} Project: {mx_ol_urls}"

    # ------------------------------------------------------------------
    # 2. KÊNH NHẬT DRAMA: 3 Dàn ý trót chung 1 Project -> Rebalance đủ 3 Tab = 3 Project!
    # ------------------------------------------------------------------
    ctx_jp = app.state.contexts["nhat_drama"]
    eng_jp = ctx_jp["adas_engine"]
    eng_jp_mod = __import__("channels.nhat_drama.backend.adas_script_engine", fromlist=["ChatGPTWebSession"])

    eng_jp.cg_project_manager.save_workflow_config(
        {"use_project_only_workflow": True, "tabs_per_account": 3, "max_items_per_cg_project": 10, "auto_extract_d1_d10_web": False}
    )
    eng_jp.skip_thumbnail_generation = True

    jp_ids = ["JP_PAR_1", "JP_PAR_2", "JP_PAR_3"]
    jp_ideas = []
    for mid in jp_ids:
        d = eng_jp.projects_dir / mid
        d.mkdir(parents=True, exist_ok=True)
        (d / "step3_architecture.txt").write_text(
            "STORY BIBLE SCENE 1-24 LOGIC LEDGER APPROVED_FOR_DRAFTING\n" + ("日本語の構成詳細と証拠リスト。 " * 35),
            encoding="utf-8",
        )
        info = {
            "ma_id": mid,
            "draft_title_ja": f"テストタイトル {mid}",
            "locked_title": f"テストタイトル {mid}",
            "has_outline": True,
            "approved_for_script": True,
            "needs_manual_approval": True,
            "bound_acc_id": "acc_1",
            "bound_cg_project_id": "g-p-jp-shared0",
            "bound_cg_project_url": "https://chatgpt.com/g/g-p-jp-shared0/project",
            "bound_project_name": "KB_N1_Tab1_P01",
            "bound_tab_slot": 0,
        }
        (d / "idea_info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        jp_ideas.append(info)
    eng_jp.save_ideas_list(jp_ideas)
    eng_jp.cg_project_manager.register_project(
        "acc_1", "https://chatgpt.com/g/g-p-jp-shared0/project", name="KB_N1_Tab1_P01", tab_slot=0, memory_mode="project-only"
    )

    jp_barrier = threading.Barrier(3, timeout=8.0)
    jp_lock = threading.Lock()
    jp_created_counter = {"n": 1}
    jp_concurrent_urls = set()

    class _FakeSessionJPPar:
        def __init__(self, project_id="P", acc_id="acc_1", exclude_accs=None, cg_project_url=None):
            self.project_id = project_id
            self.acc_id = acc_id
            self.cg_project_url = cg_project_url
            self.cfg = {"label": "Acc #1", "port": 9222}
            self.port = 9222
            self.tab_id = None
            self.ws_url = None

        def set_project_url(self, u):
            self.cg_project_url = u

        def open_session_tab(self, **kwargs):
            with jp_lock:
                self.tab_id = f"tab_{self.project_id}"
                self.ws_url = f"ws://127.0.0.1:9222/{self.tab_id}"
            return True

        def close_session_tab(self, keep_open=False):
            return True

        def create_project_only_on_chatgpt(self, project_name, should_stop_cb=None):
            with jp_lock:
                jp_created_counter["n"] += 1
                pid = f"g-p-jp-new{jp_created_counter['n']}"
            url = f"https://chatgpt.com/g/{pid}/project"
            self.cg_project_url = url
            return {"cg_project_id": pid, "project_url": url, "name": project_name, "memory_mode": "project-only"}

        def start_fresh_chat(self, step_name="", lock_thinking_medium=True):
            return True

        def send_prompt_and_wait(self, prompt_text, **kwargs):
            lbl = str(kwargs.get("step_label") or "")
            if lbl.startswith("STEP4_PART_A") or lbl.startswith("PART_A") or lbl == "STEP_4A":
                with jp_lock:
                    jp_concurrent_urls.add(self.cg_project_url)
                jp_barrier.wait()
                return ("古い工場の職人だった父は、家族のために黙って通帳と証書を守り続けていた。" * 380)
            if lbl.startswith("STEP4_PART_B") or lbl.startswith("PART_B") or lbl == "STEP_4B":
                return ("やがて結婚式の前夜に古い契約書の原本と公証人の記録が静かに見つかった。" * 380)
            if lbl.startswith("STEP4_PART_C") or lbl.startswith("PART_C") or lbl == "STEP_4C":
                return ("真実が明らかになった朝、父は自分の名前と誇りを取り戻して静かに歩き出した。" * 380)
            return "TITLE: テストタイトル\nDESCRIPTION: 感動の日本ドラマ。\nTAGS: 感動, 家族"

    monkeypatch.setattr(eng_jp_mod, "ChatGPTWebSession", _FakeSessionJPPar)
    monkeypatch.setattr(eng_jp_mod, "select_best_available_account", lambda pref=None, project_id=None, exclude_accs=None: pref or "acc_1")
    monkeypatch.setattr(eng_jp_mod, "is_account_in_cooldown", lambda acc_id: (False, 0, ""))
    monkeypatch.setattr(
        "channels.nhat_drama.backend.chatgpt_web_client.ensure_all_saved_chatgpt_accounts_open",
        lambda run_hidden=False: ["acc_1"],
    )
    monkeypatch.setattr(
        "channels.nhat_drama.backend.chatgpt_web_client.check_all_web_accounts_status",
        lambda force_refresh=False: {"accounts": {"acc_1": {"acc_id": "acc_1", "logged_in": True}}},
    )
    monkeypatch.setattr(
        "channels.nhat_drama.backend.chatgpt_web_client.sweep_completed_and_idle_tabs_across_all_accounts",
        lambda: {},
    )

    r_jp_start = eng_jp.start_run_ideas_async(
        ma_ids=jp_ids,
        preferred_acc_id="acc_1",
        auto_produce_video=False,
        ai_provider="chatgpt_web",
        force_rewrite_script=False,
        max_retries=0,
        only_outline=False,
    )
    assert r_jp_start["ok"] is True

    deadline_jp = time.time() + 18.0
    while eng_jp._run_worker_active and time.time() < deadline_jp:
        time.sleep(0.1)
    assert eng_jp._run_worker_active is False
    assert len(jp_concurrent_urls) == 3, f"Nhật Drama chỉ mở {len(jp_concurrent_urls)} Project: {jp_concurrent_urls}"
    jp_ideas_after = {x["ma_id"]: x for x in eng_jp.load_saved_ideas()}
    jp_proj_urls_after = {jp_ideas_after[m]["bound_cg_project_url"] for m in jp_ids}
    assert len(jp_proj_urls_after) == 3
    jp_tab_slots = {int(jp_ideas_after[m]["bound_tab_slot"]) for m in jp_ids}
    assert jp_tab_slots == {0, 1, 2}, f"Nhật Drama tab_slot bị trùng: {jp_tab_slots}"

    # 2b. Nhật Drama: Rebalance cả khi chạy CHỈ VIẾT DÀN Ý (only_outline=True) trên 3 mã trót gắn chung Project!
    jp_ol_ids = ["JP_OL_1", "JP_OL_2", "JP_OL_3"]
    jp_ol_barrier = threading.Barrier(3, timeout=8.0)
    jp_ol_urls = set()
    _orig_send_jp = _FakeSessionJPPar.send_prompt_and_wait

    def _send_jp_ol_aware(self_s, prompt_text, **kwargs):
        lbl = str(kwargs.get("step_label") or "")
        if lbl == "STEP_3":
            with jp_lock:
                jp_ol_urls.add(self_s.cg_project_url)
            jp_ol_barrier.wait()
            return "STORY BIBLE SCENE 1-24 LOGIC LEDGER APPROVED_FOR_DRAFTING\n" + ("日本語の構成詳細と証拠リスト。 " * 35)
        return _orig_send_jp(self_s, prompt_text, **kwargs)

    monkeypatch.setattr(_FakeSessionJPPar, "send_prompt_and_wait", _send_jp_ol_aware)
    jp_ol_infos = []
    for mid in jp_ol_ids:
        d = eng_jp.projects_dir / mid
        d.mkdir(parents=True, exist_ok=True)
        info = {
            "ma_id": mid,
            "draft_title_ja": f"構成テスト {mid}",
            "locked_title": f"構成テスト {mid}",
            "has_outline": False,
            "approved_for_script": False,
            "needs_manual_approval": True,
            "bound_acc_id": "acc_1",
            "bound_cg_project_id": "g-p-jp-shared0",
            "bound_cg_project_url": "https://chatgpt.com/g/g-p-jp-shared0/project",
            "bound_project_name": "KB_N1_Tab1_P01",
            "bound_tab_slot": 0,
        }
        (d / "idea_info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        jp_ol_infos.append(info)
    eng_jp.save_ideas_list(list(jp_ideas_after.values()) + jp_ol_infos)
    r_jp_ol = eng_jp.start_run_ideas_async(
        ma_ids=jp_ol_ids,
        preferred_acc_id="acc_1",
        auto_produce_video=False,
        ai_provider="chatgpt_web",
        force_rewrite_script=False,
        max_retries=0,
        only_outline=True,
    )
    assert r_jp_ol["ok"] is True
    deadline_jp_ol = time.time() + 18.0
    while eng_jp._run_worker_active and time.time() < deadline_jp_ol:
        time.sleep(0.1)
    assert eng_jp._run_worker_active is False
    assert len(jp_ol_urls) == 3, f"Nhật Drama only_outline chỉ mở {len(jp_ol_urls)} Project: {jp_ol_urls}"


def test_group_stats_summary_and_cluster_aware_video_distribution(isolated_writer_env):
    """Kiểm định V2.6.0: Bảng thống kê Cụm/Nhóm (Cụm 1..N, Hạt giống, Dàn ý) + Phân bổ video nhiều kênh + UI lọc KB xong."""
    app, c, tmp_path = isolated_writer_env
    from channels.nhat_drama.backend.cluster_classifier import _pair_key as jp_pair_key
    from channels.padre_mx.backend.cluster_classifier import _pair_key as mx_pair_key
    from shared.shared_license import generate_license_key, get_machine_hwids

    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert c.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    # 1) Kiểm tra frontend routes & DOM elements mới trên cả 2 kênh
    r_shared = c.get("/static/shared_distribution_ui.js")
    assert r_shared.status_code == 200 and "StudioDistUI" in r_shared.text
    for ck in ("nhat_drama", "padre_mx"):
        r_ui = c.get(f"/ui/{ck}/index.html")
        assert r_ui.status_code == 200
        assert "script_done" in r_ui.text
        assert "ideas-cnt-script-done" in r_ui.text
        assert "dist-group-stats-host" in r_ui.text
        assert "dist-panel-host" in r_ui.text
        assert "/static/shared_distribution_ui.js" in r_ui.text

    # 2) Kênh nhat_drama: tạo 8 KB đã viết xong (2 hạt giống, Cụm 1 = 4 bài, Cụm 2 = 2 bài) + 1 mã mới chỉ xong DY
    jp_ctx = app.state.contexts["nhat_drama"]
    jp_cs = jp_ctx["cluster_service"]
    jp_adas = jp_ctx["adas_engine"]

    jp_scripts = {
        "JP_S1": "老後の喫茶店で働く元職人の静かな再出発物語。 " * 120,
        "JP_S2": "山奥の温泉旅館で出会った親子の和解ストーリー。 " * 120,
        "JP_C1_1": "団地で暮らす定年退職後の夫と長男の財産トラブル第1話。 " * 120,
        "JP_C1_2": "団地で暮らす定年退職後の夫と長男の財産トラブル第2話。 " * 120,
        "JP_C1_3": "団地で暮らす定年退職後の夫と長男の財産トラブル第3話。 " * 120,
        "JP_C1_4": "団地で暮らす定年退職後の夫と長男の財産トラブル第4話。 " * 120,
        "JP_C2_1": "元大企業部長が町工場の顧問として復活する逆転劇A。 " * 120,
        "JP_C2_2": "元大企業部長が町工場の顧問として復活する逆転劇B。 " * 120,
    }
    jp_shas = {}
    jp_ideas = []
    for mid, txt in jp_scripts.items():
        pdir = jp_cs.projects_dir / mid
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "script_clean.txt").write_text(txt, encoding="utf-8")
        (pdir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").write_text(f"TITLE {mid}\nDESC", encoding="utf-8")
        sha = hashlib.sha256(txt.encode("utf-8")).hexdigest()
        jp_shas[mid] = sha
        (pdir / "dau_van_tay_noi_dung.json").write_text(
            json.dumps({"sha256": sha, "noi_dung": {f"D{i}": mid for i in range(1, 11)}}),
            encoding="utf-8",
        )
        info = {
            "ma_id": mid,
            "locked_title": f"タイトル {mid}",
            "has_outline": True,
            "has_script": True,
            "has_seo": True,
            "pure_char_count": len(txt.replace(" ", "")),
        }
        (pdir / "idea_info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        jp_ideas.append(info)

    # Thêm 1 mã chỉ mới xong Dàn ý (chưa có KB -> không được tính vào đã viết xong & không bị chia)
    ol_only_dir = jp_cs.projects_dir / "JP_OL_ONLY"
    ol_only_dir.mkdir(parents=True, exist_ok=True)
    (ol_only_dir / "step3_architecture.txt").write_text("STORY BIBLE OUTLINE ONLY " * 40, encoding="utf-8")
    ol_only_info = {
        "ma_id": "JP_OL_ONLY",
        "locked_title": "Chưa viết KB JP_OL_ONLY",
        "has_outline": True,
        "has_script": False,
        "has_seo": False,
    }
    (ol_only_dir / "idea_info.json").write_text(json.dumps(ol_only_info, ensure_ascii=False), encoding="utf-8")
    jp_ideas.append(ol_only_info)
    jp_adas.save_ideas_list(jp_ideas)

    c1_set = {"JP_C1_1", "JP_C1_2", "JP_C1_3", "JP_C1_4"}
    c2_set = {"JP_C2_1", "JP_C2_2"}
    jp_pairs = {}
    all_jp_mids = sorted(jp_scripts.keys())
    for i, a in enumerate(all_jp_mids):
        for b in all_jp_mids[i + 1 :]:
            if a in c1_set and b in c1_set:
                pct = 68.0
            elif a in c2_set and b in c2_set:
                pct = 55.0
            else:
                pct = 9.0
            jp_pairs[jp_pair_key(jp_shas[a], jp_shas[b])] = {"pct": pct, "provider": "9router"}
    jp_cs.save_pair_cache(jp_pairs)
    rep_jp = jp_cs.run_check_and_classify_sync(low_threshold=20.0, cluster_threshold=30.0, reclassify_only=True)
    assert rep_jp["so_hat_giong_doc_lap"] == 2
    assert rep_jp["so_cum_trung"] == 2

    # Tạo thêm outline report giả lập để kiểm tra group_stats.outline_groups
    jp_cs.outline_report_path.parent.mkdir(parents=True, exist_ok=True)
    jp_cs.outline_report_path.write_text(
        json.dumps(
            {
                "tong_dan_y_moi": 4,
                "so_dan_y_dat": 1,
                "so_dan_y_trung": 3,
                "so_cum_trung": 1,
                "clusters_summary": [
                    {
                        "cluster_name": "CUM_001",
                        "count": 3,
                        "members": ["OL_A", "OL_B", "OL_C"],
                        "refs": [],
                        "keep_id": "OL_A",
                        "max_pct": 48.0,
                        "anchor": "OL_A",
                        "folder": str(tmp_path / "ol_cum1"),
                        "overflow_deleted_count": 0,
                    }
                ],
                "chi_tiet_bai": [
                    {"ma_id": "OL_CLEAN", "outline_pass": True, "max_pct": 12.0},
                    {"ma_id": "OL_A", "outline_pass": False, "max_pct": 48.0},
                    {"ma_id": "OL_B", "outline_pass": False, "max_pct": 48.0},
                    {"ma_id": "OL_C", "outline_pass": False, "max_pct": 45.0},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    h_jp = {"X-Studio-Channel": "nhat_drama"}
    r_sum_jp = c.get("/api/cluster/summary", headers=h_jp)
    assert r_sum_jp.status_code == 200
    sum_jp = r_sum_jp.json()
    gs_jp = sum_jp["group_stats"]
    assert gs_jp["total_completed_scripts"] == 8
    assert gs_jp["total_unassigned_scripts"] == 8
    assert gs_jp["kpis"]["seed_count"] == 2
    assert gs_jp["kpis"]["cluster_count"] == 2
    assert gs_jp["kpis"]["cluster_scripts_count"] == 6
    c1_row = next(r for r in gs_jp["script_groups"] if r["group_type"] == "cluster" and r["count"] == 4)
    c2_row = next(r for r in gs_jp["script_groups"] if r["group_type"] == "cluster" and r["count"] == 2)
    assert set(c1_row["members"]) == c1_set
    assert set(c2_row["members"]) == c2_set
    assert any(r["group_type"] == "outline_cluster" and r["count"] == 3 for r in gs_jp["outline_groups"])

    # Cấu hình 2 kênh phân bổ JP
    out_jp_a = tmp_path / "RENDER_JP_A"
    out_jp_b = tmp_path / "RENDER_JP_B"
    r_cfg = c.post(
        "/api/distribution/config",
        headers=h_jp,
        json={
            "channels": [
                {"target_id": "jp_a", "name": "Kênh JP A", "output_dir": str(out_jp_a), "active": True, "order": 1},
                {"target_id": "jp_b", "name": "Kênh JP B", "output_dir": str(out_jp_b), "active": True, "order": 2},
            ]
        },
    )
    assert r_cfg.status_code == 200 and len(r_cfg.json()["overview"]["channels"]) == 2

    # Dry-run preview theo luật V2.7:
    # - 2 bài Hạt giống <= 30% (`JP_S1`, `JP_S2`) giữ ở Kho Chờ Nhóm (chưa chia kênh: skipped_under_30_count == 2).
    # - Cụm 1 (4 bài) & Cụm 2 (2 bài) chia trên 2 kênh -> MỖI CỤM TỐI ĐA 1 KB / 1 KÊNH:
    #   Kênh JP A nhận 2 bài (1 Cụm 1 + 1 Cụm 2), Kênh JP B nhận 2 bài (1 Cụm 1 + 1 Cụm 2);
    #   2 bài dư của Cụm 1 giữ lại chờ thêm kênh mới (`skipped_cluster_cap_count == 2`).
    r_prev = c.post(
        "/api/distribution/preview",
        headers=h_jp,
        json={"source_mode": "all_classified", "pick_strategy": "split_all", "only_unassigned": True},
    )
    assert r_prev.status_code == 200
    prev_jp = r_prev.json()
    assert prev_jp["planned_count"] == 4
    assert prev_jp["skipped_under_30_count"] == 2
    assert prev_jp["skipped_cluster_cap_count"] == 2
    assert set(prev_jp["skipped_under_30_ids"]) == {"JP_S1", "JP_S2"}
    assert all("JP_OL_ONLY" != x["ma_id"] for x in prev_jp["plan"])
    for ch_s in prev_jp["by_channel"]:
        assert ch_s["planned_count"] == 2
        ch_plan = [x for x in prev_jp["plan"] if x["target_id"] == ch_s["target_id"]]
        assert sum(1 for x in ch_plan if x["ma_id"] in c1_set) == 1
        assert sum(1 for x in ch_plan if x["ma_id"] in c2_set) == 1

    # Execute & kiểm tra file sạch + manifest + badge Tab 1 + khóa cứng 1 KB/Cụm/Kênh ở lần 2
    r_exec = c.post(
        "/api/distribution/execute",
        headers=h_jp,
        json={"source_mode": "all_classified", "pick_strategy": "split_all", "only_unassigned": True, "copy_to_folders": True},
    )
    assert r_exec.status_code == 200
    exec_jp = r_exec.json()
    assert exec_jp["executed_count"] == 4 and exec_jp["copied_count"] == 4
    assert (out_jp_a / "_DANH_SACH_PHAN_BO.csv").is_file()
    assert (out_jp_b / "_DANH_SACH_PHAN_BO.txt").is_file()
    for ch_dir in (out_jp_a, out_jp_b):
        sub_dirs = [d for d in ch_dir.iterdir() if d.is_dir()]
        assert len(sub_dirs) == 2
        for sd in sub_dirs:
            assert (sd / "script_clean.txt").is_file()
            assert (sd / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").is_file()
            assert (sd / "idea_info.json").is_file()

    ideas_resp_jp = c.get("/api/adas/ideas", headers=h_jp).json()["ideas"]
    assigned_names = {it["ma_id"]: it.get("assigned_channel_name") for it in ideas_resp_jp if it.get("assigned_channel_name")}
    assert len(assigned_names) == 4
    assert all(v in ("Kênh JP A", "Kênh JP B") for v in assigned_names.values())
    assert "JP_S1" not in assigned_names and "JP_S2" not in assigned_names

    # Nếu chưa thêm kênh mới: 2 bài Cụm 1 còn tồn + 2 bài <=30% vẫn KHÔNG phát cho JP A/B
    r_prev_again = c.post(
        "/api/distribution/preview",
        headers=h_jp,
        json={"source_mode": "all_classified", "pick_strategy": "split_all", "only_unassigned": True},
    )
    assert r_prev_again.json()["planned_count"] == 0
    assert r_prev_again.json()["skipped_assigned_count"] == 4
    assert r_prev_again.json()["skipped_cluster_cap_count"] == 2
    assert r_prev_again.json()["skipped_under_30_count"] == 2

    # Thêm Kênh JP C -> lập tức phát đúng 1 bài Cụm 1 còn tồn sang JP C (không chạm JP A/B, vẫn giữ 1 bài chờ JP D)
    out_jp_c = tmp_path / "RENDER_JP_C"
    assert c.post(
        "/api/distribution/config",
        headers=h_jp,
        json={
            "channels": [
                {"target_id": "jp_a", "name": "Kênh JP A", "output_dir": str(out_jp_a), "active": True, "order": 1},
                {"target_id": "jp_b", "name": "Kênh JP B", "output_dir": str(out_jp_b), "active": True, "order": 2},
                {"target_id": "jp_c", "name": "Kênh JP C", "output_dir": str(out_jp_c), "active": True, "order": 3},
            ]
        },
    ).status_code == 200
    r_prev_c = c.post(
        "/api/distribution/preview",
        headers=h_jp,
        json={"source_mode": "all_classified", "pick_strategy": "split_all", "only_unassigned": True},
    )
    prev_c = r_prev_c.json()
    assert prev_c["planned_count"] == 1
    assert prev_c["plan"][0]["target_id"] == "jp_c"
    assert prev_c["plan"][0]["ma_id"] in c1_set
    assert prev_c["skipped_cluster_cap_count"] == 1

    # Gỡ phân bổ Kênh JP A: xóa sạch bundle đã copy, giữ nguyên kho gốc & bỏ badge trên Tab 1
    r_unassign = c.post(
        "/api/distribution/unassign",
        headers=h_jp,
        json={"target_id": "jp_a", "delete_copied_files": True},
    )
    assert r_unassign.status_code == 200 and r_unassign.json()["removed_count"] == 2
    assert len([d for d in out_jp_a.iterdir() if d.is_dir()]) == 0
    assert (jp_cs.projects_dir / "JP_C1_1" / "script_clean.txt").is_file()

    # 3) Kênh padre_mx: kiểm tra cô lập dữ liệu & phân bổ theo mã chọn + copy THUMBNAIL-NENXANH.png
    h_mx = {"X-Studio-Channel": "padre_mx"}
    r_state_mx = c.get("/api/distribution/state", headers=h_mx)
    assert r_state_mx.status_code == 200
    assert r_state_mx.json()["assignments_count"] == 0  # Không dính JP

    mx_ctx = app.state.contexts["padre_mx"]
    mx_cs = mx_ctx["cluster_service"]
    mx_adas = mx_ctx["adas_engine"]
    mx_shas = {}
    mx_ideas = []
    for mid in ("MX01", "MX02", "MX03"):
        pdir = mx_cs.projects_dir / mid
        pdir.mkdir(parents=True, exist_ok=True)
        txt = f"Historia mexicana en Jalisco sobre un padre anciano llamado Don Mateo {mid}. " * 110
        (pdir / "script_clean.txt").write_text(txt, encoding="utf-8")
        (pdir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").write_text(f"TITULO {mid}\nSEO", encoding="utf-8")
        (pdir / "THUMBNAIL-NENXANH.png").write_bytes(b"\x89PNG\r\n\x1a\nFAKEPNG" + mid.encode("ascii"))
        sha = hashlib.sha256(txt.encode("utf-8")).hexdigest()
        mx_shas[mid] = sha
        (pdir / "dau_van_tay_noi_dung.json").write_text(
            json.dumps({"sha256": sha, "noi_dung": {f"D{i}": mid for i in range(1, 11)}}),
            encoding="utf-8",
        )
        info = {
            "ma_id": mid,
            "locked_title": f"Titulo {mid}",
            "has_outline": True,
            "has_script": True,
            "has_seo": True,
            "has_green": True,
        }
        (pdir / "idea_info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        mx_ideas.append(info)
    mx_adas.save_ideas_list(mx_ideas)

    mx_pairs = {}
    for i, a in enumerate(("MX01", "MX02", "MX03")):
        for b in ("MX01", "MX02", "MX03")[i + 1 :]:
            mx_pairs[mx_pair_key(mx_shas[a], mx_shas[b])] = {"pct": 64.0, "provider": "9router"}
    mx_cs.save_pair_cache(mx_pairs)
    mx_cs.run_check_and_classify_sync(low_threshold=20.0, cluster_threshold=35.0, reclassify_only=True)

    mx_out_dirs = [tmp_path / f"MX_CH_{i}" for i in (1, 2, 3)]
    c.post(
        "/api/distribution/config",
        headers=h_mx,
        json={
            "channels": [
                {"target_id": f"mx_{i}", "name": f"Canal MX {i}", "output_dir": str(mx_out_dirs[i - 1]), "active": True, "order": i}
                for i in (1, 2, 3)
            ]
        },
    )
    r_mx_exec = c.post(
        "/api/distribution/execute",
        headers=h_mx,
        json={"source_mode": "selected_ids", "ma_ids": ["MX01", "MX02", "MX03"], "pick_strategy": "split_all", "copy_to_folders": True},
    )
    assert r_mx_exec.status_code == 200
    assert r_mx_exec.json()["executed_count"] == 3
    for d in mx_out_dirs:
        subdirs = [x for x in d.iterdir() if x.is_dir()]
        assert len(subdirs) == 1
        assert (subdirs[0] / "THUMBNAIL-NENXANH.png").is_file()
        assert (subdirs[0] / "script_clean.txt").is_file()


def test_chatgpt_logged_out_detection_auto_closes_browser_both_channels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Kiểm định check đăng nhập thật ChatGPT Web & tự đóng Chrome ngay khi phát hiện nick đã out ở cả 2 kênh."""
    import time
    shared_root = tmp_path / "SHARED_PROFILES"
    monkeypatch.setenv("STUDIO_SHARED_CHATGPT_DIR", str(shared_root))
    monkeypatch.setenv("STUDIO_LICENSE_DIR", str(tmp_path / "LIC_DIR"))

    from shared import shared_chatgpt_profiles as scp
    from channels.nhat_drama.backend import chatgpt_web_client as jp_cgw
    from channels.padre_mx.backend import chatgpt_web_client as mx_cgw

    for mod_idx, cgw in enumerate((jp_cgw, mx_cgw), 1):
        sub_root = shared_root / f"run_{mod_idx}"
        monkeypatch.setenv("STUDIO_SHARED_CHATGPT_DIR", str(sub_root))
        new_cfg = scp.build_shared_chatgpt_accounts_config()
        monkeypatch.setattr(cgw, "ACCOUNTS_CONFIG", new_cfg)
        cgw._STATUS_CACHE["data"] = None
        cgw._STATUS_CACHE["ts"] = 0.0
        cgw._LAST_VERIFIED_LOGIN_BY_PORT.clear()
        for aid in cgw.CHATGPT_ACC_IDS:
            cgw._ACTIVE_JOBS_BY_ACC[aid] = {}
            cgw._PENDING_PROJECTS_BY_ACC[aid] = set()
            cgw._ACCOUNT_COOLDOWN_UNTIL[aid] = 0.0
            scp.clear_manual_login_grace(aid)

        # 1) Profile đã có file Cookies > 45KB nhưng .studio_account_info.json ghi logged_in=False -> KHÔNG được phép mở lại
        p1 = Path(new_cfg["acc_1"]["profile_dir"])
        (p1 / "Default" / "Network").mkdir(parents=True, exist_ok=True)
        (p1 / "Default" / "Network" / "Cookies").write_bytes(b"X" * 60000)
        scp.write_profile_saved_login_state(str(p1), logged_in=False, reason="Out truoc do")
        assert cgw._profile_has_saved_chatgpt_login(str(p1)) is False

        # Tạo acc_1 (đang tưởng còn đăng nhập ở file cũ nhưng thực chất đã out trên tab /c/...) & acc_2 (đăng nhập thật)
        scp.write_profile_saved_login_state(str(p1), logged_in=True, user_email="old@out.com")
        p2 = Path(new_cfg["acc_2"]["profile_dir"])
        p2.mkdir(parents=True, exist_ok=True)
        scp.write_profile_saved_login_state(str(p2), logged_in=True, user_email="live@ok.com")

        open_ports = set()
        closed_accs = []
        port_to_acc = {v["port"]: k for k, v in new_cfg.items()}
        logged_out_ports = {new_cfg["acc_1"]["port"]}

        def _fake_cdp_get_tabs(port, timeout=1.2):
            if port not in open_ports:
                return None
            # Cố tình gắn URL /c/ cũ để kiểm chứng không báo ảo logged_in=True khi phiên đã out!
            return [{"id": f"tab_{port}_1", "url": "https://chatgpt.com/c/old-session-123", "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/page/1"}]

        def _fake_eval_js(ws_url, expr, await_promise=False, timeout=4.0):
            port = int(str(ws_url).split(":")[2].split("/")[0])
            if port in logged_out_ports:
                if "login_req" in expr:
                    return {"blank": False, "wrong_proj": False, "ready": False, "login_req": True}
                return {"logged_in": False, "definitive": True, "user": "Chưa đăng nhập ChatGPT (Hiện nút Log in)"}
            if "login_req" in expr:
                return {"blank": False, "wrong_proj": False, "ready": True, "login_req": False}
            return {"logged_in": True, "definitive": True, "user": "live@ok.com", "plan": "plus"}

        def _fake_popen(args, **kwargs):
            for a in args:
                if str(a).startswith("--remote-debugging-port="):
                    open_ports.add(int(str(a).split("=")[1]))
            class _DummyProc:
                pid = 99991
            return _DummyProc()

        def _fake_close_instance(port, profile_dir, **kwargs):
            aid = port_to_acc.get(int(port))
            if aid:
                closed_accs.append(aid)
            open_ports.discard(int(port))
            return {"ok": True, "port": int(port), "closed_gracefully": True, "killed_pids": []}

        monkeypatch.setattr(cgw, "_cdp_get_tabs", _fake_cdp_get_tabs)
        monkeypatch.setattr(cgw, "_cdp_eval_js", _fake_eval_js)
        monkeypatch.setattr(cgw, "_install_chatgpt_tab_protection_js", lambda *_a, **_kw: None)
        monkeypatch.setattr(cgw, "_set_single_port_cdp_window_bounds", lambda *_a, **_kw: 1)
        monkeypatch.setattr(cgw, "_get_pids_using_profile", lambda *_a, **_kw: [])
        monkeypatch.setattr(cgw, "_move_chrome_windows_for_pids", lambda *_a, **_kw: 0)
        monkeypatch.setattr(cgw, "find_chrome_executable", lambda: "chrome.exe")
        monkeypatch.setattr(cgw.subprocess, "Popen", _fake_popen)
        monkeypatch.setattr(scp, "close_chrome_browser_instance", _fake_close_instance)

        # 2) ensure_all_saved_chatgpt_accounts_open mở thử các profile saved -> phát hiện acc_1 bị out dù có /c/ URL -> TẮT NGAY acc_1 & chỉ giữ acc_2!
        logged = cgw.ensure_all_saved_chatgpt_accounts_open(run_hidden=False)
        assert logged == ["acc_2"], f"Kênh {mod_idx} kỳ vọng chỉ còn acc_2 đăng nhập thật, nhận được: {logged}"
        assert "acc_1" in closed_accs, f"Kênh {mod_idx} phải tự tắt Chrome acc_1 khi bị out!"
        assert new_cfg["acc_1"]["port"] not in open_ports
        assert new_cfg["acc_2"]["port"] in open_ports
        assert scp.read_profile_saved_login_state(str(p1)).get("logged_in") is False

        # 3) select_best_available_account(preferred_acc_id="acc_1") KHÔNG được trả về nick bị out -> tự chuyển sang acc_2
        picked = cgw.select_best_available_account(preferred_acc_id="acc_1", project_id="P_TEST")
        assert picked == "acc_2"

        # 4) Khi TẤT CẢ nick đều out -> KHÔNG mở thêm Chrome nào & báo lỗi rõ ràng thay vì mở web vứt đấy
        logged_out_ports.add(new_cfg["acc_2"]["port"])
        open_ports.clear()
        closed_accs.clear()
        scp.write_profile_saved_login_state(str(p2), logged_in=True, user_email="live@ok.com")
        with pytest.raises(cgw.AccountRateLimitError) as exc_info:
            cgw.select_best_available_account(preferred_acc_id="acc_2", project_id="P_ALL_OUT")
        assert "Chưa đăng nhập" in str(exc_info.value) or "đã bị tự động đóng" in str(exc_info.value) or "đăng xuất" in str(exc_info.value)
        assert new_cfg["acc_2"]["port"] not in open_ports
        assert "acc_2" in closed_accs

        # 5) Manual login grace: bấm nút mở đăng nhập thủ công -> check status với auto_close_logged_out=True KHÔNG tự tắt Chrome của user!
        closed_accs.clear()
        cgw.ensure_chrome_debug_browser_open(acc_id="acc_1", run_hidden=False, force_bring_to_front=True, manual_login=True)
        assert new_cfg["acc_1"]["port"] in open_ports
        st_manual = cgw.check_all_web_accounts_status(force_refresh=True, auto_close_logged_out=True)["accounts"]["acc_1"]
        assert st_manual["browser_open"] is True and st_manual["logged_in"] is False
        assert "acc_1" not in closed_accs

        # Khi HẾT grace đăng nhập thủ công (ví dụ mở tự động bị hết phiên) -> check status / sweep tự tắt Chrome ngay!
        scp.clear_manual_login_grace("acc_1")
        st_auto = cgw.check_all_web_accounts_status(force_refresh=True, auto_close_logged_out=True)["accounts"]["acc_1"]
        assert "acc_1" in closed_accs
        assert st_auto["browser_open"] is False
        assert new_cfg["acc_1"]["port"] not in open_ports

        # 6) Nếu 1 nick đang tưởng còn đăng nhập ở session trước nhưng bất ngờ out đúng lúc mở tab -> open_session_tab() tắt ngay, không chờ 25s
        scp.write_profile_saved_login_state(str(p1), logged_in=True, user_email="ok@test.com")
        logged_out_ports.discard(new_cfg["acc_1"]["port"])
        sess = cgw.ChatGPTWebSession(project_id="P_TAB_OUT", acc_id="acc_1")
        logged_out_ports.add(new_cfg["acc_1"]["port"])  # Out đột ngột ngay trước lúc open_session_tab
        closed_accs.clear()
        t_start = time.time()
        tab_ok = sess.open_session_tab(force_new_chat=True, lock_thinking_medium=False)
        elapsed = time.time() - t_start
        assert tab_ok is False and elapsed < 6.0
        assert sess.logged_out_detected is True
        assert "acc_1" in closed_accs
        assert new_cfg["acc_1"]["port"] not in open_ports


def test_finished_script_syncs_into_outline_and_kho_clusters_and_enforces_1_per_channel(isolated_writer_env):
    """Kiểm định V2.7.0 toàn luồng Dàn Ý (>30% Cụm / <=30% Chờ nhóm) -> Viết KB xong đồng bộ 2 folder cụm & khóa 1 KB/Cụm/Kênh trên cả 2 kênh."""
    app, c, tmp_path = isolated_writer_env
    from shared.shared_license import generate_license_key, get_machine_hwids
    from channels.nhat_drama.backend.cluster_classifier import (
        _pair_key as jp_pair_key,
        sync_script_bundle_to_outline_folder as jp_sync_bundle,
    )
    from channels.padre_mx.backend.cluster_classifier import (
        _pair_key as mx_pair_key,
        sync_script_bundle_to_outline_folder as mx_sync_bundle,
    )

    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert c.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    for ck, pair_fn, sync_fn, ext_assets in (
        ("nhat_drama", jp_pair_key, jp_sync_bundle, False),
        ("padre_mx", mx_pair_key, mx_sync_bundle, True),
    ):
        ctx = app.state.contexts[ck]
        cs = ctx["cluster_service"]
        adas = ctx["adas_engine"]
        hdr = {"X-Studio-Channel": ck}

        # 1) Tạo 1 bài cũ <=30% (`OLD_LOW`) + 3 dàn ý mới (`OL_A`, `OL_B`, `OL_LOW`)
        old_dir = cs.projects_dir / "OLD_LOW"
        old_dir.mkdir(parents=True, exist_ok=True)
        old_txt = f"Unique baseline story for {ck} before forming any cluster. " * 90
        (old_dir / "script_clean.txt").write_text(old_txt, encoding="utf-8")
        (old_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").write_text("OLD TITLE\nSEO", encoding="utf-8")
        if ext_assets:
            (old_dir / "THUMBNAIL-NENXANH.png").write_bytes(b"\x89PNG\r\n\x1a\nOLD")
        old_sha = hashlib.sha256(old_txt.encode("utf-8")).hexdigest()
        (old_dir / "dau_van_tay_noi_dung.json").write_text(
            json.dumps({"sha256": old_sha, "noi_dung": {f"D{i}": f"OLD_{i}" for i in range(1, 11)}}),
            encoding="utf-8",
        )
        ideas = [
            {
                "ma_id": "OLD_LOW",
                "locked_title": f"Old clean {ck}",
                "has_outline": True,
                "has_script": True,
                "has_seo": True,
                "has_green": ext_assets,
            }
        ]

        ol_shas = {"OLD_LOW": old_sha}
        for mid, ol_txt in (
            ("OL_A", f"Cluster plot sibling A for {ck} inherited secret property betrayal."),
            ("OL_B", f"Cluster plot sibling B for {ck} inherited secret property betrayal."),
            ("OL_LOW", f"Completely unrelated coastal fisherman story for {ck}."),
        ):
            pdir = cs.projects_dir / mid
            pdir.mkdir(parents=True, exist_ok=True)
            full_ol = (ol_txt + " ") * 40
            (pdir / "step3_architecture.txt").write_text(full_ol, encoding="utf-8")
            sha = hashlib.sha256(full_ol.encode("utf-8")).hexdigest()
            ol_shas[mid] = sha
            (pdir / "dau_van_tay_dan_y.json").write_text(
                json.dumps({"sha256": sha, "noi_dung": {f"D{i}": mid for i in range(1, 11)}}),
                encoding="utf-8",
            )
            info = {"ma_id": mid, "locked_title": f"Title {mid}", "has_outline": True, "has_script": False, "has_seo": False}
            (pdir / "idea_info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
            ideas.append(info)
        adas.save_ideas_list(ideas)

        # Kiểm định Check Dàn Ý ở ngưỡng 30%: `OL_A` và `OL_B` trùng 62% (>30%) -> CUM_001; `OL_LOW` trùng 12% (<=30%) -> 01_DAN_Y_DAT
        pairs = {}
        mids_all = ["OLD_LOW", "OL_A", "OL_B", "OL_LOW"]
        for i, a in enumerate(mids_all):
            for b in mids_all[i + 1 :]:
                pct = 62.0 if {a, b} == {"OL_A", "OL_B"} else 12.0
                pairs[pair_fn(ol_shas[a], ol_shas[b])] = {"pct": pct, "provider": "9router"}
        cs.save_outline_cache(pairs)
        ol_rep = cs.run_check_outlines_sync(cluster_threshold=30.0, reclassify_only=True)
        assert ol_rep["so_cum_trung"] == 1
        assert ol_rep["so_dan_y_dat"] == 2  # OL_LOW (<=30%) + đại diện giữ của CUM_001 (OL_A)

        # Kiểm tra đã tạo folder Cụm >30% trong DAN_Y_CHIA_FOLDER & lưu `outline_cluster_id` lên JSON
        split_root = cs.get_classify_output_dir() / "DAN_Y_CHIA_FOLDER"
        cum_dirs = list((split_root / "02_DAN_Y_TRUNG_TREN_30").glob("CUM_*"))
        assert len(cum_dirs) == 1
        assert (cum_dirs[0] / "OL_A").is_dir() and (cum_dirs[0] / "OL_B").is_dir()

        # 2) Giả lập viết xong KB cho `OL_A`, `OL_B`, `OL_LOW` & gọi sync_script_bundle_to_outline_folder
        # Folder `DAN_Y_CHIA_FOLDER/02_DAN_Y_TRUNG_TREN_30/CUM_.../OL_A` KHÔNG ĐƯỢC BỊ XÓA và đồng thời đồng bộ vào `KHO_PHAN_LOAI/03_CUM_TRUNG_TREN_30/CUM_.../`!
        saved_map = {it["ma_id"]: it for it in adas.load_saved_ideas()}
        for mid in ("OL_A", "OL_B", "OL_LOW"):
            pdir = cs.projects_dir / mid
            sc_txt = f"Full completed story for {mid} in {ck}. " * 100
            (pdir / "script_clean.txt").write_text(sc_txt, encoding="utf-8")
            (pdir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").write_text(f"SEO {mid}\nDESC", encoding="utf-8")
            if ext_assets:
                (pdir / "THUMBNAIL-NENXANH.png").write_bytes(b"\x89PNG\r\n\x1a\n" + mid.encode("ascii"))
            info_now = json.loads((pdir / "idea_info.json").read_text(encoding="utf-8-sig"))
            info_now["has_script"] = True
            info_now["has_seo"] = True
            info_now["has_green"] = ext_assets
            (pdir / "idea_info.json").write_text(json.dumps(info_now, ensure_ascii=False), encoding="utf-8")
            adas._update_idea_record(mid, has_script=True, has_seo=True, has_green=ext_assets, approved_for_script=True)
            ol_cid = str((saved_map.get(mid) or {}).get("outline_cluster_id") or info_now.get("outline_cluster_id") or "")
            sync_fn(
                cs.get_classify_output_dir(),
                mid,
                pdir,
                outline_cluster_id=ol_cid,
            )

        # Kiểm chứng folder cụm vẫn giữ nguyên cả ở DAN_Y_CHIA_FOLDER lẫn KHO_PHAN_LOAI
        assert (cum_dirs[0] / "OL_A" / "script_clean.txt").is_file()
        assert (cum_dirs[0] / "OL_B" / "script_clean.txt").is_file()
        kho_cum_dirs = list((cs.get_classify_output_dir() / "03_CUM_TRUNG_TREN_30").glob("CUM_*"))
        assert len(kho_cum_dirs) == 1
        assert (kho_cum_dirs[0] / "OL_A" / "script_clean.txt").is_file()
        assert (kho_cum_dirs[0] / "OL_B" / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").is_file()
        if ext_assets:
            assert (kho_cum_dirs[0] / "OL_A" / "THUMBNAIL-NENXANH.png").is_file()

        # 3) Thử phân bổ sang 2 kênh khi CHƯA chạy lại Check Trùng Kho -> tự nhận Cụm từ Dàn Ý!
        # `OL_A` và `OL_B` (Cụm > 30%) -> `1 bài/kênh` (Kênh 1 & Kênh 2); `OLD_LOW` & `OL_LOW` (<=30%) -> `Kho Chờ Nhóm` KHÔNG phát!
        ch1 = tmp_path / f"{ck}_DIST_1"
        ch2 = tmp_path / f"{ck}_DIST_2"
        assert c.post(
            "/api/distribution/config",
            headers=hdr,
            json={
                "channels": [
                    {"target_id": f"{ck}_1", "name": f"Kênh 1 {ck}", "output_dir": str(ch1), "active": True, "order": 1},
                    {"target_id": f"{ck}_2", "name": f"Kênh 2 {ck}", "output_dir": str(ch2), "active": True, "order": 2},
                ]
            },
        ).status_code == 200

        r_exec = c.post(
            "/api/distribution/execute",
            headers=hdr,
            json={"source_mode": "all_classified", "pick_strategy": "split_all", "only_unassigned": True, "copy_to_folders": True},
        )
        assert r_exec.status_code == 200
        res = r_exec.json()
        assert res["executed_count"] == 2
        assert res["skipped_under_30_count"] == 2
        assert set(res["skipped_under_30_ids"]) == {"OLD_LOW", "OL_LOW"}
        assigned_pair = {x["ma_id"]: x["target_id"] for x in res["plan"]}
        assert set(assigned_pair.keys()) == {"OL_A", "OL_B"}
        assert assigned_pair["OL_A"] != assigned_pair["OL_B"]

        # 4) Khi `OLD_LOW` (trước đây <=30%) ghép nhóm >30% với một dàn ý mới `OL_C` viết xong KB:
        #    cả nhóm hợp thành Cụm -> lúc thêm `Kênh 3`, `OLD_LOW` thoát Kho Chờ Nhóm để chia vào Kênh khác (mà nếu nối với CUM_001 -> chỉ vào Kênh 3!)
        ol_c_dir = cs.projects_dir / "OL_C"
        ol_c_dir.mkdir(parents=True, exist_ok=True)
        (ol_c_dir / "script_clean.txt").write_text("Full story OL_C. " * 90, encoding="utf-8")
        (ol_c_dir / "idea_info.json").write_text(
            json.dumps({"ma_id": "OL_C", "locked_title": "Title OL_C", "has_outline": True, "has_script": True, "outline_cluster_id": cum_dirs[0].name}),
            encoding="utf-8",
        )
        # Gộp thêm `OL_C` vào `clusters_summary` trên `outline_report_path` (đồng cụm CUM_001 với OL_A, OL_B)
        cur_rep = cs.get_latest_outline_report()
        cur_rep["clusters_summary"][0]["members"] = ["OL_A", "OL_B", "OL_C"]
        cur_rep["clusters_summary"][0]["count"] = 3
        cs.outline_report_path.write_text(json.dumps(cur_rep, ensure_ascii=False), encoding="utf-8")

        # Trên vẫn chỉ có 2 kênh (`ch1`, `ch2`) -> `OL_C` KHÔNG ĐƯỢC phát cho `ch1` hay `ch2` vì cả 2 kênh đều đã có 1 bài của Cụm đó!
        r_prev_2ch = c.post(
            "/api/distribution/preview",
            headers=hdr,
            json={"source_mode": "all_classified", "pick_strategy": "split_all", "only_unassigned": True},
        )
        assert r_prev_2ch.json()["planned_count"] == 0
        assert r_prev_2ch.json()["skipped_cluster_cap_count"] == 1
        assert r_prev_2ch.json()["held_cluster_ids"] == ["OL_C"]

        # Thêm `Kênh 3` -> `OL_C` lập tức phân bổ riêng sang `Kênh 3`!
        ch3 = tmp_path / f"{ck}_DIST_3"
        assert c.post(
            "/api/distribution/config",
            headers=hdr,
            json={
                "channels": [
                    {"target_id": f"{ck}_1", "name": f"Kênh 1 {ck}", "output_dir": str(ch1), "active": True, "order": 1},
                    {"target_id": f"{ck}_2", "name": f"Kênh 2 {ck}", "output_dir": str(ch2), "active": True, "order": 2},
                    {"target_id": f"{ck}_3", "name": f"Kênh 3 {ck}", "output_dir": str(ch3), "active": True, "order": 3},
                ]
            },
        ).status_code == 200
        r_exec_3ch = c.post(
            "/api/distribution/execute",
            headers=hdr,
            json={"source_mode": "all_classified", "pick_strategy": "split_all", "only_unassigned": True, "copy_to_folders": True},
        )
        assert r_exec_3ch.status_code == 200
        assert r_exec_3ch.json()["executed_count"] == 1
        assert r_exec_3ch.json()["plan"][0]["ma_id"] == "OL_C"
        assert r_exec_3ch.json()["plan"][0]["target_id"] == f"{ck}_3"

        # 5) Khi `OLD_LOW` (trước đây <=30%) có thêm bài mới `OL_D` tạo thành nhóm riêng `CUM_002` (>30%):
        #    Cả `OLD_LOW` và `OL_D` lập tức thoát Kho Chờ Nhóm -> phân bổ tối đa 1 bài/kênh; `OL_LOW` vẫn ở Kho Chờ Nhóm!
        ol_d_dir = cs.projects_dir / "OL_D"
        ol_d_dir.mkdir(parents=True, exist_ok=True)
        (ol_d_dir / "script_clean.txt").write_text("Full story OL_D matching OLD_LOW. " * 90, encoding="utf-8")
        (ol_d_dir / "idea_info.json").write_text(
            json.dumps({"ma_id": "OL_D", "locked_title": "Title OL_D", "has_outline": True, "has_script": True, "outline_cluster_id": "CUM_002_OLD_LOW_2BAI"}),
            encoding="utf-8",
        )
        cur_rep["clusters_summary"].append(
            {
                "cluster_name": "CUM_002_OLD_LOW_2BAI",
                "count": 2,
                "members": ["OLD_LOW", "OL_D"],
                "refs": ["OLD_LOW"],
                "keep_id": "OL_D",
                "anchor": "OLD_LOW",
                "max_pct": 58.0,
            }
        )
        cs.outline_report_path.write_text(json.dumps(cur_rep, ensure_ascii=False), encoding="utf-8")
        r_exec_c2 = c.post(
            "/api/distribution/execute",
            headers=hdr,
            json={"source_mode": "all_classified", "pick_strategy": "split_all", "only_unassigned": True, "copy_to_folders": True},
        )
        assert r_exec_c2.status_code == 200
        res_c2 = r_exec_c2.json()
        assert res_c2["executed_count"] == 2
        assert {x["ma_id"] for x in res_c2["plan"]} == {"OLD_LOW", "OL_D"}
        assert len({x["target_id"] for x in res_c2["plan"]}) == 2
        assert res_c2["skipped_under_30_ids"] == ["OL_LOW"]


def test_dead_account_project_health_check_and_no_cross_account_url_leak(isolated_writer_env, monkeypatch):
    """
    Kiểm định toàn diện V2.7.1 cho cả Nhật Drama & PADRE MX:
    1. Cấm 100% gắn link Project cũ (`g-p-OLD`) của Nick đã Out/chết sang Nick mới (`__init__` & `switch_to_another_account`).
    2. API `/api/projects/list`, `/api/adas/ideas`, `/api/projects/check-health` (gồm verify_urls), `/api/projects/cleanup-dead` phân biệt chính xác Nick/Project nào còn sống, cái nào Out/404 và gỡ sạch link chết giữ nguyên Dàn ý.
    3. Khi viết tiếp KB cho Dàn ý có sẵn đang trỏ tới Nick đã Out -> tự động gỡ Project chết, chọn Nick sống, tạo Project mới và hoàn thành KB không bao giờ mở link cũ trên nick mới.
    """
    app, c, tmp_path = isolated_writer_env
    from shared import shared_chatgpt_profiles as scp
    from shared.shared_license import generate_license_key, get_machine_hwids
    from channels.nhat_drama.backend import chatgpt_web_client as jp_cgw
    from channels.nhat_drama.backend import adas_script_engine as jp_eng_mod
    from channels.padre_mx.backend import chatgpt_web_client as mx_cgw
    from channels.padre_mx.backend import adas_script_engine as mx_eng_mod

    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert c.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    # Thiết lập profile shared thật trong `tmp_path/SHARED_PROFILES` (`acc_1` ĐÃ OUT, `acc_2` CÒN SỐNG, `acc_3` CÒN SỐNG)
    shared_root = tmp_path / "SHARED_PROFILES"
    monkeypatch.setenv("STUDIO_SHARED_CHATGPT_DIR", str(shared_root))
    for cg_mod in (jp_cgw, mx_cgw):
        fresh_cfg = scp.build_shared_chatgpt_accounts_config()
        monkeypatch.setattr(cg_mod, "ACCOUNTS_CONFIG", fresh_cfg)
        monkeypatch.setattr(cg_mod, "check_all_web_accounts_status", lambda force_refresh=False, auto_close_logged_out=True, _cfg=fresh_cfg: {
            "accounts": {
                aid: {
                    "acc_id": aid,
                    "browser_open": (aid == "acc_2"),
                    "logged_in": (aid in ("acc_2", "acc_3")),
                    "status_note": "Đã đăng xuất" if aid == "acc_1" else "Đang đăng nhập",
                }
                for aid in _cfg
            }
        })
    p_acc1 = Path(scp.build_shared_chatgpt_accounts_config()["acc_1"]["profile_dir"])
    p_acc2 = Path(scp.build_shared_chatgpt_accounts_config()["acc_2"]["profile_dir"])
    p_acc3 = Path(scp.build_shared_chatgpt_accounts_config()["acc_3"]["profile_dir"])
    scp.write_profile_saved_login_state(str(p_acc1), logged_in=False, reason="Session expired")
    scp.write_profile_saved_login_state(str(p_acc2), logged_in=True, user_email="alive2@test.com")
    scp.write_profile_saved_login_state(str(p_acc3), logged_in=True, user_email="alive3@test.com")

    # 1) Khóa cứng không rò link Project cũ sang Nick mới trên CẢ 2 client
    for cg_mod in (jp_cgw, mx_cgw):
        # 1a) acc_1 cooldown/out -> select_best trả acc_2 -> cg_project_url BẮT BUỘC phải là None!
        monkeypatch.setattr(
            cg_mod,
            "select_best_available_account",
            lambda preferred_acc_id=None, project_id="", exclude_accs=None: "acc_2",
        )
        s1 = cg_mod.ChatGPTWebSession(
            project_id="LEAK_CHK",
            acc_id="acc_1",
            cg_project_url="https://chatgpt.com/g/g-p-deadold111/project",
        )
        assert s1.acc_id == "acc_2"
        assert s1.cg_project_url is None
        assert s1.project_invalidated_from_account == "acc_1"

        # 1b) Đang chạy acc_1 với Project g-p-deadold222 rồi switch_to_another_account sang acc_2 -> cũng XÓA URL cũ!
        monkeypatch.setattr(
            cg_mod,
            "select_best_available_account",
            lambda preferred_acc_id=None, project_id="", exclude_accs=None: (
                "acc_2" if (exclude_accs and "acc_1" in exclude_accs) else (preferred_acc_id or "acc_1")
            ),
        )
        s2 = cg_mod.ChatGPTWebSession(
            project_id="SWITCH_CHK",
            acc_id="acc_1",
            cg_project_url="https://chatgpt.com/g/g-p-deadold222/project",
        )
        assert s2.acc_id == "acc_1" and s2.cg_project_url == "https://chatgpt.com/g/g-p-deadold222/project"
        monkeypatch.setattr(s2, "close_session_tab", lambda keep_open=False: True)
        monkeypatch.setattr(s2, "open_session_tab", lambda force_new_chat=True: True)
        assert s2.switch_to_another_account() is True
        assert s2.acc_id == "acc_2"
        assert s2.cg_project_url is None
        assert s2.old_dead_project_url == "https://chatgpt.com/g/g-p-deadold222/project"

        # Trả `select_best_available_account` về trả `acc_2` (vì acc_1 đang Out!) cho bước E2E tiếp theo
        monkeypatch.setattr(
            cg_mod,
            "select_best_available_account",
            lambda preferred_acc_id=None, project_id="", exclude_accs=None: "acc_3" if (exclude_accs and "acc_2" in exclude_accs) else "acc_2",
        )
    monkeypatch.setattr(
        jp_eng_mod,
        "select_best_available_account",
        lambda preferred_acc_id=None, project_id="", exclude_accs=None: "acc_3" if (exclude_accs and "acc_2" in exclude_accs) else "acc_2",
    )

    # 2) Kiểm tra API Check Health + Cleanup + Chạy tiếp KB không dùng lại link chết cho CẢ 2 kênh
    for ck, cg_mod, eng_mod, is_mx in (
        ("nhat_drama", jp_cgw, jp_eng_mod, False),
        ("padre_mx", mx_cgw, mx_eng_mod, True),
    ):
        hdr = {"X-Studio-Channel": ck}
        ctx = app.state.contexts[ck]
        adas = ctx["adas_engine"]
        pm = adas.cg_project_manager
        if is_mx:
            pm.save_workflow_config({"auto_extract_d1_d10_web": False, "run_qa_step5": False, "generate_green_only_on_write": False})
        else:
            adas.save_project_workflow_config({"auto_extract_d1_d10_web": False, "skip_step2_in_project_mode": True, "skip_step5_in_project_mode": True})
            adas.skip_thumbnail_generation = True

        # Đăng ký 3 Project: 1 thuộc acc_1 (OUT), 1 thuộc acc_2 (SỐNG), 1 thuộc acc_2 nhưng link 404 khi check sâu
        p_dead_url = "https://chatgpt.com/g/g-p-acc1dead999/project"
        p_live_url = "https://chatgpt.com/g/g-p-acc2live888/project"
        p_404_url = "https://chatgpt.com/g/g-p-acc2gone404/project"
        if is_mx:
            pm.register_manual_project("acc_1", p_dead_url, name="Proj_Acc1_Dead", tab_index=0)
            pm.register_manual_project("acc_2", p_live_url, name="Proj_Acc2_Live", tab_index=0)
            pm.register_manual_project("acc_2", p_404_url, name="Proj_Acc2_404", tab_index=1)
        else:
            pm.register_project("acc_1", p_dead_url, name="Proj_Acc1_Dead", tab_slot=0)
            pm.register_project("acc_2", p_live_url, name="Proj_Acc2_Live", tab_slot=0)
            pm.register_project("acc_2", p_404_url, name="Proj_Acc2_404", tab_slot=1)

        ideas = []
        for mid, bacc, bpid, burl, pname in (
            ("DY_DEAD", "acc_1", "g-p-acc1dead999", p_dead_url, "Proj_Acc1_Dead"),
            ("DY_LIVE", "acc_2", "g-p-acc2live888", p_live_url, "Proj_Acc2_Live"),
            ("DY_404", "acc_2", "g-p-acc2gone404", p_404_url, "Proj_Acc2_404"),
        ):
            pdir = adas.projects_dir / mid
            pdir.mkdir(parents=True, exist_ok=True)
            ol_body = ("Cốt truyện dàn ý chuẩn sẵn sàng viết tiếp KB. " if not is_mx else "[PART 1] CANON_TABLE\nEsquema listo. ") * 25
            (pdir / "step3_architecture.txt").write_text(ol_body, encoding="utf-8")
            (pdir / "title_handoff_22_fields.txt").write_text(f"LOCKED_TITLE: {mid}\n", encoding="utf-8")
            rec = {
                "ma_id": mid,
                "locked_title": f"Title {mid}",
                "title_engine_story_id": f"TE-{mid}",
                "has_outline": True,
                "has_script": False,
                "approved_for_script": True,
                "bound_acc_id": bacc,
                "bound_cg_project_id": bpid,
                "bound_cg_project_url": burl,
                "bound_project_name": pname,
                "bound_tab_slot": 0,
                "bound_tab_index": 0,
            }
            (pdir / "idea_info.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            ideas.append(rec)
        adas.save_ideas_list(ideas)

        # Kiểm API /api/adas/ideas & /api/projects/list phát hiện ngay DY_DEAD có bound_project_health == DEAD_ACCOUNT
        r_ideas = c.get("/api/adas/ideas", headers=hdr)
        assert r_ideas.status_code == 200
        by_mid = {x["ma_id"]: x for x in r_ideas.json()["ideas"]}
        assert by_mid["DY_DEAD"]["bound_project_health"] == "DEAD_ACCOUNT"
        assert by_mid["DY_DEAD"]["bound_project_usable"] is False
        assert by_mid["DY_LIVE"]["bound_project_health"] == "OK"
        assert by_mid["DY_LIVE"]["bound_project_usable"] is True

        r_plist = c.get("/api/projects/list", headers=hdr)
        assert r_plist.status_code == 200
        assert r_plist.json()["dead_bound_count"] == 1
        assert r_plist.json()["alive_bound_ideas"] == 2

        # Check Health sâu link 404 qua POST /api/projects/check-health (verify_urls=True)
        seen_init_sessions = []

        class _FakeSessionCheckAndWrite:
            def __init__(self, project_id="", acc_id=None, exclude_accs=None, cg_project_url=None, **kw):
                self.project_id = project_id
                self.excluded_accs = set(exclude_accs or set())
                self.acc_id = "acc_2" if acc_id in ("acc_1", None, "") else acc_id
                self.cfg = {"label": f"Mock-{self.acc_id}", "port": 9223}
                self.port = 9223
                self.ws_url = "ws://mock"
                self.logged_out_detected = False
                self.project_inaccessible_detected = False
                self.cg_project_url = None if (cg_project_url and acc_id == "acc_1" and self.acc_id != "acc_1") else cg_project_url
                seen_init_sessions.append((project_id, self.acc_id, self.cg_project_url, cg_project_url))

            def set_project_url(self, u, owner_acc=None):
                self.cg_project_url = u

            def open_session_tab(self, *a, **k):
                # Chắc chắn không bao giờ mở link của acc_1 trên nick mới
                assert self.cg_project_url != p_dead_url
                return True

            def close_session_tab(self, keep_open=False):
                return True

            def start_fresh_chat(self, *a, **k):
                return True

            def check_project_url_accessible(self, url=None, navigate_first=True):
                u = str(url or self.cg_project_url or "")
                if "acc2gone404" in u:
                    return {"accessible": False, "auth_expired": False, "not_found": True, "reason": "PROJECT_INACCESSIBLE"}
                return {"accessible": True, "auth_expired": False, "not_found": False, "reason": "OK"}

            def create_project_only_on_chatgpt(self, project_name="NewProj", should_stop_cb=None):
                new_pid = f"g-p-{ck[:2]}new333"
                return {
                    "cg_project_id": new_pid,
                    "project_url": f"https://chatgpt.com/g/{new_pid}/project",
                    "name": project_name,
                    "memory_mode": "project-only",
                }

            def send_prompt_and_wait(self, prompt, **kw):
                assert self.cg_project_url != p_dead_url
                lbl = str(kw.get("step_label") or "")
                if is_mx:
                    if lbl.startswith("STAGE_A"):
                        return "[PART 1]\n" + ("Texto es-MX parte uno. " * 1100) + "\n[PART 2]\n" + ("Texto es-MX parte dos. " * 1200)
                    if lbl.startswith("STAGE_B"):
                        return "[PART 3]\n" + ("Parte tres. " * 1000) + "\n[PART 4]\n" + ("Parte cuatro. " * 1000) + "\n[PART 5]\n" + ("Parte cinco. " * 1000)
                    if lbl.startswith("STAGE_C"):
                        return "[PART 6]\n" + ("Parte seis. " * 1000) + "\n[PART 7]\n" + ("Parte siete. " * 1000)
                    return "TITULO: Recuperado\nDESCRIPCION: SEO completo " + ("detalle " * 40)
                if "PART_A" in lbl or "PART_B" in lbl or "PART_C" in lbl:
                    return "老後の喫茶店で働く元職人の物語。" * 900
                return "TITLE: Test\nDESCRIPTION: SEO JP " + ("詳細" * 120)

        monkeypatch.setattr(cg_mod, "ChatGPTWebSession", _FakeSessionCheckAndWrite)
        if not is_mx:
            monkeypatch.setattr(jp_eng_mod, "ChatGPTWebSession", _FakeSessionCheckAndWrite)
        else:
            monkeypatch.setattr(mx_eng_mod.cgweb, "ChatGPTWebSession", _FakeSessionCheckAndWrite)

        r_hc = c.post("/api/projects/check-health", headers=hdr, json={"verify_urls": True, "auto_clean": False})
        assert r_hc.status_code == 200
        hc_sum = r_hc.json()["summary"]
        assert hc_sum["dead_bound_count"] == 2  # DY_DEAD (Nick Out) + DY_404 (Link 404)
        assert hc_sum["alive_bound_ideas"] == 1  # DY_LIVE
        assert {d["ma_id"] for d in hc_sum["dead_bound_ideas"]} == {"DY_DEAD", "DY_404"}

        # Dọn riêng mã `DY_404` -> giữ nguyên file Dàn ý
        r_cln1 = c.post("/api/projects/cleanup-dead", headers=hdr, json={"ma_ids": ["DY_404"]})
        assert r_cln1.status_code == 200 and r_cln1.json()["cleaned_count"] == 1
        assert (adas.projects_dir / "DY_404" / "step3_architecture.txt").is_file()
        assert r_cln1.json()["summary"]["dead_bound_count"] == 1  # Còn DY_DEAD chưa dọn thủ công để test auto-recover lúc viết KB!

        # 3) KHÔNG cần user bấm gỡ thủ công cho `DY_DEAD` -> bấm Viết KB trực tiếp từ Dàn Ý có sẵn!
        # Hệ thống phải TỰ phát hiện acc_1 đã Out -> GỠ link p_dead_url -> tạo Project MỚI trên acc_2 -> viết xong KB!
        seen_init_sessions.clear()
        if is_mx:
            # Cho phép test pass qua scene check khi Stage B dùng nội dung ngắn gọn bằng mock verify/min chars nếu cần; hoặc kiểm tra trực tiếp binding trước/sau
            res_run = adas.run_single_project("DY_DEAD", only_outline=False, run_qa_override=False, generate_green_override=False)
            assert res_run["ma_id"] == "DY_DEAD"
        else:
            res_run = adas.run_single_idea_pipeline_sync(
                "DY_DEAD",
                only_outline=False,
                auto_produce_video=False,
                defer_video_handoff=True,
            )
            assert res_run.get("script_path") or (adas.projects_dir / "DY_DEAD" / "script_clean.txt").is_file()

        # Xác nhận 100% KHÔNG mở p_dead_url trên bất kỳ session nào và đã gán sang Project MỚI trên acc_2!
        assert all(u != p_dead_url for (_pid, _acc, u, _raw) in seen_init_sessions)
        updated_dead_row = next(x for x in adas.load_saved_ideas() if x["ma_id"] == "DY_DEAD")
        assert updated_dead_row["bound_acc_id"] in ("acc_2", "acc_3")
        assert updated_dead_row["bound_cg_project_id"] != "g-p-acc1dead999"
        assert (adas.projects_dir / "DY_DEAD" / "script_clean.txt").is_file()


def test_same_slot_email_switch_isolates_projects_and_title_engine_both_channels(
    isolated_writer_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Kiểm chứng kịch bản người dùng đăng xuất Email A và đăng nhập Email B vào CÙNG slot Chrome `acc_1` ở CẢ 2 kênh:
    1. Hệ thống tự nhận ra `nick_a@gmail.com -> nick_b@gmail.com`, tự xóa cooldown cũ trên `acc_1`.
    2. Toàn bộ Project & Dàn ý cũ thuộc `nick_a@gmail.com` bị khóa trạng thái `IDENTITY_CHANGED` (`usable=False`),
       TUYỆT ĐỐI không tái sử dụng hay mở nhầm URL Project cũ trên `nick_b@gmail.com`.
    3. Bài mới hoặc Dàn ý cũ chạy lại trên `acc_1` dưới `nick_b@gmail.com` tự tạo Project mới riêng cho Email B.
    4. Tìm Tiêu Đề (`shared_title_project_sync`) trên cùng `acc_1` cũng tự tách URL cũ của Email A,
       tạo Project Tìm Tiêu Đề mới cho Email B và tự động nạp lại `BANG_TIEU_DE_DA_LUU.txt`.
    """
    from shared import shared_chatgpt_profiles as scp
    from shared import shared_title_project_sync as stps
    from shared.shared_license import generate_license_key, get_machine_hwids
    from channels.nhat_drama.backend import chatgpt_web_client as jp_cgw
    from channels.padre_mx.backend import chatgpt_web_client as mx_cgw
    from channels.nhat_drama.backend import adas_script_engine as jp_eng_mod
    from channels.padre_mx.backend import adas_script_engine as mx_eng_mod

    app, c, tmp_path = isolated_writer_env
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert c.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    for ch, cgw in (("nhat_drama", jp_cgw), ("padre_mx", mx_cgw)):
        hdr = {"X-Studio-Channel": ch}
        ctx = app.state.contexts[ch]
        adas = ctx["adas_engine"]
        pm = adas.cg_project_manager
        title_svc = ctx["title_engine"]
        is_mx = (ch == "padre_mx")

        sub_prof = tmp_path / f"_TEST_IDENT_{ch}"
        monkeypatch.setenv("STUDIO_SHARED_CHATGPT_DIR", str(sub_prof))
        new_cfg = scp.build_shared_chatgpt_accounts_config()
        monkeypatch.setattr(cgw, "ACCOUNTS_CONFIG", new_cfg)
        cgw._STATUS_CACHE["data"] = None
        cgw._STATUS_CACHE["ts"] = 0.0
        cgw._LAST_VERIFIED_LOGIN_BY_PORT.clear()
        cgw.clear_account_cooldown()

        # Bước 1: Nick acc_1 đang đăng nhập `nick_a@gmail.com` và có 1 Project OPEN `< 10` bài (`g-p-emaila1`) + 1 Title Project
        p1_dir = Path(new_cfg["acc_1"]["profile_dir"])
        scp.write_profile_saved_login_state(
            str(p1_dir),
            logged_in=True,
            user_email="nick_a@gmail.com",
            user_id="user-A-001",
            plan_type="plus",
        )
        old_proj_url = "https://chatgpt.com/g/g-p-emaila1/project"
        old_title_url = "https://chatgpt.com/g/g-p-titlea1/project"

        if is_mx:
            pm.register_manual_project("acc_1", old_proj_url, name="MX_NickA_P01", tab_index=0)
            b_init = {
                "acc_id": "acc_1",
                "cg_project_id": "g-p-emaila1",
                "cg_project_url": old_proj_url,
                "project_name": "MX_NickA_P01",
                "tab_index": 0,
                "owner_email": "nick_a@gmail.com",
                "owner_user_id": "user-A-001",
                "owner_identity": "nick_a@gmail.com",
            }
            pm._state.setdefault("item_bindings", {})["ID_A1"] = b_init
            pm._save_registry_locked()
        else:
            pm.register_project("acc_1", old_proj_url, name="JP_NickA_P01", tab_slot=0)
            pm.bind_idea_to_project("ID_A1", "g-p-emaila1", acc_id="acc_1")

        # Lưu 1 dàn ý `ID_A1` gắn Project của Email A + 1 bài mới `ID_B1` chưa gắn Project
        for mid in ("ID_A1", "ID_B1"):
            d = adas.projects_dir / mid
            d.mkdir(parents=True, exist_ok=True)
            ol = (
                "[PART 1] CANON_TABLE PAYOFF_LEDGER RETENTION_LEDGER\n" + ("Esquema del padre carpintero. " * 25)
                if is_mx
                else ("STORY BIBLE SCENE LOGIC LEDGER APPROVED_FOR_DRAFTING\n" + ("老職人の定年後の再会物語。" * 35))
            )
            (d / "step3_architecture.txt").write_text(ol, encoding="utf-8")
        adas.save_ideas_list([
            {
                "ma_id": "ID_A1",
                "locked_title": "Bai cu cua Email A",
                "title_es" if is_mx else "title_ja": "Bai cu cua Email A",
                "has_outline": True,
                "approved_for_script": True,
                "bound_acc_id": "acc_1",
                "bound_cg_project_id": "g-p-emaila1",
                "bound_cg_project_url": old_proj_url,
                "bound_project_name": "NickA_P01",
                "bound_owner_email": "nick_a@gmail.com",
                "bound_owner_user_id": "user-A-001",
                "bound_owner_identity": "nick_a@gmail.com",
            },
            {
                "ma_id": "ID_B1",
                "locked_title": "Bai moi tren Email B",
                "title_es" if is_mx else "title_ja": "Bai moi tren Email B",
                "has_outline": True,
                "approved_for_script": True,
            },
        ])
        pm.save_workflow_config({"use_project_only_workflow": True, "tabs_per_account": 3, "max_items_per_cg_project": 10})

        # Lưu thêm Title Engine Project đã đồng bộ của Email A trên `acc_1` + 1 tiêu đề trong Kho để auto-upload
        t_cfg = stps.bind_project_url_to_account(
            title_svc.get_config(),
            "acc_1",
            old_title_url,
            owner_email="nick_a@gmail.com",
            owner_user_id="user-A-001",
            owner_identity="nick_a@gmail.com",
        )
        t_cfg = stps.record_project_synced(t_cfg, old_title_url, "acc_1", count=1, sha256="abc", method="project_files")
        title_svc.save_config(t_cfg)
        if hasattr(title_svc, "import_titles_from_text"):
            title_svc.import_titles_from_text("Tieu de luu tu may cho Nick moi", source_label="TEST_ARCHIVE")

        # Giả lập `nick_a@gmail.com` trên `acc_1` bị cooldown trước khi user đổi Email
        cgw.mark_account_rate_limited("acc_1", reason="Rate limit cua Email A", cooldown_sec=1800)
        assert cgw.is_account_in_cooldown("acc_1")[0] is True

        # Bước 2: User đăng nhập `nick_b@gmail.com` vào CHÍNH Chrome slot `acc_1`!
        p1_port = new_cfg["acc_1"]["port"]
        monkeypatch.setattr(
            cgw,
            "_cdp_get_tabs",
            lambda port, timeout=1.2: (
                [{"id": "tab_b_1", "url": "https://chatgpt.com/", "webSocketDebuggerUrl": f"ws://127.0.0.1:{p1_port}/b"}]
                if int(port) == int(p1_port)
                else None
            ),
        )
        monkeypatch.setattr(
            cgw,
            "_cdp_eval_js",
            lambda ws, expr, await_promise=False, timeout=4.0: {
                "logged_in": True,
                "definitive": True,
                "user": "nick_b@gmail.com",
                "user_email": "nick_b@gmail.com",
                "user_id": "user-B-002",
                "account_id": "acct-B-002",
                "plan": "plus",
            },
        )
        monkeypatch.setattr(cgw, "_install_chatgpt_tab_protection_js", lambda *_a, **_kw: None)

        st_inspect = cgw._inspect_account_login_state("acc_1", force_verify=True)
        assert st_inspect["logged_in"] is True
        assert st_inspect["user_email"] == "nick_b@gmail.com"
        assert st_inspect["identity_key"] == "nick_b@gmail.com"
        assert st_inspect["identity_changed"] is True
        # Đổi sang Email mới phải tự xóa cooldown limit cũ của Email A!
        assert cgw.is_account_in_cooldown("acc_1")[0] is False
        assert scp.read_profile_saved_login_state(str(p1_dir)).get("user_email") == "nick_b@gmail.com"

        # Kiểm tra /api/projects/check-health phát hiện chính xác g-p-emaila1 & ID_A1 là IDENTITY_CHANGED!
        r_hc = c.post("/api/projects/check-health", headers=hdr, json={"verify_urls": False, "auto_clean": False})
        assert r_hc.status_code == 200
        hc_sum = r_hc.json()["summary"]
        assert hc_sum["dead_bound_count"] == 1
        assert hc_sum["dead_bound_ideas"][0]["ma_id"] == "ID_A1"
        assert hc_sum["dead_bound_ideas"][0]["health"] == "IDENTITY_CHANGED"

        # Bước 3: Chạy `ID_B1` (chưa gắn Project) và `ID_A1` (từng gắn Project của Email A) trên `acc_1` (`nick_b@gmail.com`):
        # Cả hai KHÔNG ĐƯỢC reuse `g-p-emaila1` và KHÔNG ĐƯỢC mở URL cũ!
        seen_urls = []
        created_seq = {"n": 0}
        title_uploads = []

        class _FakeEmailBSession:
            SUPPORTS_DONE_RE = True

            def __init__(self, project_id, acc_id=None, exclude_accs=None, cg_project_url=None, **kw):
                self.project_id = project_id
                self.acc_id = "acc_1"
                self.cfg = {"label": "Acc #1", "port": p1_port}
                self.port = p1_port
                self.cg_project_url = cg_project_url
                self.tab_id = "tab_b_1"
                self.ws_url = f"ws://127.0.0.1:{p1_port}/b"
                self.expected_owner_email = ""
                self.expected_owner_identity = ""
                if cg_project_url:
                    seen_urls.append(cg_project_url)

            def set_project_url(self, u, owner_acc=None, **kw):
                assert u != old_proj_url, "Không được mở lại Project của Email A trên Email B!"
                assert u != old_title_url, "Không được mở lại Title Project của Email A trên Email B!"
                self.cg_project_url = u
                if u:
                    seen_urls.append(u)

            def open_session_tab(self, **kw):
                return True

            def close_session_tab(self, keep_open=False):
                return True

            def start_fresh_chat(self, *a, **kw):
                return True

            def ensure_project_only(self, *a, **kw):
                return True

            def create_project_only_on_chatgpt(self, project_name, should_stop_cb=None):
                created_seq["n"] += 1
                pid = f"g-p-emailb-{ch[:2]}-{created_seq['n']}"
                url = f"https://chatgpt.com/g/{pid}/project"
                return {"cg_project_id": pid, "project_url": url, "name": project_name, "memory_mode": "project-only"}

            def ensure_project_only(self, *a, **kw):
                return True

            def upload_file_cdp(self, *a, **kw):
                return True

            def attach_file_to_project_sources(self, *a, **kw):
                return {"ok": True}

            def check_project_url_accessible(self, u, **kw):
                return {"accessible": True, "auth_expired": False, "not_found": False}

            def send_prompt_and_wait(self, prompt, **kw):
                assert self.cg_project_url != old_proj_url
                lbl = str(kw.get("step_label") or "")
                if is_mx:
                    if lbl.startswith("STAGE_A"):
                        return "[PART 1]\n" + ("Texto B1. " * 1100) + "\n[PART 2]\n" + ("Texto B2. " * 1200)
                    if lbl.startswith("STAGE_B"):
                        return "[PART 3]\n" + ("Texto B3. " * 1000) + "\n[PART 4]\n" + ("Texto B4. " * 1000) + "\n[PART 5]\n" + ("Texto B5. " * 1000)
                    if lbl.startswith("STAGE_C"):
                        return "[PART 6]\n" + ("Texto B6. " * 1000) + "\n[PART 7]\n" + ("Texto B7. " * 1000)
                    return "TITULO: Nuevo Email B\nDESCRIPCION: SEO completo " + ("detalle " * 40)
                if "PART_A" in lbl or "PART_B" in lbl or "PART_C" in lbl:
                    return "新しいメールアカウント用の脚本本文です。" * 900
                return "TITLE: Email B\nDESCRIPTION: SEO JP " + ("詳細" * 120)

        monkeypatch.setattr(cgw, "ChatGPTWebSession", _FakeEmailBSession)
        if is_mx:
            monkeypatch.setattr(mx_eng_mod.cgweb, "ChatGPTWebSession", _FakeEmailBSession)
        else:
            monkeypatch.setattr(jp_eng_mod, "ChatGPTWebSession", _FakeEmailBSession)

        for target_id in ("ID_B1", "ID_A1"):
            if is_mx:
                adas.run_single_project(target_id, only_outline=False, run_qa_override=False, generate_green_override=False)
            else:
                adas.run_single_idea_pipeline_sync(target_id, only_outline=False, auto_produce_video=False, defer_video_handoff=True)

        assert all(u != old_proj_url for u in seen_urls)
        rows_after = {x["ma_id"]: x for x in adas.load_saved_ideas()}
        for target_id in ("ID_B1", "ID_A1"):
            assert rows_after[target_id]["bound_acc_id"] == "acc_1"
            assert rows_after[target_id]["bound_cg_project_id"] != "g-p-emaila1"
            assert rows_after[target_id]["bound_owner_email"] == "nick_b@gmail.com"
            assert rows_after[target_id]["bound_owner_identity"] == "nick_b@gmail.com"

        # Bước 4: Kiểm tra Tìm Tiêu Đề trên cùng `acc_1` (`nick_b@gmail.com`) -> tự tạo Project mới + auto upload Bảng Tiêu Đề!
        monkeypatch.setattr(
            stps,
            "upload_file_to_project_or_seed_chat",
            lambda sess, fpath, purl, **kw: (title_uploads.append(purl) or {"ok": True, "method": "project_files"}),
        )
        t_res = title_svc.ensure_title_project(acc_id="acc_1")
        assert t_res["ok"] is True
        assert t_res["created"] is True
        assert t_res["project_url"] != old_title_url
        assert t_res["project_url"] in title_uploads
        t_cfg_after = title_svc.get_config()
        assert t_cfg_after["title_project_identities"]["acc_1"]["owner_email"] == "nick_b@gmail.com"
        assert t_cfg_after["title_projects_by_identity"]["nick_b@gmail.com"] == t_res["project_url"]


def test_newly_logged_account_activates_mid_batch_after_restart_and_spreads_both_channels(
    isolated_writer_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Kiểm chứng triệt để vấn đề 1 ở CẢ 2 KÊNH (Nhật Drama & Padre MX):
    1. Profile có Cookies nhỏ (20KB < 45KB như Chrome mới thực tế) + vừa cập nhật cookie mới sau restart
       vẫn được `_profile_has_saved_chatgpt_login` mở lại chuẩn xác; đồng thời trong `manual_login_grace`
       không bị poll trạng thái ghi đè `logged_in=False`.
    2. Khi cả `acc_1` và `acc_2` đều đăng nhập, hệ thống rải đều 1 Tab/Acc trước (`acc_1` -> `acc_2`),
       không nhồi cả 3 tab vào `acc_1` trước khi sờ tới `acc_2`.
    3. Khi batch đang chạy dở với chỉ `acc_1` (giới hạn 2 luồng/nick -> chỉ 2 bài đầu chạy trên `acc_1`),
       người dùng vừa đăng nhập thêm `acc_2` GIỮA CHỪNG thì các bài đang xếp hàng tự mở rộng luồng và
       chạy NGAY trên `acc_2` trong chính batch đang chạy đó (không cần tắt bật lại)!
    """
    import threading
    import time
    from shared import shared_chatgpt_profiles as scp
    from channels.nhat_drama.backend import chatgpt_web_client as jp_cgw
    from channels.padre_mx.backend import chatgpt_web_client as mx_cgw
    from channels.nhat_drama.backend import adas_script_engine as jp_eng_mod
    from channels.padre_mx.backend import adas_script_engine as mx_eng_mod

    app, _c, tmp_path = isolated_writer_env

    for ch, cgw in (("nhat_drama", jp_cgw), ("padre_mx", mx_cgw)):
        # 1) Kiểm tra profile mới Cookies 20,480 bytes (< 45KB) + manual grace + cookie re-login sau timestamp cũ
        prof_root = tmp_path / f"_TEST_NEWACC_{ch}"
        monkeypatch.setenv("STUDIO_SHARED_CHATGPT_DIR", str(prof_root))
        p2 = prof_root / "BROWSER_PROFILE_2"
        (p2 / "Default" / "Network").mkdir(parents=True, exist_ok=True)
        cookie_p2 = p2 / "Default" / "Network" / "Cookies"
        cookie_p2.write_bytes(b"C" * 20480)
        assert cgw._profile_has_saved_chatgpt_login(str(p2)) is True

        # Nếu từng ghi logged_in=False cách đây 30s rồi user mới mở Chrome đăng nhập (cookie mtime mới hơn > 5s) -> True!
        scp.write_profile_saved_login_state(str(p2), logged_in=False, reason="Out cu")
        info_f = p2 / ".studio_account_info.json"
        old_d = json.loads(info_f.read_text(encoding="utf-8"))
        old_d["ts"] = time.time() - 30.0
        info_f.write_text(json.dumps(old_d), encoding="utf-8")
        cookie_p2.write_bytes(b"N" * 20480)
        assert cgw._profile_has_saved_chatgpt_login(str(p2)) is True

        # Khi đang ở trong `manual_login_grace` và trình duyệt đang hiện trang login -> KHÔNG được ghi logged_in=False đè lên đĩa!
        scp.write_profile_saved_login_state(str(p2), logged_in=True, user_email="keep@ok.com")
        scp.mark_manual_login_opened("acc_2", ttl_sec=300.0)
        new_cfg = scp.build_shared_chatgpt_accounts_config()
        monkeypatch.setattr(cgw, "ACCOUNTS_CONFIG", new_cfg)
        monkeypatch.setattr(
            cgw,
            "_cdp_get_tabs",
            lambda port, timeout=1.2, nc=new_cfg: (
                [{"id": "t_login", "url": "https://chatgpt.com/auth/login", "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/l"}]
                if int(port) == int(nc["acc_2"]["port"])
                else None
            ),
        )
        monkeypatch.setattr(cgw, "_install_chatgpt_tab_protection_js", lambda *_a, **_kw: None)
        cgw._inspect_account_login_state("acc_2", force_verify=True)
        assert scp.read_profile_saved_login_state(str(p2)).get("logged_in") is True
        scp.clear_manual_login_grace("acc_2")

        # 2) Kiểm tra Padre MX `acquire_project_for_item` rải đều 1 Tab/Nick (`acc_1` -> `acc_2`) trước khi mở Tab 2
        ctx = app.state.contexts[ch]
        adas = ctx["adas_engine"]
        pm = adas.cg_project_manager
        pm.save_workflow_config({"use_project_only_workflow": True, "tabs_per_account": 2, "max_items_per_cg_project": 10})
        if ch == "padre_mx":
            live_2 = {
                "acc_1": {"acc_id": "acc_1", "logged_in": True, "user_email": "a1@test.com", "identity_key": "a1@test.com"},
                "acc_2": {"acc_id": "acc_2", "logged_in": True, "user_email": "a2@test.com", "identity_key": "a2@test.com"},
            }
            cnt_cr = {"n": 0}
            def _cr_spread(acc, pn, ti):
                cnt_cr["n"] += 1
                pid = f"g-p-spr-{acc}-{ti}-{cnt_cr['n']}"
                return pid, f"https://chatgpt.com/g/{pid}/project"
            b1 = pm.acquire_project_for_item("SPR_1", allowed_accs=["acc_1", "acc_2"], create_fn=_cr_spread, live_accounts_status=live_2)
            b2 = pm.acquire_project_for_item("SPR_2", allowed_accs=["acc_1", "acc_2"], create_fn=_cr_spread, live_accounts_status=live_2)
            assert {b1["acc_id"], b2["acc_id"]} == {"acc_1", "acc_2"}
            pm.release_project_in_use(b1["cg_project_id"], "SPR_1")
            pm.release_project_in_use(b2["cg_project_id"], "SPR_2")

        # 3) Kiểm tra kích hoạt nick #2 GIỮA CHỪNG khi batch đang chạy với nick #1!
        is_mx = (ch == "padre_mx")
        # Reset sạch project cũ để đo ròng batch mới
        if is_mx:
            pm._state["projects"] = []
            pm._state["item_bindings"] = {}
        else:
            pm._state["projects"] = {}
            pm._state["idea_bindings"] = {}
        pm._in_use_projects.clear()
        pm._save_registry_locked()

        mids = [f"MID_HOT_{ch[:2]}_{i}" for i in range(1, 5)]
        ideas_batch = []
        for mid in mids:
            d = adas.projects_dir / mid
            d.mkdir(parents=True, exist_ok=True)
            ol = (
                "[PART 1] CANON_TABLE PAYOFF_LEDGER RETENTION_LEDGER\n" + ("Esquema dinamico. " * 25)
                if is_mx
                else ("二アカウント動的並列テスト。" * 35)
            )
            (d / "step3_architecture.txt").write_text(ol, encoding="utf-8")
            ideas_batch.append({
                "ma_id": mid,
                "locked_title": f"Titulo {mid}",
                "title_es" if is_mx else "title_ja": f"Titulo {mid}",
                "has_outline": True,
                "approved_for_script": True,
            })
        adas.save_ideas_list(ideas_batch)

        state_live = {"acc2_online": False}
        rr_lock = threading.Lock()
        used_accs_map: Dict[str, str] = {}
        two_started_ev = threading.Event()
        acc2_picked_ev = threading.Event()
        release_acc1_ev = threading.Event()

        class _FakeDynCGWeb:
            ACCOUNTS_CONFIG = {
                "acc_1": {"label": "Acc #1", "port": 9222, "profile_dir": str(prof_root / "BROWSER_PROFILE")},
                "acc_2": {"label": "Acc #2", "port": 9223, "profile_dir": str(prof_root / "BROWSER_PROFILE_2")},
            }
            CHATGPT_ACC_IDS = ("acc_1", "acc_2")

            @staticmethod
            def ensure_all_saved_chatgpt_accounts_open(run_hidden=False):
                return ["acc_1", "acc_2"] if state_live["acc2_online"] else ["acc_1"]

            @staticmethod
            def check_all_web_accounts_status(force_refresh=False, auto_close_logged_out=False):
                accs = {
                    "acc_1": {
                        "acc_id": "acc_1", "label": "Acc #1", "port": 9222,
                        "browser_open": True, "logged_in": True,
                        "user_email": "one@live.com", "identity_key": "one@live.com",
                    },
                    "acc_2": {
                        "acc_id": "acc_2", "label": "Acc #2", "port": 9223,
                        "browser_open": state_live["acc2_online"],
                        "logged_in": state_live["acc2_online"],
                        "user_email": "two@live.com" if state_live["acc2_online"] else "",
                        "identity_key": "two@live.com" if state_live["acc2_online"] else "",
                    },
                }
                return {"success": True, "accounts": accs}

            @staticmethod
            def is_account_in_cooldown(aid):
                return (False, 0, "")

            @staticmethod
            def sweep_completed_and_idle_tabs_across_all_accounts():
                return {"ok": True}

        if not is_mx:
            monkeypatch.setattr(jp_cgw, "ACCOUNTS_CONFIG", _FakeDynCGWeb.ACCOUNTS_CONFIG)
            monkeypatch.setattr(jp_cgw, "CHATGPT_ACC_IDS", ("acc_1", "acc_2"))
            monkeypatch.setattr(jp_cgw, "ensure_all_saved_chatgpt_accounts_open", _FakeDynCGWeb.ensure_all_saved_chatgpt_accounts_open)
            monkeypatch.setattr(jp_cgw, "check_all_web_accounts_status", _FakeDynCGWeb.check_all_web_accounts_status)
            monkeypatch.setattr(jp_cgw, "is_account_in_cooldown", _FakeDynCGWeb.is_account_in_cooldown)
            monkeypatch.setattr(jp_cgw, "sweep_completed_and_idle_tabs_across_all_accounts", _FakeDynCGWeb.sweep_completed_and_idle_tabs_across_all_accounts)
            monkeypatch.setattr(jp_eng_mod, "is_account_in_cooldown", _FakeDynCGWeb.is_account_in_cooldown)
        else:
            monkeypatch.setattr(mx_eng_mod, "cgweb", _FakeDynCGWeb)

        cr_counter = {"n": 0}
        # Ghi đè MAX_THREADS_PER_ACCOUNT = 2 (trong nhat_drama) để batch 4 bài khóa đầu ở 2 bài trên acc_1!
        if not is_mx:
            monkeypatch.setattr(jp_cgw, "MAX_THREADS_PER_ACCOUNT", 2)

        class _FakeDynSession:
            SUPPORTS_DONE_RE = True

            def __init__(self, project_id, acc_id=None, exclude_accs=None, cg_project_url=None, **kw):
                self.project_id = project_id
                if acc_id in ("acc_1", "acc_2") and (acc_id == "acc_1" or state_live["acc2_online"]):
                    self.acc_id = acc_id
                else:
                    # Pick least loaded online account
                    avail = ["acc_1", "acc_2"] if state_live["acc2_online"] else ["acc_1"]
                    with rr_lock:
                        counts = {a: sum(1 for v in used_accs_map.values() if v == a) for a in avail}
                        self.acc_id = min(avail, key=lambda a: counts[a])
                self.cfg = _FakeDynCGWeb.ACCOUNTS_CONFIG[self.acc_id]
                self.port = self.cfg["port"]
                self.cg_project_url = cg_project_url
                self.tab_id = f"tab_{project_id}"
                self.ws_url = f"ws://127.0.0.1:{self.port}/{self.tab_id}"
                with rr_lock:
                    if not project_id.startswith("MID_HOT_") or project_id not in used_accs_map:
                        used_accs_map[project_id] = self.acc_id
                    if sum(1 for v in used_accs_map.values() if v == "acc_1") >= 2:
                        two_started_ev.set()
                    if self.acc_id == "acc_2":
                        acc2_picked_ev.set()

            def set_project_url(self, u, **kw):
                self.cg_project_url = u

            def open_session_tab(self, **kw):
                return True

            def close_session_tab(self, keep_open=False):
                return True

            def start_fresh_chat(self, *a, **kw):
                return True

            def ensure_project_only(self, *a, **kw):
                return True

            def create_project_only_on_chatgpt(self, project_name, should_stop_cb=None):
                with rr_lock:
                    cr_counter["n"] += 1
                    pid = f"g-p-dyn-{cr_counter['n']}"
                return {"cg_project_id": pid, "project_url": f"https://chatgpt.com/g/{pid}/project", "name": project_name, "memory_mode": "project-only"}

            def send_prompt_and_wait(self, prompt, **kw):
                if self.acc_id == "acc_1":
                    # Giữ 2 luồng đầu trên acc_1 cho tới khi `acc_2` bật online & nhận bài kế tiếp ngay trong lúc acc_1 vẫn đang chạy!
                    release_acc1_ev.wait(timeout=12.0)
                lbl = str(kw.get("step_label") or "")
                if is_mx:
                    if lbl.startswith("STAGE_A"):
                        return "[PART 1]\n" + ("Parte uno. " * 1100) + "\n[PART 2]\n" + ("Parte dos. " * 1200)
                    if lbl.startswith("STAGE_B"):
                        return "[PART 3]\n" + ("Parte tres. " * 1000) + "\n[PART 4]\n" + ("Parte cuatro. " * 1000) + "\n[PART 5]\n" + ("Parte cinco. " * 1000)
                    if lbl.startswith("STAGE_C"):
                        return "[PART 6]\n" + ("Parte seis. " * 1000) + "\n[PART 7]\n" + ("Parte siete. " * 1000)
                    return "TITULO: Dinamico\nDESCRIPCION: SEO completo " + ("detalle " * 40)
                if "PART_A" in lbl or "PART_B" in lbl or "PART_C" in lbl:
                    return "二番目のアカウントが即座に動作開始しました。" * 900
                return "TITLE: Dyn\nDESCRIPTION: SEO JP " + ("詳細" * 120)

        if not is_mx:
            monkeypatch.setattr(jp_cgw, "ChatGPTWebSession", _FakeDynSession)
            monkeypatch.setattr(jp_eng_mod, "ChatGPTWebSession", _FakeDynSession)
            monkeypatch.setattr(jp_cgw, "select_best_available_account", lambda pref=None, project_id=None, exclude_accs=None: (
                "acc_2" if (state_live["acc2_online"] and sum(1 for v in used_accs_map.values() if v == "acc_1") >= 2) else (pref or "acc_1")
            ))
            monkeypatch.setattr(jp_eng_mod, "select_best_available_account", jp_cgw.select_best_available_account)
            adas.start_run_ideas_async(mids, auto_produce_video=False, only_outline=False)
        else:
            monkeypatch.setattr(_FakeDynCGWeb, "ChatGPTWebSession", _FakeDynSession, raising=False)
            adas.start_run_ideas_async(
                ma_ids=mids,
                only_outline=False,
                run_qa_step5=False,
                generate_green_only=False,
            )

        assert two_started_ev.wait(timeout=8.0), f"[{ch}] Hai luồng đầu trên acc_1 không kịp chạy"
        # NGAY TRONG LÚC acc_1 vẫn đang chạy 2 bài đầu (chưa thả release_acc1_ev!), bật acc_2 đăng nhập online:
        state_live["acc2_online"] = True
        try:
            assert acc2_picked_ev.wait(timeout=10.0), f"[{ch}] Đăng nhập thêm acc_2 giữa chừng phải chạy NGAY trên acc_2 mà không cần chờ acc_1 xong!"
        finally:
            release_acc1_ev.set()

        # Chờ cả batch hoàn thành sạch sẽ trên cả 2 acc
        deadline_done = time.time() + 18.0
        while time.time() < deadline_done:
            st_b = adas.get_state() if is_mx else adas.state
            running_now = st_b.get("running") if is_mx else (st_b.get("status") == "running" or adas.is_running)
            if not running_now:
                break
            time.sleep(0.15)

        assert "acc_1" in set(used_accs_map.values())
        assert "acc_2" in set(used_accs_map.values())


@pytest.mark.parametrize("ch", ["nhat_drama", "padre_mx"])
def test_failed_script_rotates_to_brand_new_project_after_two_errors_both_channels(isolated_writer_env, monkeypatch, ch):
    """Lỗi 2 lần trên Project cũ -> tự gỡ Project cũ, tạo Project MỚI TINH (không bốc lại pool cũ) và viết tiếp từ Part đã lưu."""
    import time
    from shared import shared_chatgpt_profiles as scp
    from channels.nhat_drama.backend import adas_script_engine as jp_eng_mod
    from channels.nhat_drama.backend import chatgpt_web_client as jp_cgw
    from channels.padre_mx.backend import adas_script_engine as mx_eng_mod

    app, _client, _tmp = isolated_writer_env
    ctx = app.state.contexts[ch]
    adas = ctx["adas_engine"]
    pm = adas.cg_project_manager
    pm.save_workflow_config({"use_project_only_workflow": True, "tabs_per_account": 2, "max_items_per_cg_project": 10})
    is_mx = (ch == "padre_mx")

    with pm._lock:
        if is_mx:
            pm._state["projects"] = [
                {
                    "cg_project_id": "g-p-old-broken-01",
                    "project_url": "https://chatgpt.com/g/g-p-old-broken-01/project",
                    "name": "Old_Broken_MX",
                    "acc_id": "acc_1",
                    "tab_index": 0,
                    "owner_email": "rot@live.com",
                    "owner_identity": "rot@live.com",
                    "memory_mode": "project_only",
                    "max_items": 10,
                    "active_items": ["ROT_01"],
                    "status": "active",
                },
                {
                    "cg_project_id": "g-p-unused-pool-99",
                    "project_url": "https://chatgpt.com/g/g-p-unused-pool-99/project",
                    "name": "Unused_Pool_MX",
                    "acc_id": "acc_1",
                    "tab_index": 1,
                    "owner_email": "rot@live.com",
                    "owner_identity": "rot@live.com",
                    "memory_mode": "project_only",
                    "max_items": 10,
                    "active_items": [],
                    "status": "active",
                },
            ]
            pm._state["item_bindings"] = {
                "ROT_01": {
                    "acc_id": "acc_1",
                    "cg_project_id": "g-p-old-broken-01",
                    "cg_project_url": "https://chatgpt.com/g/g-p-old-broken-01/project",
                    "project_name": "Old_Broken_MX",
                    "tab_index": 0,
                    "owner_email": "rot@live.com",
                    "owner_identity": "rot@live.com",
                }
            }
        else:
            pm._state["projects"] = {
                "g-p-old-broken-01": {
                    "cg_project_id": "g-p-old-broken-01",
                    "project_url": "https://chatgpt.com/g/g-p-old-broken-01/project",
                    "name": "Old_Broken_JP",
                    "acc_id": "acc_1",
                    "tab_slot": 0,
                    "owner_email": "rot@live.com",
                    "owner_identity": "rot@live.com",
                    "memory_mode": "project-only",
                    "status": "OPEN",
                    "assigned_ma_ids": ["ROT_01"],
                    "freed_ma_ids": [],
                },
                "g-p-unused-pool-99": {
                    "cg_project_id": "g-p-unused-pool-99",
                    "project_url": "https://chatgpt.com/g/g-p-unused-pool-99/project",
                    "name": "Unused_Pool_JP",
                    "acc_id": "acc_1",
                    "tab_slot": 1,
                    "owner_email": "rot@live.com",
                    "owner_identity": "rot@live.com",
                    "memory_mode": "project-only",
                    "status": "OPEN",
                    "assigned_ma_ids": [],
                    "freed_ma_ids": [],
                },
            }
            pm._state["idea_bindings"] = {
                "ROT_01": {
                    "bound_acc_id": "acc_1",
                    "bound_cg_project_id": "g-p-old-broken-01",
                    "bound_cg_project_url": "https://chatgpt.com/g/g-p-old-broken-01/project",
                    "bound_tab_slot": 0,
                    "bound_project_name": "Old_Broken_JP",
                    "bound_owner_email": "rot@live.com",
                    "bound_owner_identity": "rot@live.com",
                }
            }
        pm._in_use_projects.clear()
        pm._save_registry_locked()

    d = adas.projects_dir / "ROT_01"
    d.mkdir(parents=True, exist_ok=True)
    if is_mx:
        (d / "step3_architecture.txt").write_text("[PART 1] CANON_TABLE PAYOFF_LEDGER\n" + ("Esquema rot. " * 40), encoding="utf-8")
        (d / "part_a.txt").write_text("[PART 1]\n" + ("Parte uno salva. " * 900) + "\n[PART 2]\n" + ("Parte dos salva. " * 900), encoding="utf-8")
    else:
        (d / "step3_architecture.txt").write_text("STORY BIBLE ROT\n" + ("詳細設計テスト。" * 60), encoding="utf-8")
        (d / "part_a.txt").write_text("保存済みのパートA本文。" * 1250, encoding="utf-8")
        monkeypatch.setattr(adas, "skip_thumbnail_generation", True)

    adas.save_ideas_list([{
        "ma_id": "ROT_01",
        "locked_title": "Titulo Rotacion ROT_01" if is_mx else "ローテーションテスト",
        "title_es" if is_mx else "title_ja": "Titulo Rotacion ROT_01" if is_mx else "ローテーションテスト",
        "has_outline": True,
        "approved_for_script": True,
        "bound_acc_id": "acc_1",
        "bound_cg_project_id": "g-p-old-broken-01",
        "bound_cg_project_url": "https://chatgpt.com/g/g-p-old-broken-01/project",
        "bound_owner_email": "rot@live.com",
        "bound_owner_identity": "rot@live.com",
    }])

    prof_dir = _tmp / f"test_prof_rot_{ch}"
    prof_dir.mkdir(parents=True, exist_ok=True)
    scp.write_profile_saved_login_state(str(prof_dir), logged_in=True, user_email="rot@live.com")

    class _FakeRotCGW:
        ACCOUNTS_CONFIG = {"acc_1": {"label": "Acc #1", "port": 9222, "profile_dir": str(prof_dir)}}
        CHATGPT_ACC_IDS = ("acc_1",)

        @staticmethod
        def ensure_all_saved_chatgpt_accounts_open(run_hidden=False):
            return ["acc_1"]

        @staticmethod
        def check_all_web_accounts_status(force_refresh=False, auto_close_logged_out=False):
            return {
                "success": True,
                "accounts": {
                    "acc_1": {
                        "acc_id": "acc_1", "label": "Acc #1", "port": 9222,
                        "browser_open": True, "logged_in": True,
                        "user_email": "rot@live.com", "identity_key": "rot@live.com",
                    }
                },
            }

        @staticmethod
        def is_account_in_cooldown(aid):
            return (False, 0, "")

        @staticmethod
        def sweep_completed_and_idle_tabs_across_all_accounts():
            return {"ok": True}

    if not is_mx:
        monkeypatch.setattr(jp_cgw, "ACCOUNTS_CONFIG", _FakeRotCGW.ACCOUNTS_CONFIG)
        monkeypatch.setattr(jp_cgw, "CHATGPT_ACC_IDS", ("acc_1",))
        monkeypatch.setattr(jp_cgw, "ensure_all_saved_chatgpt_accounts_open", _FakeRotCGW.ensure_all_saved_chatgpt_accounts_open)
        monkeypatch.setattr(jp_cgw, "check_all_web_accounts_status", _FakeRotCGW.check_all_web_accounts_status)
        monkeypatch.setattr(jp_cgw, "is_account_in_cooldown", _FakeRotCGW.is_account_in_cooldown)
        monkeypatch.setattr(jp_cgw, "sweep_completed_and_idle_tabs_across_all_accounts", _FakeRotCGW.sweep_completed_and_idle_tabs_across_all_accounts)
        monkeypatch.setattr(jp_eng_mod, "is_account_in_cooldown", _FakeRotCGW.is_account_in_cooldown)
    else:
        monkeypatch.setattr(mx_eng_mod, "cgweb", _FakeRotCGW)

    seen_project_urls = []
    seen_labels = []

    class _FakeRotSession:
        SUPPORTS_DONE_RE = True

        def __init__(self, project_id, acc_id=None, exclude_accs=None, cg_project_url=None, **kw):
            self.project_id = project_id
            self.acc_id = acc_id or "acc_1"
            self.cfg = _FakeRotCGW.ACCOUNTS_CONFIG["acc_1"]
            self.port = 9222
            self.cg_project_url = cg_project_url
            self.tab_id = f"tab_{len(seen_project_urls)}"
            self.ws_url = "ws://127.0.0.1:9222/tab"

        def set_project_url(self, u, **kw):
            self.cg_project_url = u

        def open_session_tab(self, **kw):
            return True

        def close_session_tab(self, keep_open=False):
            return True

        def start_fresh_chat(self, *a, **kw):
            return True

        def ensure_project_only(self, *a, **kw):
            return True

        def create_project_only_on_chatgpt(self, project_name, should_stop_cb=None):
            return {
                "cg_project_id": "g-p-brand-new-777",
                "project_url": "https://chatgpt.com/g/g-p-brand-new-777/project",
                "name": project_name,
                "memory_mode": "project-only",
            }

        def send_prompt_and_wait(self, prompt, **kw):
            seen_project_urls.append(self.cg_project_url)
            lbl = str(kw.get("step_label") or "")
            seen_labels.append(lbl)
            # Hai lượt trên Project cũ đều thất bại!
            if "g-p-old-broken-01" in str(self.cg_project_url or ""):
                raise RuntimeError("Project cũ bị treo không trả lời")
            # Chỉ khi chuyển sang đúng Project MỚI TINH mới thành công (không phải pool cũ g-p-unused-pool-99!)
            assert "g-p-brand-new-777" in str(self.cg_project_url or ""), f"Phải tạo Project MỚI thay vì {self.cg_project_url}"
            if is_mx:
                if lbl.startswith("STAGE_B"):
                    return "[PART 3]\n" + ("Parte tres nueva. " * 900) + "\n[PART 4]\n" + ("Parte cuatro nueva. " * 900) + "\n[PART 5]\n" + ("Parte cinco nueva. " * 900)
                if lbl.startswith("STAGE_C"):
                    return "[PART 6]\n" + ("Parte seis nueva. " * 900) + "\n[PART 7]\n" + ("Parte siete nueva. " * 900)
                return "TITULO: Nuevo\nDESCRIPCION: SEO completo " + ("detalle " * 40)
            if "PART_B" in lbl or "PART_C" in lbl:
                return "新しいプロジェクトで続きを書きました。" * 850
            return "TITLE: New\nDESCRIPTION: SEO JP " + ("詳細" * 120)

    orig_sleep = time.sleep
    if not is_mx:
        monkeypatch.setattr(jp_cgw, "ChatGPTWebSession", _FakeRotSession)
        monkeypatch.setattr(jp_eng_mod, "ChatGPTWebSession", _FakeRotSession)
        monkeypatch.setattr(jp_cgw, "select_best_available_account", lambda *a, **k: "acc_1")
        monkeypatch.setattr(jp_eng_mod, "select_best_available_account", lambda *a, **k: "acc_1")
        monkeypatch.setattr(jp_eng_mod.time, "sleep", lambda *_: orig_sleep(0.005))
        adas.start_run_ideas_async(["ROT_01"], auto_produce_video=False, only_outline=False, max_retries=4)
    else:
        monkeypatch.setattr(_FakeRotCGW, "ChatGPTWebSession", _FakeRotSession, raising=False)
        monkeypatch.setattr(mx_eng_mod.time, "sleep", lambda *_: orig_sleep(0.005))
        adas.start_run_ideas_async(ma_ids=["ROT_01"], only_outline=False, run_qa_step5=False, generate_green_only=False, max_retries=4)

    deadline = time.time() + 15.0
    while time.time() < deadline:
        st = adas.get_state() if is_mx else adas.state
        running_now = st.get("running") if is_mx else (st.get("status") == "running" or adas.is_running)
        if not running_now:
            break
        orig_sleep(0.05)

    # 1) 2 lần lỗi trên Project cũ -> sau đó phải sang đúng Project mới g-p-brand-new-777 (không dùng lại g-p-old-broken-01 hay g-p-unused-pool-99)
    assert any("g-p-old-broken-01" in str(u or "") for u in seen_project_urls)
    assert any("g-p-brand-new-777" in str(u or "") for u in seen_project_urls)
    assert not any("g-p-unused-pool-99" in str(u or "") for u in seen_project_urls)
    # 2) Giữ nguyên Part A trên đĩa -> không viết lại Part A
    assert not any(("PART_A" in l or "STAGE_A" in l) for l in seen_labels)
    # 3) Hoàn tất và xóa sạch bộ đếm lỗi cũ
    row_final = next(it for it in adas.load_saved_ideas() if it.get("ma_id") == "ROT_01")
    assert row_final.get("bound_cg_project_id") == "g-p-brand-new-777"
    assert int(row_final.get("project_fail_count") or 0) == 0


def test_ota_safe_copy_readonly_and_delete_resilience(tmp_path):
    """Đảm bảo apply_install_plan xử lý được file đích Read-Only và dọn file thừa không văng PermissionError."""
    from shared import shared_ota

    root_dir = tmp_path / "app"
    src_dir = tmp_path / "src"
    (root_dir / "backend").mkdir(parents=True)
    (src_dir / "backend").mkdir(parents=True)

    ro_dst = root_dir / "backend" / "server.py"
    ro_dst.write_text("old_readonly", encoding="utf-8")
    os.chmod(ro_dst, 0o444)

    ro_obsolete = root_dir / "backend" / "old_unused.py"
    ro_obsolete.write_text("obsolete", encoding="utf-8")
    os.chmod(ro_obsolete, 0o444)

    src_file = src_dir / "backend" / "server.py"
    src_file.write_text("new_updated_content", encoding="utf-8")

    plan = {
        "copy_items": [(src_file, ro_dst, "backend/server.py")],
        "delete_items": [ro_obsolete],
    }
    stats = shared_ota.apply_install_plan(plan, root_dir)
    assert stats["copied"] == 1
    assert stats["deleted"] == 1
    assert ro_dst.read_text(encoding="utf-8") == "new_updated_content"
    assert not ro_obsolete.exists()


@pytest.mark.parametrize("ch", ["nhat_drama", "padre_mx"])
def test_on_demand_chrome_and_immediate_idle_error_tab_cleanup_both_channels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ch: str):
    """
    Kiểm chứng triệt để cho CẢ 2 kênh:
    1) Chỉ bật đúng số Chrome cần theo cụm 3 tab (1..3 việc -> 1 Chrome, >3 việc -> mở thêm từng Chrome; không bật Chrome dư).
    2) Đóng NGAY tab rảnh & tab lỗi (không giữ bể 3 tab mở song song với tab đang chạy).
    3) sweep_completed_and_idle_tabs_across_all_accounts + idle watcher 30s (test nhanh với env 0.25s) tự tắt Chrome rảnh,
       đồng thời tôn trọng manual_login_grace.
    """
    import time

    monkeypatch.setenv("STUDIO_SHARED_CHATGPT_DIR", str(tmp_path / f"SHARED_{ch}"))
    monkeypatch.setenv("STUDIO_LICENSE_DIR", str(tmp_path / f"LIC_{ch}"))
    monkeypatch.setenv("STUDIO_IDLE_CHROME_CLOSE_SEC", "0.6")
    monkeypatch.setenv("STUDIO_ENABLE_IDLE_WATCHER_IN_TESTS", "1")

    from shared import shared_chatgpt_profiles as scp
    if ch == "nhat_drama":
        from channels.nhat_drama.backend import chatgpt_web_client as cgw
        from channels.nhat_drama.backend import gemini_web_client as gemw
    else:
        from channels.padre_mx.backend import chatgpt_web_client as cgw
        from channels.padre_mx.backend import gemini_web_client as gemw

    new_cfg = {
        "acc_1": {"acc_id": "acc_1", "label": "Acc #1", "port": 9522 if ch == "nhat_drama" else 9622, "profile_dir": str(tmp_path / ch / "P1")},
        "acc_2": {"acc_id": "acc_2", "label": "Acc #2", "port": 9523 if ch == "nhat_drama" else 9623, "profile_dir": str(tmp_path / ch / "P2")},
        "acc_3": {"acc_id": "acc_3", "label": "Acc #3", "port": 9524 if ch == "nhat_drama" else 9624, "profile_dir": str(tmp_path / ch / "P3")},
    }
    for info in new_cfg.values():
        pdir = Path(info["profile_dir"])
        pdir.mkdir(parents=True, exist_ok=True)
        scp.write_profile_saved_login_state(str(pdir), logged_in=True, user_email=f"{info['acc_id']}@ok.com")

    monkeypatch.setattr(cgw, "ACCOUNTS_CONFIG", new_cfg)
    monkeypatch.setattr(cgw, "CHATGPT_ACC_IDS", ("acc_1", "acc_2", "acc_3"))
    monkeypatch.setattr(cgw, "_ACTIVE_JOBS_BY_ACC", {aid: {} for aid in new_cfg})
    monkeypatch.setattr(cgw, "_PENDING_PROJECTS_BY_ACC", {aid: set() for aid in new_cfg})
    monkeypatch.setattr(cgw, "_LAST_ACTIVITY_TS_BY_ACC", {aid: 0.0 for aid in new_cfg})
    monkeypatch.setattr(cgw, "_UNTRACKED_TAB_FIRST_SEEN", {})
    monkeypatch.setattr(cgw, "_ACCOUNT_COOLDOWN_UNTIL", {aid: 0.0 for aid in new_cfg})
    monkeypatch.setattr(cgw, "_LAST_VERIFIED_LOGIN_BY_PORT", {})
    cgw._STATUS_CACHE["data"] = None
    cgw._STATUS_CACHE["ts"] = 0.0
    for aid in new_cfg:
        scp.clear_manual_login_grace(aid)

    open_ports: set = set()
    tabs_by_port: Dict[int, List[Dict[str, Any]]] = {}
    closed_tab_ids: List[str] = []
    closed_browsers: List[str] = []
    port_to_acc = {v["port"]: k for k, v in new_cfg.items()}
    tab_seq = {"n": 0}

    def _fake_cdp_get_tabs(port: int, timeout: float = 1.5):
        p = int(port)
        if p not in open_ports:
            return None
        return list(tabs_by_port.get(p, []))

    def _fake_popen(args, **kwargs):
        for a in args:
            if str(a).startswith("--remote-debugging-port="):
                p = int(str(a).split("=")[1])
                open_ports.add(p)
                tab_seq["n"] += 1
                tid = f"tab_{p}_{tab_seq['n']}"
                tabs_by_port[p] = [
                    {"id": tid, "type": "page", "url": "https://chatgpt.com/?studio_login_guard=1#studio_login_guard", "webSocketDebuggerUrl": f"ws://127.0.0.1:{p}/{tid}"}
                ]
        class _Proc:
            pid = 88881
        return _Proc()

    def _fake_close_tab(port: int, tab_id: str) -> bool:
        p = int(port)
        closed_tab_ids.append(str(tab_id))
        tabs_by_port[p] = [t for t in tabs_by_port.get(p, []) if t.get("id") != tab_id]
        return True

    def _fake_close_browser(port, profile_dir, **kwargs):
        p = int(port)
        aid = port_to_acc.get(p)
        if aid:
            closed_browsers.append(aid)
        open_ports.discard(p)
        tabs_by_port.pop(p, None)
        return {"ok": True, "port": p, "closed_gracefully": True, "killed_pids": []}

    class _FakeResp:
        def __init__(self, status_code=200, payload=None):
            self.status_code = status_code
            self._payload = payload or {}
        def json(self):
            return self._payload

    def _fake_req_put(url: str, timeout: float = 5.0):
        # http://127.0.0.1:{port}/json/new?{target_url}
        parts = str(url).split("/json/new?")
        port = int(parts[0].rsplit(":", 1)[1])
        target_u = parts[1] if len(parts) > 1 else "https://chatgpt.com/"
        tab_seq["n"] += 1
        tid = f"tab_{port}_{tab_seq['n']}"
        obj = {"id": tid, "type": "page", "url": target_u, "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/{tid}"}
        tabs_by_port.setdefault(port, []).append(obj)
        return _FakeResp(200, obj)

    def _fake_req_get(url: str, timeout: float = 1.5):
        if "/json/close/" in str(url):
            base, tid = str(url).split("/json/close/", 1)
            port = int(base.rsplit(":", 1)[1])
            _fake_close_tab(port, tid)
        return _FakeResp(200, {})

    fail_project_flag = {"redirect_err": False}

    def _fake_eval_js(ws_url, expr, await_promise=False, timeout=4.0):
        if "window.onbeforeunload" in str(expr):
            return True
        if "login_req" in str(expr):
            if fail_project_flag["redirect_err"]:
                return {"blank": False, "wrong_proj": False, "ready": False, "login_req": False, "doc_ready": True, "box_hydrated": True, "path": "/", "body_head": ""}
            return {"blank": False, "wrong_proj": False, "ready": True, "login_req": False, "doc_ready": True, "box_hydrated": True, "path": "/g/g-p-ok/project", "body_head": ""}
        if "CHATGPT_LIVE_AUTH_JS" in str(expr) or "/api/auth/session" in str(expr):
            p = int(str(ws_url).split(":")[2].split("/")[0])
            aid = port_to_acc.get(p, "acc_1")
            return {"logged_in": True, "definitive": True, "user": f"{aid}@ok.com", "user_email": f"{aid}@ok.com", "plan": "plus"}
        return True

    monkeypatch.setattr(cgw, "_cdp_get_tabs", _fake_cdp_get_tabs)
    monkeypatch.setattr(cgw, "_cdp_eval_js", _fake_eval_js)
    monkeypatch.setattr(cgw, "_cdp_navigate", lambda ws, u, timeout=2.5: True)
    monkeypatch.setattr(cgw, "_close_cdp_tab", _fake_close_tab)
    monkeypatch.setattr(cgw, "_install_chatgpt_tab_protection_js", lambda *_a, **_kw: None)
    monkeypatch.setattr(cgw, "_set_single_port_cdp_window_bounds", lambda *_a, **_kw: 1)
    monkeypatch.setattr(cgw, "_get_pids_using_profile", lambda *_a, **_kw: [])
    monkeypatch.setattr(cgw, "_move_chrome_windows_for_pids", lambda *_a, **_kw: 0)
    monkeypatch.setattr(cgw, "find_chrome_executable", lambda: "chrome.exe")
    monkeypatch.setattr(cgw.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(cgw.requests, "put", _fake_req_put)
    monkeypatch.setattr(cgw.requests, "get", _fake_req_get)
    monkeypatch.setattr(scp, "close_chrome_browser_instance", _fake_close_browser)

    monkeypatch.setattr(cgw, "_CHATGPT_IDLE_WATCHER_STARTED", False)
    try:
        # 1) Bật theo cụm 3 tab: 2 bài chỉ bật ĐÚNG 1 Chrome (acc_1), KHÔNG bật acc_2 & acc_3!
        opened_2 = cgw.ensure_all_saved_chatgpt_accounts_open(run_hidden=False, needed_jobs=2)
        assert opened_2 == ["acc_1"]
        assert open_ports == {new_cfg["acc_1"]["port"]}

        # Bài 1 & Bài 2 dùng acc_1 (< 3 việc) -> select_best_available_account KHÔNG bật thêm acc_2/acc_3
        assert cgw.select_best_available_account(project_id="J1") == "acc_1"
        assert cgw.select_best_available_account(project_id="J2") == "acc_1"
        assert open_ports == {new_cfg["acc_1"]["port"]}

        # Khi acc_1 đã đạt 3/3 tải -> Bài J4 mới tự bật thêm ĐÚNG 1 Chrome là acc_2 (vẫn không bật acc_3!)
        cgw._ACTIVE_JOBS_BY_ACC["acc_1"]["t_a1"] = "J1"
        cgw._ACTIVE_JOBS_BY_ACC["acc_1"]["t_a2"] = "J2"
        cgw._ACTIVE_JOBS_BY_ACC["acc_1"]["t_a3"] = "J3"
        p1 = new_cfg["acc_1"]["port"]
        tabs_by_port[p1] = [
            {"id": "t_a1", "type": "page", "url": "https://chatgpt.com/c/1", "webSocketDebuggerUrl": f"ws://127.0.0.1:{p1}/t_a1"},
            {"id": "t_a2", "type": "page", "url": "https://chatgpt.com/c/2", "webSocketDebuggerUrl": f"ws://127.0.0.1:{p1}/t_a2"},
            {"id": "t_a3", "type": "page", "url": "https://chatgpt.com/c/3", "webSocketDebuggerUrl": f"ws://127.0.0.1:{p1}/t_a3"},
        ]
        picked_4 = cgw.select_best_available_account(project_id="J4")
        assert picked_4 == "acc_2"
        assert open_ports == {new_cfg["acc_1"]["port"], new_cfg["acc_2"]["port"]}

        # 2) Đóng tab xong việc ngay lập tức khi có tab khác mở (không giữ bể 3 tab rảnh!)
        sess_t2 = cgw.ChatGPTWebSession(project_id="J2", acc_id="acc_1")
        sess_t2.tab_id = "t_a2"
        sess_t2.ws_url = f"ws://127.0.0.1:{p1}/t_a2"
        sess_t2.close_session_tab(keep_open=False)
        assert "t_a2" in closed_tab_ids
        assert all(t["id"] != "t_a2" for t in tabs_by_port[p1])

        # 3) Tab lỗi khi open_session_tab (PROJECT_REDIRECTED_HOME) phải bị đóng NGAY và xóa khỏi _ACTIVE_JOBS_BY_ACC!
        fail_project_flag["redirect_err"] = True
        sess_err = cgw.ChatGPTWebSession(project_id="J_BAD", acc_id="acc_1", cg_project_url="https://chatgpt.com/g/g-p-dead/project")
        ok_err = sess_err.open_session_tab(force_new_chat=True, lock_thinking_medium=False)
        assert ok_err is False
        assert sess_err.tab_id is None
        assert "J_BAD" not in cgw._ACTIVE_JOBS_BY_ACC["acc_1"].values()
        assert [t["id"] for t in tabs_by_port[p1]] == ["t_a1", "t_a3"]
        fail_project_flag["redirect_err"] = False

        # 4) sweep_completed_and_idle_tabs_across_all_accounts: đóng tab thừa trên acc đang bận & TẮT HẲN Chrome rảnh (acc_2)
        tabs_by_port[p1].append({"id": "t_zombie_guard", "type": "page", "url": "https://chatgpt.com/?studio_login_guard=1#studio_login_guard", "webSocketDebuggerUrl": f"ws://127.0.0.1:{p1}/t_zombie_guard"})
        cgw._PENDING_PROJECTS_BY_ACC["acc_2"].clear()
        sw_res = cgw.sweep_completed_and_idle_tabs_across_all_accounts()
        assert sw_res["success"] is True
        assert "t_zombie_guard" in closed_tab_ids
        assert [t["id"] for t in tabs_by_port[p1]] == ["t_a1", "t_a3"]
        assert new_cfg["acc_1"]["port"] in open_ports
        assert new_cfg["acc_2"]["port"] not in open_ports and "acc_2" in closed_browsers

        # 5) Manual login grace giữ acc_1 mở khi rảnh; hết grace -> Idle Watcher (0.6s) tự tắt luôn acc_1!
        cgw._ACTIVE_JOBS_BY_ACC["acc_1"].clear()
        cgw._PENDING_PROJECTS_BY_ACC["acc_1"].clear()
        scp.mark_manual_login_opened("acc_1", ttl_sec=60.0)
        time.sleep(0.8)
        assert new_cfg["acc_1"]["port"] in open_ports
        scp.clear_manual_login_grace("acc_1")
        deadline_idle = time.time() + 3.0
        while time.time() < deadline_idle and (new_cfg["acc_1"]["port"] in open_ports):
            time.sleep(0.08)
        assert new_cfg["acc_1"]["port"] not in open_ports, f"[{ch}] Idle Watcher phải tự tắt Chrome acc_1 sau timeout rảnh!"

        # 6) Kiểm tra Gemini cũng đóng tab rảnh/lỗi ngay khi > 1 tab và đủ alias server
        gem_closed = []
        monkeypatch.setattr(gemw, "_cdp_get_tabs", lambda port, timeout=1.5: [
            {"id": "gt1", "type": "page", "url": "https://gemini.google.com/app", "webSocketDebuggerUrl": "ws://g/1"},
            {"id": "gt2", "type": "page", "url": "https://gemini.google.com/app", "webSocketDebuggerUrl": "ws://g/2"},
        ])
        if hasattr(gemw, "_close_cdp_tab"):
            monkeypatch.setattr(gemw, "_close_cdp_tab", lambda p, tid: gem_closed.append(tid) or True)
        if hasattr(gemw, "_cdp_close_tab"):
            monkeypatch.setattr(gemw, "_cdp_close_tab", lambda p, tid: gem_closed.append(tid) or None)
        gs = object.__new__(gemw.GeminiWebSession)
        gs.acc_id = "gemini_1" if ch == "padre_mx" else "acc_1"
        gs.project_id = "G_TEST"
        gs.port = 9242 if ch == "padre_mx" else 9225
        gs.tab_id = "gt2"
        gs.ws_url = "ws://g/2"
        gs.close_session_tab(keep_open=False)
        assert "gt2" in gem_closed

        assert callable(getattr(cgw, "cleanup_stale_tabs", None))
        assert callable(getattr(gemw, "cleanup_stale_gemini_tabs", None))
        if ch == "padre_mx":
            assert callable(getattr(cgw, "set_all_chrome_visibility", None))
            assert callable(getattr(gemw, "set_all_gemini_chrome_visibility", None))
            assert callable(getattr(gemw, "ensure_chrome_debug_browser_open_gemini", None))
    finally:
        monkeypatch.delenv("STUDIO_ENABLE_IDLE_WATCHER_IN_TESTS", raising=False)
        time.sleep(0.35)








