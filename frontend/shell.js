(() => {
  const $ = (id) => document.getElementById(id);
  let activeChannel = "nhat_drama";
  let lastLicense = null;

  function isChannelUnlocked(ch) {
    if (!lastLicense || !lastLicense.valid) return false;
    const unlocked = Array.isArray(lastLicense.unlocked_channels) ? lastLicense.unlocked_channels : [];
    return unlocked.includes(ch);
  }

  function syncChannelFrames() {
    ["nhat_drama", "padre_mx"].forEach((ck) => {
      const frame = $(`frame-${ck}`);
      if (!frame) return;
      if (isChannelUnlocked(ck)) {
        const targetSrc = frame.dataset.src || "";
        if (targetSrc && (!frame.dataset.loaded || frame.getAttribute("src") === "about:blank")) {
          frame.src = targetSrc;
          frame.dataset.loaded = "1";
        }
      } else {
        if (frame.getAttribute("src") !== "about:blank") {
          frame.src = "about:blank";
        }
        delete frame.dataset.loaded;
      }
    });
  }

  function renderChannelUI(ch) {
    activeChannel = ch;
    document.querySelectorAll(".ch-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.ch === ch);
    });
    document.querySelectorAll(".ch-frame").forEach((f) => {
      f.classList.toggle("active", f.id === `frame-${ch}`);
    });
    syncLockGateUI();
  }

  function syncLockGateUI() {
    syncChannelFrames();
    const gate = $("channel-lock-gate");
    const banner = $("license-warn-banner");
    const txt = $("license-warn-text");
    const curUnlocked = isChannelUnlocked(activeChannel);

    if (banner) {
      banner.classList.remove("show");
      if (!curUnlocked && txt) {
        const label = activeChannel === "nhat_drama" ? "🇯🇵 Nhật Drama" : "🇲🇽 Ông Già Mexico (V5.2)";
        txt.textContent = `🔒 Kênh [${label}] đang khóa bản quyền.`;
      }
    }

    if (gate) {
      gate.classList.toggle("show", !curUnlocked);
    }

    const closeBtn = $("btn-close-license-modal");
    if (closeBtn) {
      closeBtn.style.display = curUnlocked ? "inline-flex" : "none";
    }

    if (!curUnlocked) {
      closeLicenseModal(true);
      const gateTitle = $("gate-title");
      const gateSub = $("gate-subtitle");
      const label = activeChannel === "nhat_drama" ? "🇯🇵 Nhật Drama" : "🇲🇽 Ông Già Mexico (V5.2)";
      const hint = activeChannel === "nhat_drama" ? "DRAMA-..." : "MEXICO-...";
      if (gateTitle && gateSub) {
        if (lastLicense && lastLicense.valid) {
          gateTitle.textContent = `🔒 KÊNH ${label.toUpperCase()} CHƯA ĐƯỢC MỞ KHÓA`;
          gateSub.innerHTML = `Key hiện tại chưa bao gồm kênh <strong>${label}</strong>. Vui lòng nhập Key <code>${hint}</code> hoặc Key tổng <code>STUDIO-...</code> để mở khóa ngay trên cả 2 App.`;
        } else {
          gateTitle.textContent = "🔒 ỨNG DỤNG ĐANG KHÓA BẢN QUYỀN — CHƯA KÍCH HOẠT KEY";
          gateSub.innerHTML = `Bạn đang chọn <strong>${label}</strong>. Nhập chung 1 Key <code>STUDIO-...</code> / <code>${hint}</code> để mở khóa đồng thời cả <strong>App Viết Kịch Bản</strong> &amp; <strong>App Render Video GPU</strong>.`;
        }
      }
    }
  }

  function applyStatusToPills(st, nhatId, mxId) {
    const unlocked = (st && st.unlocked_channels) || [];
    const nhatOk = Boolean(st && st.valid && unlocked.includes("nhat_drama"));
    const mxOk = Boolean(st && st.valid && unlocked.includes("padre_mx"));
    const pN = $(nhatId);
    const pM = $(mxId);
    if (pN) {
      pN.className = "st-pill " + (nhatOk ? "on" : "off");
      pN.textContent = nhatOk ? "🇯🇵 Nhật Drama: ✅ Đã mở khóa" : "🇯🇵 Nhật Drama: 🔒 Chưa mở";
    }
    if (pM) {
      pM.className = "st-pill " + (mxOk ? "on" : "off");
      pM.textContent = mxOk ? "🇲🇽 Ông Già Mexico: ✅ Đã mở khóa" : "🇲🇽 Ông Già Mexico: 🔒 Chưa mở";
    }
    return { nhatOk, mxOk };
  }

  function renderLicenseStatus(st) {
    lastLicense = st || {};
    applyStatusToPills(st, "pill-unlock-nhat", "pill-unlock-mx");
    const { nhatOk, mxOk } = applyStatusToPills(st, "gate-pill-nhat", "gate-pill-mx");

    $("ch-lock-nhat_drama").textContent = nhatOk ? "✅" : "🔒";
    $("ch-lock-padre_mx").textContent = mxOk ? "✅" : "🔒";
    $("lic-hwid-display").textContent = st.hwid || "STD-....-....";
    if ($("gate-hwid-display")) {
      $("gate-hwid-display").textContent = st.hwid || "STD-....-....";
    }
    if (st.hwid_nhat || st.hwid_mexico) {
      const legText = `Tương thích mã máy cũ: Nhật [${st.hwid_nhat || ""}] • Mexico [${st.hwid_mexico || ""}]`;
      $("lic-legacy-hwid").textContent = legText;
      if ($("gate-legacy-hwid")) $("gate-legacy-hwid").textContent = legText;
    }

    const badge = $("btn-open-license-modal");
    const badgeTxt = $("license-badge-text");
    if (st.valid) {
      badge.className = "lic-btn valid";
      const tag = nhatOk && mxOk ? "Cả 2 Key" : nhatOk ? "Nhật Drama" : "Ông Già Mexico";
      badgeTxt.textContent = `Bản quyền: ${tag} (Còn ${st.days_remaining || 0} ngày)`;
    } else {
      badge.className = "lic-btn locked";
      badgeTxt.textContent = "Bản quyền: 🔒 Chưa kích hoạt";
    }
    const msgText = st.message || "";
    const msgColor = st.valid ? "#6ee7b7" : "#fca5a5";
    $("license-modal-msg").textContent = msgText;
    $("license-modal-msg").style.color = msgColor;
    if ($("gate-msg")) {
      $("gate-msg").textContent = msgText;
      $("gate-msg").style.color = msgColor;
    }
    syncLockGateUI();
  }

  async function refreshStateAndLicense() {
    try {
      const r = await fetch("/api/studio/state");
      const d = await r.json();
      if (d.license) lastLicense = d.license;
      if (d.active_channel) activeChannel = d.active_channel;
      if (d.license) renderLicenseStatus(d.license);
      if (d.active_channel) renderChannelUI(d.active_channel);
    } catch (_) {}
  }

  async function refreshLicenseOnly() {
    try {
      const r = await fetch("/api/license/status");
      const st = await r.json();
      renderLicenseStatus(st);
    } catch (_) {}
  }

  async function switchChannel(ch) {
    renderChannelUI(ch);
    try {
      const r = await fetch("/api/studio/switch-channel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ channel_key: ch }),
      });
      const d = await r.json();
      if (d.license) renderLicenseStatus(d.license);
    } catch (_) {}
  }

  function openLicenseModal(customMsg = "") {
    if (!isChannelUnlocked(activeChannel)) {
      if ($("gate-msg") && customMsg) {
        $("gate-msg").textContent = customMsg;
        $("gate-msg").style.color = "#fca5a5";
      }
      if ($("gate-key-input")) $("gate-key-input").focus();
      refreshLicenseOnly();
      return;
    }
    $("license-modal").classList.add("open");
    if (customMsg) {
      $("license-modal-msg").textContent = customMsg;
      $("license-modal-msg").style.color = "#fca5a5";
    }
    refreshLicenseOnly();
  }

  function closeLicenseModal(force = false) {
    if (!force && !isChannelUnlocked(activeChannel)) return;
    $("license-modal").classList.remove("open");
  }

  async function copyHwid(msgEl) {
    const text = ($("lic-hwid-display") && $("lic-hwid-display").textContent.trim()) || "";
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      if (msgEl) {
        msgEl.textContent = "✅ Đã copy Mã Máy: " + text;
        msgEl.style.color = "#6ee7b7";
      }
    } catch (_) {}
  }

  async function activateKey(inputEl, msgEl, btnEl) {
    const key = ((inputEl && inputEl.value) || "").trim();
    if (!key) {
      if (msgEl) {
        msgEl.textContent = "⚠️ Vui lòng dán Key bản quyền trước khi kích hoạt.";
        msgEl.style.color = "#fcd34d";
      }
      return;
    }
    const origLabel = btnEl ? btnEl.textContent : "";
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = "⏳ Đang xác thực...";
    }
    try {
      const r = await fetch("/api/license/activate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ license_key: key }),
      });
      const d = await r.json();
      if (!r.ok) {
        if (msgEl) {
          msgEl.textContent = d.detail || "Kích hoạt thất bại!";
          msgEl.style.color = "#fca5a5";
        }
        return;
      }
      if (inputEl) inputEl.value = "";
      renderLicenseStatus(d);
      setTimeout(() => closeLicenseModal(false), 700);
    } catch (e) {
      if (msgEl) {
        msgEl.textContent = "Lỗi kết nối: " + (e && e.message ? e.message : e);
        msgEl.style.color = "#fca5a5";
      }
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = origLabel;
      }
    }
  }

  $("btn-switch-ch-nhat_drama").addEventListener("click", () => switchChannel("nhat_drama"));
  $("btn-switch-ch-padre_mx").addEventListener("click", () => switchChannel("padre_mx"));
  $("btn-open-license-modal").addEventListener("click", () => openLicenseModal());
  $("btn-banner-open-lic").addEventListener("click", () => openLicenseModal());
  $("btn-close-license-modal").addEventListener("click", () => closeLicenseModal(false));

  $("btn-copy-hwid").addEventListener("click", () => copyHwid($("license-modal-msg")));
  if ($("btn-gate-copy-hwid")) {
    $("btn-gate-copy-hwid").addEventListener("click", () => copyHwid($("gate-msg")));
  }

  $("btn-activate-license").addEventListener("click", () =>
    activateKey($("license-key-input"), $("license-modal-msg"), $("btn-activate-license"))
  );
  if ($("btn-gate-activate")) {
    $("btn-gate-activate").addEventListener("click", () =>
      activateKey($("gate-key-input"), $("gate-msg"), $("btn-gate-activate"))
    );
  }
  ["license-key-input", "gate-key-input"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        if (id === "gate-key-input") {
          activateKey(el, $("gate-msg"), $("btn-gate-activate"));
        } else {
          activateKey(el, $("license-modal-msg"), $("btn-activate-license"));
        }
      }
    });
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("license-modal").classList.contains("open")) {
      closeLicenseModal(false);
    }
  });

  window.StudioHost = {
    onLicenseForbidden(detail, ch) {
      refreshLicenseOnly();
      openLicenseModal(detail || `Chưa kích hoạt Key cho kênh ${ch}!`);
    },
    refreshLicenseOnly,
  };

  let hostUpdateBusy = false;

  async function loadHostVersionAndCheck(force = false, isManual = false) {
    const btn = $("btn-host-update");
    const lbl = $("host-update-text");
    if (hostUpdateBusy || !btn || !lbl) return;
    try {
      if (!force && !isManual) {
        const stRes = await fetch("/api/update/status?_t=" + Date.now(), { cache: "no-store" });
        if (stRes.ok) {
          const stInfo = await stRes.json();
          if (stInfo.version) lbl.textContent = stInfo.version;
        }
      }
      const chkRes = await fetch(`/api/update/check?force=${force ? "true" : "false"}&_t=${Date.now()}`, { cache: "no-store" });
      if (!chkRes.ok) return;
      const info = await chkRes.json();
      const curVer = info.current_version || lbl.textContent || "V2.1.2";
      const newVer = info.latest_version || curVer;
      if (info.update_available) {
        lbl.textContent = `🚀 Cập nhật ${newVer}`;
        btn.style.borderColor = "#f59e0b";
        btn.style.color = "#fde047";
      } else {
        lbl.textContent = curVer;
        btn.style.borderColor = "#334155";
        btn.style.color = "#e2e8f0";
      }
      if (!isManual) return;

      if (info.success === false && info.error) {
        alert(`⚠️ Không thể kiểm tra cập nhật GitHub:\n${info.error}`);
        return;
      }
      const promptMsg = info.update_available
        ? `🚀 Đã có bản mới [${newVer}] (Build #${info.latest_build})!\nBản hiện tại: ${curVer} (Build #${info.current_build})\n\n${info.changelog || ""}\n\nBạn có muốn tải bản mới, đóng ứng dụng và tự khởi động lại không?`
        : `✅ Ứng dụng đang ở bản ${curVer} (Build #${info.current_build}).\n\nBạn có muốn tải và đồng bộ lại toàn bộ mã nguồn từ GitHub [${info.repo}] ngay không?`;
      if (!confirm(promptMsg)) return;

      hostUpdateBusy = true;
      btn.disabled = true;
      lbl.textContent = "⏳ Đang cập nhật...";
      const applyRes = await fetch("/api/update/apply?restart=true", { method: "POST" });
      const rawText = await applyRes.text();
      let applyData = {};
      try {
        applyData = rawText ? JSON.parse(rawText) : {};
      } catch (_) {
        applyData = { success: false, error: rawText ? rawText.slice(0, 180) : `HTTP ${applyRes.status}` };
      }
      if (!applyRes.ok || !applyData.success) {
        alert(`❌ Cập nhật thất bại: ${(applyData && applyData.error) || `HTTP ${applyRes.status}`}`);
        hostUpdateBusy = false;
        btn.disabled = false;
        lbl.textContent = curVer;
        return;
      }
      lbl.textContent = "🔄 Đang khởi động lại...";
      setTimeout(() => {
        let tries = 0;
        const timer = setInterval(async () => {
          tries += 1;
          try {
            const ping = await fetch("/api/update/status?_t=" + Date.now(), { cache: "no-store" });
            if (ping.ok) {
              clearInterval(timer);
              window.location.replace("/?v=" + Date.now());
            }
          } catch (_) {}
          if (tries > 40) {
            clearInterval(timer);
            window.location.replace("/?v=" + Date.now());
          }
        }, 800);
      }, 2000);
    } catch (e) {
      hostUpdateBusy = false;
      if (btn) btn.disabled = false;
      if (lbl && lbl.textContent && lbl.textContent.includes("Đang cập nhật")) {
        lbl.textContent = "Cập nhật";
      }
      if (isManual) alert("❌ Lỗi cập nhật OTA: " + (e && e.message ? e.message : e));
    } finally {
      if (!hostUpdateBusy && btn) btn.disabled = false;
    }
  }

  if ($("btn-host-update")) {
    $("btn-host-update").addEventListener("click", () => loadHostVersionAndCheck(true, true));
  }

  refreshStateAndLicense();
  setTimeout(() => loadHostVersionAndCheck(false, false), 1200);
  setInterval(refreshLicenseOnly, 3000);
  window.addEventListener("focus", refreshLicenseOnly);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshLicenseOnly();
  });
})();
