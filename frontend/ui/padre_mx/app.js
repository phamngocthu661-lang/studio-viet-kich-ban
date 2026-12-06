(() => {
  const $ = (id) => document.getElementById(id);

  async function api(url, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Có lỗi xảy ra");
    return data;
  }

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(btn.dataset.tab).classList.add("active");
      if (btn.dataset.tab === "tab-writer") { refreshIdeas(); poll(); }
      if (btn.dataset.tab === "tab-cluster") refreshCluster();
      if (btn.dataset.tab === "tab-title-engine") refreshTitleArchive();
    });
  });

  // Topbar & Chrome
  $("btn-show-chrome").addEventListener("click", () => api("/api/chrome/toggle-visibility", "POST", { visible: true }).catch((e) => alert(e.message)));
  $("btn-hide-chrome").addEventListener("click", () => api("/api/chrome/toggle-visibility", "POST", { visible: false }).catch((e) => alert(e.message)));
  $("btn-sweep-tabs").addEventListener("click", () => api("/api/chrome/sweep-tabs", "POST", {}).catch((e) => alert(e.message)));
  $("btn-open-sent-dir").addEventListener("click", () => api("/api/cluster/open-dir", "POST", { kind: "sent" }).catch((e) => alert(e.message)));
  $("btn-open-projects-dir").addEventListener("click", () => api("/api/cluster/open-dir", "POST", { kind: "projects" }).catch((e) => alert(e.message)));
  $("btn-open-classify").addEventListener("click", () => api("/api/cluster/open-dir", "POST", { kind: "classify" }).catch((e) => alert(e.message)));

  document.querySelectorAll("[data-gpt]").forEach((b) => {
    b.addEventListener("click", () => api("/api/chatgpt/open-login", "POST", { acc_id: b.dataset.gpt }).then(refreshAccounts).catch((e) => alert(e.message)));
  });
  document.querySelectorAll("[data-gem]").forEach((b) => {
    b.addEventListener("click", () => api("/api/gemini/open-login", "POST", { acc_id: b.dataset.gem }).then(refreshAccounts).catch((e) => alert(e.message)));
  });

  async function refreshAccounts() {
    try {
      const data = await api("/api/accounts/status");
      const gpt = (data.chatgpt && data.chatgpt.accounts) || {};
      for (let i = 1; i <= 5; i++) {
        const aid = `acc_${i}`;
        const dot = $(`dot-gpt-${i}`);
        const st = gpt[aid];
        if (!dot || !st) continue;
        dot.className = "dot" + (st.cooldown_remaining_sec > 0 ? " limit" : st.logged_in ? " on" : "");
        const btn = dot.closest("button");
        const realEm = (st.user_email || (st.logged_in ? st.email : "") || "").trim();
        if (btn) {
          btn.title = st.logged_in
            ? `GPT #${i}: ${realEm || "Đã đăng nhập"}${st.cooldown_remaining_sec > 0 ? ` (Nghỉ limit ${st.cooldown_remaining_sec}s)` : ""}`
            : `GPT #${i}: ${st.email || "Chưa đăng nhập"} (Bấm để mở Chrome đăng nhập)`;
        }
        [$("sel-acc-web"), $("te-cg-acc")].forEach((sel) => {
          if (!sel) return;
          const opt = sel.querySelector(`option[value="${aid}"]`);
          if (!opt) return;
          const baseLbl = sel.id === "te-cg-acc" ? `Acc #${i}` : `Nick #${i}`;
          opt.textContent = st.logged_in && realEm ? `${baseLbl} (${realEm})` : baseLbl;
        });
      }
      const gem = (data.gemini && data.gemini.accounts) || {};
      for (let i = 1; i <= 5; i++) {
        const dotG = $(`dot-gem-${i}`);
        const stG = gem[`gemini_${i}`];
        if (dotG && stG) dotG.className = "dot" + (stG.cooldown_remaining_sec > 0 ? " limit" : stG.logged_in ? " on" : "");
      }
    } catch (_) {}
  }

  // Tab 1: Ideas & Config
  let ideasCache = [];
  let lastAdasStateMX = null;

  async function loadWfConfig() {
    try {
      const cfg = await api("/api/projects/config");
      $("chk-manual-approval").checked = !!cfg.require_manual_outline_approval;
      $("chk-qa-step5").checked = !!cfg.run_qa_step5;
      $("chk-green-only").checked = cfg.generate_green_only_on_write !== false;
      if ($("chk-auto-extract-d1-d10")) $("chk-auto-extract-d1-d10").checked = cfg.auto_extract_d1_d10_web !== false;
      $("num-tabs-per-acc").value = cfg.tabs_per_account || 3;
      $("num-max-projects").value = cfg.max_projects_per_account || 10;
    } catch (_) {}
  }

  $("btn-save-wf-cfg").addEventListener("click", async () => {
    try {
      await api("/api/projects/config", "POST", {
        require_manual_outline_approval: $("chk-manual-approval").checked,
        run_qa_step5: $("chk-qa-step5").checked,
        generate_green_only_on_write: $("chk-green-only").checked,
        auto_extract_d1_d10_web: $("chk-auto-extract-d1-d10") ? $("chk-auto-extract-d1-d10").checked : true,
        tabs_per_account: Number($("num-tabs-per-acc").value || 3),
        max_projects_per_account: Number($("num-max-projects").value || 10),
      });
      alert("Đã lưu cấu hình Workflow & Công tắc QA/Nền xanh!");
    } catch (e) {
      alert(e.message);
    }
  });

  const selectedIdeaIdsSet = new Set();
  const selectedTab2OutlineIds = new Set();

  function _syncMasterCheckboxMX(masterEl, itemEls) {
    if (!masterEl) return;
    const enabled = Array.from(itemEls || []).filter((c) => !c.disabled);
    if (!enabled.length) {
      masterEl.checked = false;
      masterEl.indeterminate = false;
      return;
    }
    const checkedCnt = enabled.filter((c) => c.checked).length;
    masterEl.checked = checkedCnt > 0 && checkedCnt === enabled.length;
    masterEl.indeterminate = checkedCnt > 0 && checkedCnt < enabled.length;
  }

  function updateIdeasSelUIMX() {
    const validIds = new Set(ideasCache.map((x) => String(x.ma_id || "")));
    Array.from(selectedIdeaIdsSet).forEach((id) => {
      if (!validIds.has(id)) selectedIdeaIdsSet.delete(id);
    });
    const selSz = selectedIdeaIdsSet.size;
    if ($("ideas-sel-count")) $("ideas-sel-count").textContent = String(selSz);
    if ($("ideas-sel-dist-count")) $("ideas-sel-dist-count").textContent = String(selSz);
    _syncMasterCheckboxMX($("chk-all-ideas"), document.querySelectorAll("#ideas-tbody .idea-chk"));
  }

  function updateTab2SelUIMX() {
    const cnt = selectedTab2OutlineIds.size;
    if ($("tab2-sel-count")) $("tab2-sel-count").textContent = String(cnt);
    if ($("tab2-sel-btn-cnt")) $("tab2-sel-btn-cnt").textContent = String(cnt);
    _syncMasterCheckboxMX($("chk-all-tab2-outlines"), document.querySelectorAll("#cluster-tbody .tab2-ol-chk"));
  }

  async function batchApproveOutlineIdsMX(maIds, approved) {
    const clean = Array.from(new Set((maIds || []).map((x) => String(x || "").trim()).filter(Boolean)));
    if (!clean.length) return;
    await api("/api/adas/approve-outline", "POST", { ma_ids: clean, approved: !!approved });
    const acted = new Set(clean);
    clean.forEach((id) => {
      selectedIdeaIdsSet.delete(id);
      selectedTab2OutlineIds.delete(id);
    });
    if (latestOutlineReport) {
      for (const k of ["chi_tiet_bai", "items"]) {
        if (Array.isArray(latestOutlineReport[k])) {
          latestOutlineReport[k].forEach((r) => {
            if (acted.has(String(r.ma_id || "").trim())) r.approved_for_script = !!approved;
          });
        }
      }
    }
    if (Array.isArray(latestOutlineItemsInKho)) {
      latestOutlineItemsInKho.forEach((r) => {
        if (acted.has(String(r.ma_id || "").trim())) r.approved_for_script = !!approved;
      });
    }
    await Promise.all([refreshIdeas(), refreshCluster()]);
    updateIdeasSelUIMX();
    updateTab2SelUIMX();
  }

  function selectedIdeaIds() {
    if (selectedIdeaIdsSet.size > 0) return Array.from(selectedIdeaIdsSet);
    return Array.from(document.querySelectorAll(".idea-chk:checked")).map((c) => c.value);
  }

  async function refreshIdeas() {
    try {
      const data = await api("/api/adas/ideas");
      ideasCache = data.ideas || [];
      $("ideas-count").textContent = ideasCache.length;
      renderIdeas();
    } catch (_) {}
  }

  let latestOutlineItemsInKho = [];

  function updateIdeasLiveBannerMX(cntRunning, cntOutlineReady, adState) {
    const banner = $("ideas-live-banner");
    if (!banner) return;
    if ((adState && adState.running) || cntRunning > 0) {
      const runIds = ideasCache.filter((x) => x.status === "RUNNING").map((x) => x.ma_id).filter(Boolean);
      const idsTag = runIds.length ? ` (${runIds.slice(0, 8).join(", ")}${runIds.length > 8 ? "..." : ""})` : "";
      const curId = adState && adState.current_ma_id ? `<strong>${escapeHtml(adState.current_ma_id)}</strong> · ` : "";
      const msgTxt = escapeHtml((adState && (adState.message || adState.current_step)) || "Đang xử lý...");
      banner.classList.remove("hidden");
      banner.style.borderColor = "#3b82f6";
      banner.style.background = "rgba(37, 99, 235, 0.14)";
      banner.style.color = "#dbeafe";
      banner.innerHTML = `⏳ <strong>Đang chạy (${cntRunning} mã${escapeHtml(idsTag)})</strong>: ${curId}${msgTxt} <span class="muted">· Tự cập nhật mỗi 2.2s</span> <button class="btn-blue" id="btn-banner-show-running-mx" type="button" style="margin-left:8px; padding:2px 8px; font-size:11px;">⏳ Xem đang chạy</button>`;
      const jumpBtn = $("btn-banner-show-running-mx");
      if (jumpBtn) jumpBtn.addEventListener("click", () => { if ($("ideas-filter")) { $("ideas-filter").value = "running_now"; renderIdeas(); } });
      return;
    }
    if (cntOutlineReady > 0) {
      banner.classList.remove("hidden");
      banner.style.borderColor = "#f59e0b";
      banner.style.background = "rgba(245, 158, 11, 0.12)";
      banner.style.color = "#fef3c7";
      banner.innerHTML = `🧩 Hiện có <strong>${cntOutlineReady} dự án Đã Xong Dàn Ý</strong> chưa viết Kịch bản — bấm <strong>Xem</strong> hoặc tích chọn rồi bấm <strong>✅ Duyệt Dàn Ý Đã Chọn</strong> / sang Tab 2 Check Trùng Dàn Ý.`;
      return;
    }
    banner.classList.add("hidden");
  }

  function setIdeasFilterMX(val) {
    if ($("ideas-filter")) $("ideas-filter").value = val;
    document.querySelectorAll("#ideas-pool-bar [data-ideas-pool]").forEach((b) => {
      b.classList.toggle("btn-blue", b.dataset.ideasPool === val);
    });
    renderIdeas();
  }

  function renderIdeas() {
    const f = $("ideas-filter").value;
    document.querySelectorAll("#ideas-pool-bar [data-ideas-pool]").forEach((b) => {
      b.classList.toggle("btn-blue", b.dataset.ideasPool === f);
    });
    const cntPending = ideasCache.filter((it) => !it.has_script).length;
    const cntRunning = ideasCache.filter((it) => it.status === "RUNNING").length;
    const cntOutlineReady = ideasCache.filter((it) => !!it.has_outline && !it.has_script).length;
    const cntScriptDone = ideasCache.filter((it) => !!it.has_script).length;
    if ($("ideas-cnt-all")) $("ideas-cnt-all").textContent = String(ideasCache.length);
    if ($("ideas-cnt-pending")) $("ideas-cnt-pending").textContent = String(cntPending);
    if ($("ideas-cnt-running")) $("ideas-cnt-running").textContent = String(cntRunning);
    if ($("ideas-cnt-outline-done")) $("ideas-cnt-outline-done").textContent = String(cntOutlineReady);
    if ($("ideas-cnt-script-done")) $("ideas-cnt-script-done").textContent = String(cntScriptDone);
    updateIdeasLiveBannerMX(cntRunning, cntOutlineReady, lastAdasStateMX);

    const _ideaRankMX = (it) => {
      if (it.status === "RUNNING") return 0;
      if (!it.has_outline && !it.has_script) return 1;
      if (it.has_outline && !it.has_script) return 2;
      return 3;
    };
    const rows = ideasCache.filter((it) => {
      if (f === "running_now") return it.status === "RUNNING";
      if (f === "outline_ready") return !!it.has_outline && !it.has_script;
      if (f === "script_done") return !!it.has_script;
      if (f === "done") return !!(it.has_script && it.has_seo);
      if (f === "approved") return !!it.approved_for_script && !it.has_script;
      if (f === "queue_pending") return !it.has_script;
      return true;
    }).slice().sort((a, b) => _ideaRankMX(a) - _ideaRankMX(b));

    if (!rows.length) {
      $("ideas-tbody").innerHTML = '<tr><td colspan="9" class="muted">Không có dự án nào khớp bộ lọc.</td></tr>';
      updateIdeasSelUIMX();
      return;
    }
    $("ideas-tbody").innerHTML = rows.map((it) => {
      const mid = String(it.ma_id || "");
      const isRun = it.status === "RUNNING";
      const rowStyle = isRun ? ' style="background:rgba(56,189,248,0.09);"' : (it.has_outline && !it.has_script ? ' style="background:rgba(16,185,129,0.05);"' : "");
      const olPill = isRun && !it.has_outline
        ? '<span class="pill warn">⏳ Đang viết DY</span>'
        : `<span class="pill ${it.has_outline ? "ok" : "warn"}">${it.has_outline ? "🧩 Đã xong DY" : "Chưa"}</span>`;
      const stepLine = it.current_step
        ? `<div style="font-size:11px; color:${isRun ? "#7dd3fc" : (it.has_outline && !it.has_script ? "#6ee7b7" : "var(--muted)")}; margin-top:2px;">${escapeHtml(it.current_step)}</div>`
        : "";
      const projDead = it.bound_cg_project_id && (it.bound_project_health === "DEAD_ACCOUNT" || it.bound_project_health === "INACCESSIBLE" || it.bound_project_health === "IDENTITY_CHANGED" || it.bound_project_usable === false);
      const deadTag = it.bound_project_health === "INACCESSIBLE" ? "404" : (it.bound_project_health === "IDENTITY_CHANGED" ? "Đổi Email" : "Nick Out");
      const ownerTag = it.bound_owner_email ? ` (${it.bound_owner_email})` : "";
      const projBadge = it.bound_cg_project_id
        ? (projDead
            ? `<div style="margin-top:3px;"><span class="pill bad" style="font-size:11px;" title="${escapeHtml(it.bound_project_health_reason || "Nick đã Out")}">⚠️ ${escapeHtml(it.bound_acc_id || "")} (${escapeHtml(deadTag)})</span> <button onclick="window.StudioProjectHealthUI && window.StudioProjectHealthUI.cleanupSingle('${escapeHtml(mid)}')" title="Gỡ link Project cũ khỏi mã này để viết tiếp trên Nick/Email mới" type="button" style="padding:1px 6px; font-size:11px;">🧹 Gỡ</button></div>`
            : `<div style="margin-top:3px;"><a href="${escapeHtml(it.bound_cg_project_url || "#")}" target="_blank" class="pill ok" style="text-decoration:none; font-size:11px;" title="${escapeHtml((it.bound_project_health_reason || ("Project riêng: " + (it.bound_cg_project_id || ""))) + ownerTag)}">📁 ${escapeHtml(it.bound_acc_id || "")}${ownerTag ? ` (${escapeHtml(it.bound_owner_email)})` : ""} · ${escapeHtml(it.bound_project_name || it.bound_cg_project_id)}</a></div>`)
        : "";
      const distBadge = it.assigned_channel_name
        ? `<div style="margin-top:3px;"><span class="pill ok" style="font-size:11px;" title="Đã phân bổ ${escapeHtml(it.assigned_group_label || "")} lúc ${escapeHtml(it.assigned_at || "")}">📺 ${escapeHtml(it.assigned_channel_name)}</span></div>`
        : (it.outline_cluster_id
            ? `<div style="margin-top:3px;"><span class="pill bad" style="font-size:11px;" title="Thuộc Cụm >30%: ${escapeHtml(it.outline_cluster_id)}">🧩 ${escapeHtml(it.outline_cluster_id.slice(0, 20))}</span></div>`
            : (it.has_script ? '<div style="margin-top:3px;"><span class="pill warn" style="font-size:11px;" title="Chưa vào Cụm >30% — đang giữ ở Kho Chờ Nhóm">⏳ Chờ nhóm ≤30%</span></div>' : ""));
      const approveAct = !it.approved_for_script
        ? `<button class="btn-purple" onclick="window._appApprove('${escapeHtml(mid)}')">Duyệt</button>`
        : (!it.has_script ? `<button onclick="window._appUnapprove('${escapeHtml(mid)}')" title="Hoàn về chờ duyệt">Hoàn</button>` : "");
      return `
      <tr${rowStyle}>
        <td><input type="checkbox" class="idea-chk" value="${escapeHtml(mid)}" ${selectedIdeaIdsSet.has(mid) ? "checked" : ""} /></td>
        <td><strong>${escapeHtml(mid)}</strong></td>
        <td>
          <div>${escapeHtml((it.locked_title || it.draft_title_ja || "").slice(0, 95))}</div>
          ${stepLine}${projBadge}${distBadge}
        </td>
        <td>${olPill}</td>
        <td><span class="pill ${it.approved_for_script ? "ok" : "warn"}">${it.approved_for_script ? "Đã duyệt" : "Chờ duyệt"}</span></td>
        <td><span class="pill ${it.has_script ? "ok" : "warn"}">${it.has_script ? (it.pure_chars || "Xong") : "Chưa"}</span></td>
        <td><span class="pill ${it.has_seo ? "ok" : "warn"}">${it.has_seo ? "Xong" : "Chưa"}</span></td>
        <td><span class="pill ${it.has_green ? "ok" : "warn"}">${it.has_green ? "9:16 OK" : "Chưa"}</span></td>
        <td class="row">
          ${approveAct}
          <button onclick="window._appDetail('${escapeHtml(mid)}')">Xem</button>
          <button onclick="window._appOpen('${escapeHtml(mid)}')">Mở</button>
          <button class="btn-red" onclick="window._appDel('${escapeHtml(mid)}')">Xóa</button>
        </td>
      </tr>`;
    }).join("");
    $("ideas-tbody").querySelectorAll(".idea-chk").forEach((chk) => {
      chk.addEventListener("change", () => {
        const v = String(chk.value || "").trim();
        if (chk.checked) selectedIdeaIdsSet.add(v);
        else selectedIdeaIdsSet.delete(v);
        updateIdeasSelUIMX();
      });
    });
    updateIdeasSelUIMX();
  }

  window._appApprove = async (mid) => { try { await batchApproveOutlineIdsMX([mid], true); } catch (e) { alert(e.message); } };
  window._appUnapprove = async (mid) => { try { await batchApproveOutlineIdsMX([mid], false); } catch (e) { alert(e.message); } };
  window._appOpen = async (mid) => { await api("/api/cluster/open-dir", "POST", { ma_id: mid }); };
  window._appDel = async (mid) => { if (confirm("Xóa dự án " + mid + "?")) { await api(`/api/adas/ideas/${mid}`, "DELETE"); refreshIdeas(); } };
  window._appDetail = async (mid) => {
    try {
      const d = await api(`/api/adas/project-detail/${mid}`);
      $("modal-title").textContent = `Chi tiết ${mid}`;
      $("modal-outline").textContent = d.step3_output || "(Chưa có dàn ý)";
      $("modal-script").textContent = (d.script_clean || "(Chưa có kịch bản)").slice(0, 12000);
      $("modal-seo").textContent = d.seo_pack || "(Chưa có SEO)";
      if (d.has_green && d.green_thumb_url) {
        $("modal-green-wrap").style.display = "block";
        $("modal-green-img").src = d.green_thumb_url + "?t=" + Date.now();
      } else {
        $("modal-green-wrap").style.display = "none";
      }
      $("detail-modal").classList.add("open");
    } catch (e) { alert(e.message); }
  };
  $("modal-close").addEventListener("click", () => $("detail-modal").classList.remove("open"));
  $("ideas-filter").addEventListener("change", renderIdeas);
  document.querySelectorAll("#ideas-pool-bar [data-ideas-pool]").forEach((b) => {
    b.addEventListener("click", () => setIdeasFilterMX(b.dataset.ideasPool));
  });
  if ($("btn-select-done-scripts")) {
    $("btn-select-done-scripts").addEventListener("click", () => {
      const byMid = new Map(ideasCache.map((x) => [String(x.ma_id || ""), x]));
      if ($("ideas-filter") && $("ideas-filter").value !== "script_done" && $("ideas-filter").value !== "all") {
        setIdeasFilterMX("script_done");
      }
      let picked = 0;
      document.querySelectorAll("#ideas-tbody .idea-chk").forEach((c) => {
        const mid = String(c.value || "").trim();
        const it = byMid.get(mid);
        if (it && !!it.has_script) {
          c.checked = true;
          selectedIdeaIdsSet.add(mid);
          picked++;
        }
      });
      updateIdeasSelUIMX();
      if (!picked) alert("Chưa có kịch bản nào viết xong để tích chọn.");
    });
  }
  if ($("btn-send-selected-to-dist")) {
    $("btn-send-selected-to-dist").addEventListener("click", () => {
      const doneIds = Array.from(selectedIdeaIdsSet).filter((mid) => {
        const it = ideasCache.find((x) => x.ma_id === mid);
        return it && !!it.has_script;
      });
      if (!doneIds.length) {
        alert("Hãy tích chọn ít nhất 1 mã Đã Viết Xong Kịch Bản (hoặc bấm '☑️ Chọn KB Xong') trước!");
        return;
      }
      const tabCls = document.querySelector('.tab-btn[data-tab="tab-cluster"]');
      if (tabCls) tabCls.click();
      setTimeout(() => {
        if (window.StudioDistUI) window.StudioDistUI.preselectIdsFromTab1(doneIds);
      }, 180);
    });
  }
  $("chk-all-ideas").addEventListener("change", (e) => {
    const checked = !!e.target.checked;
    document.querySelectorAll("#ideas-tbody .idea-chk").forEach((c) => {
      c.checked = checked;
      const v = String(c.value || "").trim();
      if (checked) selectedIdeaIdsSet.add(v);
      else selectedIdeaIdsSet.delete(v);
    });
    updateIdeasSelUIMX();
  });

  if ($("btn-select-clean-ideas")) {
    $("btn-select-clean-ideas").addEventListener("click", () => {
      const byMid = new Map(ideasCache.map((x) => [String(x.ma_id || ""), x]));
      let picked = 0;
      document.querySelectorAll("#ideas-tbody .idea-chk").forEach((c) => {
        const mid = String(c.value || "").trim();
        const it = byMid.get(mid);
        const okClean = !!it && !it.has_script && !!it.has_outline && it.outline_pass !== false && !it.approved_for_script;
        if (okClean) {
          c.checked = true;
          selectedIdeaIdsSet.add(mid);
          picked++;
        }
      });
      updateIdeasSelUIMX();
      if (!picked) alert("Không có mã Dàn Ý Đạt nào đang chờ duyệt trong bộ lọc hiện tại.");
    });
  }

  $("btn-save-ideas").addEventListener("click", async () => {
    const raw = $("input-raw-ideas").value.trim();
    if (!raw) return alert("Chưa nhập tiêu đề.");
    try {
      const res = await api("/api/adas/save-idea", "POST", { raw_text: raw, require_approval: $("chk-manual-approval").checked });
      $("input-raw-ideas").value = "";
      refreshIdeas();
      alert(`Đã lưu ${res.saved_count} dự án!`);
    } catch (e) { alert(e.message); }
  });

  $("btn-clear-ideas").addEventListener("click", async () => {
    if (confirm("Dọn sạch danh sách hiển thị?")) { await api("/api/adas/clear-all", "POST"); refreshIdeas(); }
  });

  $("btn-run-outlines").addEventListener("click", async () => {
    try {
      await api("/api/adas/run-outlines", "POST", {
        ma_ids: selectedIdeaIds(),
        ai_provider: $("sel-ai-provider").value,
        preferred_acc_id: ($("sel-acc-web") && $("sel-acc-web").value) || null,
        only_outline: true,
      });
      await refreshIdeas();
      if ($("ideas-filter") && !["all", "queue_pending", "running_now"].includes($("ideas-filter").value)) {
        $("ideas-filter").value = "running_now";
        renderIdeas();
      }
      poll();
    } catch (e) { alert(e.message); }
  });

  $("btn-approve-selected").addEventListener("click", async () => {
    const ids = selectedIdeaIds();
    if (!ids.length) return alert("Hãy tích chọn các dự án cần duyệt.");
    if (!confirm(`Xác nhận duyệt viết Kịch bản cho ${ids.length} mã đã chọn (${ids.slice(0, 12).join(", ")}${ids.length > 12 ? "..." : ""})?`)) return;
    try {
      await batchApproveOutlineIdsMX(ids, true);
    } catch (e) { alert(e.message); }
  });
  if ($("btn-unapprove-selected")) {
    $("btn-unapprove-selected").addEventListener("click", async () => {
      const ids = selectedIdeaIds();
      if (!ids.length) return alert("Hãy tích chọn các dự án cần hoàn về chờ duyệt.");
      try {
        await batchApproveOutlineIdsMX(ids, false);
      } catch (e) { alert(e.message); }
    });
  }

  $("btn-run-clean").addEventListener("click", async () => {
    try {
      await api("/api/adas/run-clean-outlines", "POST", {
        ma_ids: selectedIdeaIds(),
        ai_provider: $("sel-ai-provider").value,
        preferred_acc_id: ($("sel-acc-web") && $("sel-acc-web").value) || null,
        require_approval: $("chk-manual-approval").checked,
        run_qa_step5: $("chk-qa-step5").checked,
        generate_green_only: $("chk-green-only").checked,
      });
      await refreshIdeas();
      poll();
    } catch (e) { alert(e.message); }
  });

  $("btn-stop-adas").addEventListener("click", () => api("/api/adas/stop", "POST"));

  // Helper chống XSS khi đổ HTML từ dữ liệu báo cáo
  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function openFolder(pathVal = "", kind = "", maId = "") {
    return api("/api/cluster/open-dir", "POST", { path: pathVal, kind, ma_id: maId }).catch((e) => alert(e.message));
  }

  // Tab 2: 9router & Cluster (Đầy đủ 3 khung <=20%, 21-35%, >35% & Check Dàn Ý <=30%)
  let latestClusterReport = null;
  let latestOutlineReport = null;
  let latestOutlineVsScript = null;
  let activeClusterFilter = "all";
  let outlineSplitDir = "";

  function setActiveClusterFilter(filterKey) {
    activeClusterFilter = filterKey || "all";
    document.querySelectorAll("[data-cfilter]").forEach((btn) => {
      btn.classList.toggle("btn-blue", btn.dataset.cfilter === activeClusterFilter);
    });
    document.querySelectorAll("[data-cfilter-card]").forEach((card) => {
      card.classList.toggle("active", card.dataset.cfilterCard === activeClusterFilter);
    });
    if (window.StudioDistUI) {
      window.StudioDistUI.setStatsTab(activeClusterFilter === "outline_report" || activeClusterFilter === "outlines_in_kho" ? "outline" : "script");
    }
    renderClusterTable();
  }

  function _getActiveModelValue() {
    const typed = ($("nr-model-input") && $("nr-model-input").value || "").trim();
    return typed || ($("nr-model") && $("nr-model").value) || "auto";
  }

  function _updateRotatorPillMX(st) {
    const pill = $("nr-rotator-pill");
    if (!pill) return;
    if (!st) { pill.classList.add("hidden"); return; }
    const healthy = Array.isArray(st.healthy_models) ? st.healthy_models : [];
    const active = st.active_model || healthy[0] || "";
    const cooled = st.cooled_count || 0;
    if (!active && !cooled && !st.total_catalog) {
      pill.classList.add("hidden");
      return;
    }
    pill.classList.remove("hidden");
    pill.textContent = active
      ? `Chạy: ${active} (${healthy.length} sống${cooled ? ` · ${cooled} nghỉ` : ""})`
      : `${st.total_catalog || 0} model (${cooled} tạm nghỉ)`;
  }

  function _readMaxClusterSizeFromUI() {
    const raw = $("inp-max-cluster-size") ? $("inp-max-cluster-size").value : "50";
    if (raw === "" || raw === undefined || raw === null) return 50;
    const n = parseInt(raw, 10);
    return Number.isFinite(n) ? Math.max(0, Math.min(5000, n)) : 50;
  }

  function _readNineRouterPayloadFromUI() {
    return {
      base_url: $("nr-base-url").value,
      api_key: $("nr-api-key").value,
      model: _getActiveModelValue(),
      workers: Number($("nr-workers").value || 3),
      provider_mode: ($("nr-provider-mode") && $("nr-provider-mode").value) || "9router",
      prefilter_mode: ($("sel-cluster-mode") && $("sel-cluster-mode").value) || "hybrid",
      top_k: Math.max(4, Math.min(50, parseInt(($("inp-top-k") && $("inp-top-k").value) || "16", 10) || 16)),
      batch_size: Math.max(2, Math.min(16, parseInt(($("inp-batch-size") && $("inp-batch-size").value) || "8", 10) || 8)),
      core_lock_pct: Math.max(35, Math.min(80, parseFloat(($("inp-core-lock") && $("inp-core-lock").value) || "50") || 50)),
      max_cluster_size: _readMaxClusterSizeFromUI(),
      auto_rotate: $("chk-nr-auto-rotate") ? $("chk-nr-auto-rotate").checked : true,
      auto_fallback_web: $("chk-nr-auto-fallback-web") ? $("chk-nr-auto-fallback-web").checked : true,
    };
  }

  async function loadNineRouter() {
    try {
      const cfg = await api("/api/nine-router/config");
      $("nr-base-url").value = cfg.base_url || "http://localhost:20128/v1";
      $("nr-api-key").value = cfg.api_key || "";
      $("nr-workers").value = cfg.workers || 3;
      if ($("nr-provider-mode")) $("nr-provider-mode").value = cfg.provider_mode || "9router";
      if ($("sel-cluster-mode")) $("sel-cluster-mode").value = cfg.prefilter_mode || "hybrid";
      if ($("inp-top-k")) $("inp-top-k").value = cfg.top_k || 16;
      if ($("inp-batch-size")) $("inp-batch-size").value = cfg.batch_size || 8;
      if ($("inp-core-lock")) $("inp-core-lock").value = cfg.core_lock_pct ?? 50;
      if ($("inp-max-cluster-size")) $("inp-max-cluster-size").value = cfg.max_cluster_size ?? 50;
      if ($("chk-nr-auto-rotate")) $("chk-nr-auto-rotate").checked = cfg.auto_rotate !== false;
      if ($("chk-nr-auto-fallback-web")) $("chk-nr-auto-fallback-web").checked = cfg.auto_fallback_web !== false;
      const model = (cfg.model || "auto").trim() || "auto";
      const opts = ['<option value="auto">🤖 Tự động chọn model sống &amp; xoay vòng (auto)</option>'];
      if (model !== "auto") opts.push(`<option value="${escapeHtml(model)}">${escapeHtml(model)}</option>`);
      $("nr-model").innerHTML = opts.join("");
      $("nr-model").value = model;
      if ($("nr-model-input")) $("nr-model-input").value = model;
    } catch (_) {}
  }

  if ($("nr-model")) {
    $("nr-model").addEventListener("change", () => {
      if ($("nr-model").value && $("nr-model-input")) $("nr-model-input").value = $("nr-model").value;
    });
  }

  $("btn-nr-models").addEventListener("click", async () => {
    try {
      const res = await api("/api/nine-router/models", "POST", { base_url: $("nr-base-url").value, api_key: $("nr-api-key").value });
      const models = res.models || [];
      const curModel = ($("nr-model-input") && $("nr-model-input").value || "auto").trim() || "auto";
      $("nr-model").innerHTML = '<option value="auto">🤖 Tự động chọn model sống &amp; xoay vòng (auto)</option>' +
        models.map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");
      const chosen = (curModel === "auto" || models.includes(curModel)) ? curModel : "auto";
      $("nr-model").value = chosen;
      if ($("nr-model-input")) $("nr-model-input").value = chosen;
    } catch (e) { alert(e.message); }
  });
  $("btn-nr-save").addEventListener("click", async () => {
    await api("/api/nine-router/config", "POST", _readNineRouterPayloadFromUI());
    alert("Đã lưu cấu hình AI Tự Xoay & Phễu check trùng!");
  });
  $("btn-nr-test").addEventListener("click", async () => {
    try {
      const pMode = ($("nr-provider-mode") && $("nr-provider-mode").value) || "9router";
      if (pMode === "chatgpt_web") {
        alert("Đang chọn chế độ 5 Nick ChatGPT Web (ổn định không 429). Hãy bấm Test ở Tab 1 nếu muốn kiểm tra từng nick trình duyệt.");
        return;
      }
      const p = _readNineRouterPayloadFromUI();
      await api("/api/nine-router/config", "POST", p);
      const res = await api("/api/nine-router/test", "POST", p);
      if (res.rotator_status) _updateRotatorPillMX(res.rotator_status);
      alert(res.message || ("9router phản hồi: " + (res.reply || "OK")));
    } catch (e) { alert(e.message); }
  });

  $("btn-preset-tes").addEventListener("click", () => { $("import-ext-path").value = "C:\\Users\\hungp\\Downloads\\TES"; });
  $("btn-preset-209").addEventListener("click", () => { $("import-ext-path").value = "D:\\20-9"; });
  $("btn-preset-mxg").addEventListener("click", () => { $("import-ext-path").value = "D:\\Mexico ông già\\projects"; });
  $("btn-import-browse").addEventListener("click", async () => {
    const r = await api("/api/cluster/import-external", "POST", { source_dir: "" });
    if (!r.cancelled) { refreshCluster(); alert(`Đã import ${r.imported_count} bài, bỏ qua trùng SHA ${r.skipped_count}.`); }
  });
  $("btn-import-run").addEventListener("click", async () => {
    try {
      const r = await api("/api/cluster/import-external", "POST", { source_dir: $("import-ext-path").value });
      refreshCluster();
      alert(`Đã import ${r.imported_count} bài (trùng bỏ qua ${r.skipped_count}).`);
    } catch (e) { alert(e.message); }
  });

  if ($("btn-browse-projects-dir")) {
    $("btn-browse-projects-dir").addEventListener("click", async () => {
      const res = await api("/api/cluster/set-dirs", "POST", { browse_target: "projects" });
      if (!res.cancelled) { refreshCluster(); refreshIdeas(); }
    });
  }
  if ($("btn-browse-classify-dir")) {
    $("btn-browse-classify-dir").addEventListener("click", async () => {
      const res = await api("/api/cluster/set-dirs", "POST", { browse_target: "classify" });
      if (!res.cancelled) refreshCluster();
    });
  }
  if ($("btn-cls-open-projects")) $("btn-cls-open-projects").addEventListener("click", () => openFolder("", "projects"));
  if ($("lbl-projects-dir")) $("lbl-projects-dir").addEventListener("click", () => openFolder("", "projects"));
  if ($("lbl-classify-dir")) $("lbl-classify-dir").addEventListener("click", () => openFolder("", "classify"));
  if ($("btn-open-outline-split-dir")) $("btn-open-outline-split-dir").addEventListener("click", () => openFolder(outlineSplitDir || "", "outline_split"));
  if ($("btn-cluster-refresh")) $("btn-cluster-refresh").addEventListener("click", refreshCluster);
  if ($("btn-cluster-stop")) $("btn-cluster-stop").addEventListener("click", () => api("/api/cluster/stop", "POST"));

  function _readClusterThresholdsFromUI() {
    const low = Math.max(5, Math.min(35, parseFloat(($("inp-low-threshold") && $("inp-low-threshold").value) || "20") || 20));
    const high = Math.max(low + 1, Math.min(60, parseFloat(($("inp-cluster-threshold") && $("inp-cluster-threshold").value) || "30") || 30));
    const recheck = Math.max(15, Math.min(60, parseFloat(($("inp-recheck-from") && $("inp-recheck-from").value) || "25") || 25));
    const prefilterMode = ($("sel-cluster-mode") && $("sel-cluster-mode").value) || "hybrid";
    const topK = Math.max(4, Math.min(50, parseInt(($("inp-top-k") && $("inp-top-k").value) || "16", 10) || 16));
    const batchSize = Math.max(2, Math.min(16, parseInt(($("inp-batch-size") && $("inp-batch-size").value) || "8", 10) || 8));
    const coreLockPct = Math.max(35, Math.min(80, parseFloat(($("inp-core-lock") && $("inp-core-lock").value) || "50") || 50));
    const providerMode = ($("nr-provider-mode") && $("nr-provider-mode").value) || "9router";
    const maxClusterSize = _readMaxClusterSizeFromUI();
    return { low, high, recheck, prefilterMode, topK, batchSize, coreLockPct, providerMode, maxClusterSize };
  }

  function _updateTierCardsAndBadges() {
    const { low, high } = _readClusterThresholdsFromUI();
    document.querySelectorAll(".lbl-low-pct").forEach((el) => { el.textContent = String(Math.round(low)); });
    document.querySelectorAll(".lbl-low-pct-plus").forEach((el) => { el.textContent = String(Math.round(low) + 1); });
    document.querySelectorAll(".lbl-high-pct").forEach((el) => { el.textContent = String(Math.round(high)); });

    const rep = latestClusterReport;
    const gCnt = rep ? (rep.so_hat_giong_doc_lap || 0) : 0;
    const yCnt = rep ? (rep.so_trung_nhe ?? rep.so_bai_trung_nhe ?? 0) : 0;
    const rCls = rep ? (rep.so_cum_trung || 0) : 0;
    const rBai = rep ? (rep.tong_bai_trong_cum_trung || 0) : 0;

    if ($("cnt-tier-green")) $("cnt-tier-green").textContent = String(gCnt);
    if ($("cnt-tier-yellow")) $("cnt-tier-yellow").textContent = String(yCnt);
    if ($("cnt-tier-red")) $("cnt-tier-red").textContent = String(rCls);
    if ($("badge-tier-green")) $("badge-tier-green").textContent = `${gCnt} bài`;
    if ($("badge-tier-yellow")) $("badge-tier-yellow").textContent = `${yCnt} bài`;
    if ($("badge-tier-red")) $("badge-tier-red").textContent = `${rCls} cụm (${rBai} bài)`;
  }

  async function startCluster(reclassifyOnly) {
    try {
      const { low, high, recheck, prefilterMode, topK, batchSize, coreLockPct, providerMode, maxClusterSize } = _readClusterThresholdsFromUI();
      const forceRescore = !reclassifyOnly && !!($("chk-force-rescore-all") && $("chk-force-rescore-all").checked);
      if (forceRescore && !confirm("Chấm lại toàn bộ kho từ đầu bằng AI (bỏ cache cũ)?")) return;
      await api("/api/cluster/run", "POST", {
        low_threshold: low,
        cluster_threshold: high,
        recheck_from: recheck,
        mode: prefilterMode,
        top_k: topK,
        batch_size: batchSize,
        core_lock_pct: coreLockPct,
        provider_mode: providerMode,
        max_cluster_size: maxClusterSize,
        reclassify_only: !!reclassifyOnly,
        force_rescore_all: forceRescore,
      });
    } catch (e) { alert(e.message); }
  }

  async function startCheckOutlinesMX(reclassifyOnly = false) {
    try {
      const isReclassify = reclassifyOnly === true;
      const forceRescore = !isReclassify && !!($("chk-force-rescore-all") && $("chk-force-rescore-all").checked);
      const rawMax = $("inp-max-scripts") ? $("inp-max-scripts").value : "0";
      const parsedMax = parseInt(rawMax === "" || rawMax === undefined ? "0" : rawMax, 10);
      const maxKb = Number.isFinite(parsedMax) ? Math.max(0, Math.min(5000, parsedMax)) : 0;
      const { low, high, prefilterMode, topK, batchSize, coreLockPct, providerMode, maxClusterSize } = _readClusterThresholdsFromUI();
      await api("/api/cluster/check-outlines", "POST", {
        low_threshold: low,
        cluster_threshold: Math.min(high || 30, 30),
        max_scripts: maxKb,
        mode: prefilterMode,
        top_k: topK,
        batch_size: batchSize,
        core_lock_pct: coreLockPct,
        provider_mode: providerMode,
        max_cluster_size: maxClusterSize,
        reclassify_only: isReclassify,
        force_rescore_all: forceRescore,
      });
      setActiveClusterFilter("outline_report");
    } catch (e) { alert(e.message); }
  }

  $("btn-cluster-run").addEventListener("click", () => startCluster(false));
  if ($("btn-cluster-reclassify")) {
    $("btn-cluster-reclassify").addEventListener("click", () => {
      if (activeClusterFilter === "outline_report" || (!latestClusterReport && latestOutlineItemsInKho.length > 0)) {
        startCheckOutlinesMX(true);
        return;
      }
      startCluster(true);
    });
  }
  $("btn-check-outlines").addEventListener("click", () => startCheckOutlinesMX(false));
  if ($("btn-reclassify-outlines")) {
    $("btn-reclassify-outlines").addEventListener("click", () => startCheckOutlinesMX(true));
  }

  document.querySelectorAll("[data-cfilter]").forEach((b) => {
    b.addEventListener("click", () => setActiveClusterFilter(b.dataset.cfilter));
  });
  document.querySelectorAll("[data-cfilter-card]").forEach((c) => {
    c.addEventListener("click", () => setActiveClusterFilter(c.dataset.cfilterCard));
  });
  if ($("btn-tab2-select-clean")) {
    $("btn-tab2-select-clean").addEventListener("click", () => {
      const repRows = (latestOutlineReport && (latestOutlineReport.chi_tiet_bai || latestOutlineReport.items)) || [];
      const usingKho = activeClusterFilter === "outlines_in_kho" || (!repRows.length && latestOutlineItemsInKho.length > 0);
      const items = usingKho ? latestOutlineItemsInKho : repRows;
      let picked = 0;
      const byMid = new Map(items.map((x) => [String(x.ma_id || ""), x]));
      document.querySelectorAll("#cluster-tbody .tab2-ol-chk").forEach((chk) => {
        if (chk.disabled) return;
        const mid = String(chk.value || "").trim();
        const it = byMid.get(mid);
        const passed = it ? (it.outline_pass !== undefined ? !!it.outline_pass : !!it.pass) : false;
        const isClean = usingKho
          ? (!!it && !it.approved_for_script)
          : (!!it && passed && !it.approved_for_script && !it.deleted_overflow);
        if (isClean) {
          chk.checked = true;
          selectedTab2OutlineIds.add(mid);
          picked++;
        }
      });
      updateTab2SelUIMX();
      if (!picked) alert("Không có mã Dàn Ý Đạt nào đang chờ duyệt trong bảng hiện tại.");
    });
  }
  if ($("btn-tab2-clear-select")) {
    $("btn-tab2-clear-select").addEventListener("click", () => {
      selectedTab2OutlineIds.clear();
      document.querySelectorAll("#cluster-tbody .tab2-ol-chk").forEach((c) => { c.checked = false; });
      updateTab2SelUIMX();
    });
  }
  if ($("btn-tab2-approve-selected")) {
    $("btn-tab2-approve-selected").addEventListener("click", async () => {
      const ids = Array.from(selectedTab2OutlineIds);
      if (!ids.length) return alert("Hãy tích chọn ít nhất 1 mã ID trong bảng Check Dàn Ý để duyệt viết Kịch bản.");
      if (!confirm(`Xác nhận duyệt viết Kịch bản cho ${ids.length} mã đã chọn (${ids.slice(0, 12).join(", ")}${ids.length > 12 ? "..." : ""})?`)) return;
      try {
        await batchApproveOutlineIdsMX(ids, true);
      } catch (e) { alert(e.message); }
    });
  }
  if ($("btn-tab2-unapprove-selected")) {
    $("btn-tab2-unapprove-selected").addEventListener("click", async () => {
      const ids = Array.from(selectedTab2OutlineIds);
      if (!ids.length) return alert("Hãy tích chọn các mã ID cần hoàn về chờ kiểm tra.");
      try {
        await batchApproveOutlineIdsMX(ids, false);
      } catch (e) { alert(e.message); }
    });
  }

  function _bindTab2CheckboxesMX(tbody) {
    if ($("chk-all-tab2-outlines")) {
      $("chk-all-tab2-outlines").addEventListener("change", (e) => {
        const checked = !!e.target.checked;
        tbody.querySelectorAll(".tab2-ol-chk").forEach((chk) => {
          if (chk.disabled) return;
          chk.checked = checked;
          const v = String(chk.value || "").trim();
          if (checked) selectedTab2OutlineIds.add(v);
          else selectedTab2OutlineIds.delete(v);
        });
        updateTab2SelUIMX();
      });
    }
    tbody.querySelectorAll(".tab2-ol-chk").forEach((chk) => {
      chk.addEventListener("change", () => {
        const v = String(chk.value || "").trim();
        if (chk.checked) selectedTab2OutlineIds.add(v);
        else selectedTab2OutlineIds.delete(v);
        updateTab2SelUIMX();
      });
    });
    updateTab2SelUIMX();
  }

  function _renderPendingOutlinesFallbackMX(thead, tbody, bannerText) {
    if ($("tab2-outline-select-bar")) $("tab2-outline-select-bar").classList.remove("hidden");
    thead.innerHTML = '<tr><th style="width:32px; text-align:center;"><input id="chk-all-tab2-outlines" type="checkbox" title="Chọn tất cả" /></th><th style="width:95px;">Mã Bài</th><th>Tiêu Đề / Dàn Ý Có Trong Kho</th><th style="width:170px;">Trạng Thái</th><th style="width:170px;">Thao tác</th></tr>';
    const actRow = `
      <tr style="background:#0e1624;">
        <td colspan="5">
          <div class="row" style="justify-content:space-between;">
            <span>${bannerText}</span>
            <button class="btn-amber" id="btn-inline-check-outlines-mx" type="button">🧩 Chạy Check Trùng ${latestOutlineItemsInKho.length} Dàn Ý Ngay</button>
          </div>
        </td>
      </tr>`;
    const rowsHtml = latestOutlineItemsInKho.map((it) => {
      const mid = String(it.ma_id || "");
      const apprPill = it.approved_for_script
        ? '<span class="pill ok">🔒 Đã duyệt KB</span>'
        : '<span class="pill warn">⏳ Chưa check trùng / Chờ duyệt</span>';
      return `<tr><td style="text-align:center;"><input type="checkbox" class="tab2-ol-chk" value="${escapeHtml(mid)}" ${selectedTab2OutlineIds.has(mid) ? "checked" : ""} /></td><td class="mono"><strong>${escapeHtml(mid)}</strong></td><td>${escapeHtml((it.title_es || it.title_ja || "(Chưa có tiêu đề)").slice(0, 100))}</td><td>${apprPill}</td><td><button onclick="window._appDetail('${escapeHtml(mid)}')">Xem</button> <button class="btn-blue" onclick="window._appOpen('${escapeHtml(mid)}')">📂 Mở</button></td></tr>`;
    }).join("");
    tbody.innerHTML = actRow + rowsHtml;
    _bindTab2CheckboxesMX(tbody);
    if ($("btn-inline-check-outlines-mx")) {
      $("btn-inline-check-outlines-mx").addEventListener("click", () => {
        if ($("btn-check-outlines")) $("btn-check-outlines").click();
      });
    }
  }

  function renderClusterTable() {
    const thead = $("cluster-thead");
    const tbody = $("cluster-tbody");
    if (!thead || !tbody) return;
    _updateTierCardsAndBadges();
    const showTab2Select = activeClusterFilter === "outlines_in_kho" || activeClusterFilter === "outline_report";
    if ($("tab2-outline-select-bar")) {
      $("tab2-outline-select-bar").classList.toggle("hidden", !showTab2Select);
    }

    if (activeClusterFilter === "outlines_in_kho") {
      thead.innerHTML = '<tr><th style="width:32px; text-align:center;"><input id="chk-all-tab2-outlines" type="checkbox" title="Chọn tất cả" /></th><th style="width:95px;">Mã Bài</th><th>Tiêu Đề / Dàn Ý Trong Kho</th><th style="width:150px;">Trạng Thái Duyệt</th><th style="width:170px;">Thao tác</th></tr>';
      if (!latestOutlineItemsInKho.length) {
        tbody.innerHTML = '<tr><td colspan="5" class="muted">Hiện chưa có Dàn Ý nào đang chờ viết Kịch bản trong Kho gốc.</td></tr>';
        updateTab2SelUIMX();
        return;
      }
      tbody.innerHTML = latestOutlineItemsInKho.map((it) => {
        const mid = String(it.ma_id || "");
        const apprPill = it.approved_for_script
          ? '<span class="pill ok">🔒 Đã duyệt viết KB</span>'
          : '<span class="pill warn">👀 Chờ kiểm tra &amp; duyệt</span>';
        return `<tr><td style="text-align:center;"><input type="checkbox" class="tab2-ol-chk" value="${escapeHtml(mid)}" ${selectedTab2OutlineIds.has(mid) ? "checked" : ""} /></td><td class="mono"><strong>${escapeHtml(mid)}</strong></td><td>${escapeHtml((it.title_es || it.title_ja || "(Chưa có tiêu đề)").slice(0, 100))}</td><td>${apprPill}</td><td><button onclick="window._appDetail('${escapeHtml(mid)}')">Xem</button> <button class="btn-blue" onclick="window._appOpen('${escapeHtml(mid)}')">📂 Mở</button></td></tr>`;
      }).join("");
      _bindTab2CheckboxesMX(tbody);
      return;
    }

    if (activeClusterFilter === "outline_report") {
      thead.innerHTML = '<tr><th style="width:32px; text-align:center;"><input id="chk-all-tab2-outlines" type="checkbox" title="Chọn tất cả" /></th><th style="width:90px;">Mã Bài</th><th>Tiêu Đề / Trạng Thái Dàn Ý</th><th style="width:130px;">Đánh Giá</th><th style="width:85px;">Trùng Max</th><th style="width:110px;">Trùng Với</th><th>Lý Do &amp; Folder Chia Riêng</th></tr>';
      const outRep = latestOutlineReport;
      const items = outRep ? (outRep.chi_tiet_bai || outRep.items || []) : [];
      if ((!outRep || !items.length) && latestOutlineItemsInKho.length > 0) {
        _renderPendingOutlinesFallbackMX(
          thead,
          tbody,
          `🧩 Kho đang có <strong>${latestOutlineItemsInKho.length} Dàn Ý</strong> chưa chấm trùng 9router.`
        );
        return;
      }
      if (!outRep) {
        tbody.innerHTML = '<tr><td colspan="7" class="muted">Chưa có báo cáo Check Trùng Dàn Ý. Bấm "🧩 Check Trùng Dàn Ý (&le; 30%)" để chạy.</td></tr>';
        updateTab2SelUIMX();
        return;
      }
      const unchkNote = latestOutlineItemsInKho.length > items.length
        ? ` · <span class="pill warn">Kho có ${latestOutlineItemsInKho.length} DY (cần bấm Check lại)</span>`
        : "";
      const pf = outRep.prefilter_stats || {};
      const pfNote = pf.total_possible_pairs
        ? ` · <span class="pill ok">Phễu ${escapeHtml((pf.mode || "hybrid").toUpperCase())}: chấm ${pf.selected_pairs || 0}/${pf.total_possible_pairs} cặp (tiết kiệm ${pf.savings_pct || 0}%)</span>`
        : "";
      const clList = Array.isArray(outRep.clusters_summary) ? outRep.clusters_summary : [];
      const cumCnt = outRep.so_cum_trung ?? clList.length;
      const ovDelNote = outRep.so_dan_y_tu_dong_xoa > 0
        ? ` · <span class="pill bad">🗑️ Tự xóa: ${outRep.so_dan_y_tu_dong_xoa} bài (&gt;${outRep.max_cluster_size ?? 50}/cụm)</span>`
        : "";
      const coreNote = ` · Khóa lõi D1-D3: <strong>&ge; ${outRep.core_lock_pct ?? 50}%</strong>`;
      const bannerRow = `<tr style="background:#0e1624;"><td colspan="7"><strong>Tổng hợp Check Dàn Ý (&le; ${outRep.cluster_threshold_pct ?? outRep.threshold_pct ?? 30}%):</strong> ${outRep.tong_dan_y_moi || 0} dàn ý mới · <span class="pill ok">Đạt: ${outRep.so_dan_y_dat || 0}</span> · <span class="pill bad">Trùng: ${outRep.so_dan_y_trung || 0} (${outRep.ty_le_trung_dan_y_pct || 0}%)</span> · <span class="pill warn">${cumCnt} Cụm riêng</span>${ovDelNote} · Max: <strong>${outRep.trung_cao_nhat_pct || 0}%</strong>${coreNote}${pfNote}${unchkNote}</td></tr>`;
      const clusterSummaryRows = clList.map((cl) => {
        const mems = (cl.members || []).map((m) => {
          if ((cl.refs || []).includes(m)) return `<span class="pill">${escapeHtml(m)} (KB gốc)</span>`;
          if (cl.keep_id === m) return `<span class="pill ok">${escapeHtml(m)} (Giữ)</span>`;
          return `<span class="pill bad">${escapeHtml(m)}</span>`;
        }).join(" ");
        const ovDelTxt = cl.overflow_deleted_count > 0
          ? ` <span class="pill bad">🗑️ tự xóa ${cl.overflow_deleted_count} bài dư</span>`
          : "";
        const openClBtn = cl.folder
          ? `<button class="btn-blue btn-open-sub-folder" data-fpath="${escapeHtml(cl.folder)}" data-mid="${escapeHtml(cl.anchor || "")}" type="button" style="padding:2px 7px;">📂 Mở Cụm</button>`
          : "";
        return `<tr style="background:#172033;"><td style="text-align:center;" class="muted">—</td><td class="mono"><span class="pill bad">${escapeHtml(cl.cluster_name || "CỤM")}</span></td><td colspan="2">${mems}${ovDelTxt}</td><td><strong>${cl.max_pct ?? 0}%</strong></td><td class="mono">${escapeHtml(cl.anchor || "—")}</td><td>Cụm ${cl.count || (cl.members || []).length} bài cùng chủ đề ${openClBtn}</td></tr>`;
      }).join("");
      if (!items.length) {
        tbody.innerHTML = bannerRow + '<tr><td colspan="7" class="muted">Không có dàn ý mới nào đang chờ kiểm tra.</td></tr>';
        updateTab2SelUIMX();
        return;
      }
      tbody.innerHTML = bannerRow + clusterSummaryRows + items.map((it) => {
        const mid = String(it.ma_id || "");
        const passed = it.outline_pass !== undefined ? !!it.outline_pass : !!it.pass;
        const cls = passed ? "ok" : "bad";
        const coreTag = it.core_blocked ? " (Khóa Lõi)" : (it.core_max_pct > 0 ? ` · Lõi ${it.core_max_pct}%` : "");
        const clBadge = it.cluster_id ? ` <span class="pill warn">${escapeHtml(it.cluster_id)}</span>` : "";
        const lbl = it.deleted_overflow
          ? "🗑️ Đã tự xóa (>cụm)"
          : (it.approved_for_script ? "🔒 Đã Đưa Đi KB" : (passed ? "🟢 Đạt (<=30%)" : `🔴 Trùng${coreTag}`));
        const fpath = it.folder_path || it.folder || "";
        const btn = fpath ? ` <button class="btn-blue btn-open-sub-folder" data-fpath="${escapeHtml(fpath)}" data-mid="${escapeHtml(mid)}" type="button" style="padding:2px 7px;">📂 Mở Folder</button>` : "";
        return `<tr><td style="text-align:center;"><input type="checkbox" class="tab2-ol-chk" value="${escapeHtml(mid)}" ${it.deleted_overflow ? "disabled" : ""} ${selectedTab2OutlineIds.has(mid) && !it.deleted_overflow ? "checked" : ""} /></td><td class="mono"><strong>${escapeHtml(mid)}</strong></td><td>${escapeHtml((it.title_es || it.title_ja || "(Chưa có tiêu đề)").slice(0, 95))}</td><td><span class="pill ${cls}">${lbl}</span>${clBadge}</td><td><strong>${it.max_pct ?? 0}%</strong></td><td class="mono">${escapeHtml(it.match_with || it.best_match || "—")}</td><td class="muted">${escapeHtml(it.reason || "")}${btn}</td></tr>`;
      }).join("");
      _bindTab2CheckboxesMX(tbody);
      tbody.querySelectorAll(".btn-open-sub-folder").forEach((b) => {
        b.addEventListener("click", () => openFolder(b.dataset.fpath || "", "", b.dataset.mid || ""));
      });
      return;
    }

    if (activeClusterFilter === "outline_vs_script") {
      thead.innerHTML = '<tr><th>Hạng Mục / Cặp So Sánh</th><th style="width:170px;">Lúc Check Dàn Ý</th><th style="width:170px;">Sau Khi Viết KB</th><th>Chênh Lệch</th></tr>';
      const cmp = latestOutlineVsScript;
      if (!cmp || (!cmp.co_bao_cao_dan_y && !cmp.co_bao_cao_kich_ban)) {
        tbody.innerHTML = '<tr><td colspan="4" class="muted">Chưa có đủ dữ liệu Dàn Ý hoặc Kịch Bản để đối chiếu.</td></tr>';
        return;
      }
      const d = cmp.dan_y || {}, k = cmp.kich_ban || {};
      const fmtV = (v, s = "") => (v === undefined || v === null ? "—" : `${v}${s}`);
      const rows = [
        ["Số lượng bài kiểm tra", fmtV(d.tong_dan_y_moi), fmtV(k.tong_kich_ban), "Dàn ý mới vs Tổng KB kho"],
        ["Tỷ lệ bài trùng (%)", fmtV(d.ty_le_bai_trung_pct, "%"), fmtV(k.ty_le_bai_trung_pct, "%"), "Đo sai lệch sau viết"],
        ["Số bài trùng / cụm trùng", fmtV(d.so_dan_y_trung), fmtV(k.so_bai_trong_cum_trung), ""],
        ["Mức trùng cao nhất (%)", fmtV(d.trung_cao_nhat_pct, "%"), fmtV(k.trung_cao_nhat_pct, "%"), ""],
      ].map((r) => `<tr><td><strong>${r[0]}</strong></td><td>${r[1]}</td><td>${r[2]}</td><td class="muted">${r[3]}</td></tr>`).join("");
      tbody.innerHTML = rows;
      return;
    }

    const rep = latestClusterReport;
    if (!rep) {
      if (activeClusterFilter === "all" && latestOutlineItemsInKho.length > 0) {
        _renderPendingOutlinesFallbackMX(
          thead,
          tbody,
          `🧩 Kho hiện có <strong>${latestOutlineItemsInKho.length} Dàn Ý</strong> (chưa có báo cáo phân loại Kịch bản).`
        );
        return;
      }
      tbody.innerHTML = '<tr><td colspan="6" class="muted">Chưa có báo cáo phân loại kịch bản. Bấm "Check Trùng Kịch Bản &amp; Phân Loại Kho" để chạy.</td></tr>';
      return;
    }

    if (activeClusterFilter === "top_pairs") {
      thead.innerHTML = "<tr><th>Bài 1</th><th>Bài 2</th><th>Mức trùng (%)</th><th>Khung Đánh Giá</th></tr>";
      const pairs = rep.top_pairs || [];
      if (!pairs.length) {
        tbody.innerHTML = '<tr><td colspan="4" class="muted">Chưa có dữ liệu cặp nào.</td></tr>';
        return;
      }
      const lowT = Number(rep.low_threshold_pct ?? 20);
      const highT = Number(rep.cluster_threshold_pct ?? 30);
      tbody.innerHTML = pairs.map((p) => {
        const a = p.a || (p.cap && p.cap[0]) || "";
        const b = p.b || (p.cap && p.cap[1]) || "";
        const pct = Number(p.pct || 0);
        const cls = pct > highT ? "bad" : (pct > lowT ? "warn" : "ok");
        const label = pct > highT ? `🔴 Cụm trùng (> ${highT}%)` : (pct > lowT ? `🟡 Trùng nhẹ (${lowT + 1}–${highT}%)` : `🟢 Sạch độc lập (<= ${lowT}%)`);
        return `<tr><td class="mono">${escapeHtml(a)}</td><td class="mono">${escapeHtml(b)}</td><td><strong>${pct}%</strong></td><td><span class="pill ${cls}">${label}</span></td></tr>`;
      }).join("");
      return;
    }

    const lowLbl = Math.round(Number(rep.low_threshold_pct ?? 20));
    const highLbl = Math.round(Number(rep.cluster_threshold_pct ?? 30));
    thead.innerHTML = '<tr><th>Nhóm / Folder Đầu Ra</th><th style="width:150px;">Khung / Tầng</th><th style="width:70px;">Số bài</th><th style="width:90px;">Trùng Max</th><th>Thành viên &amp; Gợi ý chọn</th><th style="width:120px;">Thao tác</th></tr>';
    const isGroupExact = String(activeClusterFilter || "").startsWith("group:");
    const targetGid = isGroupExact ? activeClusterFilter.slice(6) : "";
    const groups = (rep.groups || []).filter((g) => activeClusterFilter === "all" || (isGroupExact ? g.group_id === targetGid : g.tier === activeClusterFilter));
    if (!groups.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted">Không có bài/nhóm nào thuộc khung đang chọn.</td></tr>';
      return;
    }
    tbody.innerHTML = groups.map((g) => {
      const cls = g.tier === "03_CUM_TRUNG" ? "bad" : (g.tier === "02_TRUNG_NHE" ? "warn" : "ok");
      const tierTxt = g.tier === "03_CUM_TRUNG"
        ? `🔴 Cụm (> ${highLbl}%)`
        : (g.tier === "02_TRUNG_NHE" ? `⏳ Chờ nhóm (${lowLbl + 1}–${highLbl}%)` : `⏳ Chờ nhóm (<= ${lowLbl}%)`);
      const extra = g.type === "cluster"
        ? `<div><strong>Khuyên chọn:</strong> <span class="mono">${escapeHtml(g.best_pick || "")}</span></div><div class="muted">Thành viên: ${escapeHtml((g.members || []).join(", "))}</div>${Array.isArray(g.trimmed_ids) && g.trimmed_ids.length ? `<div class="muted" style="color:#fbbf24;">✂️ Bỏ copy ${g.trimmed_ids.length} bản vượt giới hạn ${rep.max_cluster_size ?? 50}/cụm (giữ KB gốc)</div>` : ""}`
        : `<div class="mono"><strong>${escapeHtml((g.members && g.members[0]) || "")}</strong></div><div class="muted">${escapeHtml((g.top_matches || []).map((m) => `${m.ma_id} (${m.pct}%)`).join(", ") || "Độc lập hoàn toàn")}</div>`;
      return `<tr><td class="mono"><strong>${escapeHtml(g.group_id || "")}</strong></td><td><span class="pill ${cls}">${tierTxt}</span></td><td>${g.count || 1}</td><td><strong>${g.max_pct ?? 0}%</strong></td><td>${extra}</td><td><button class="btn-blue" data-open-group="${escapeHtml(g.folder || "")}" type="button">📂 Mở Folder</button></td></tr>`;
    }).join("");
    tbody.querySelectorAll("[data-open-group]").forEach((b) => {
      b.addEventListener("click", () => openFolder(b.dataset.openGroup || "", "classify"));
    });
  }

  let _clusterInitThreshApplied = false;
  async function refreshCluster() {
    try {
      const sum = await api("/api/cluster/summary");
      if (sum.nine_router_status) _updateRotatorPillMX(sum.nine_router_status);
      if ($("lbl-projects-dir")) $("lbl-projects-dir").textContent = sum.projects_dir || "—";
      if ($("lbl-classify-dir")) $("lbl-classify-dir").textContent = sum.classify_output_dir || "—";
      outlineSplitDir = sum.outline_split_dir || "";
      if ($("st-total-scripts")) $("st-total-scripts").textContent = String(sum.total_scripts ?? 0);
      if ($("st-new-outlines")) $("st-new-outlines").textContent = String(sum.new_outlines_count ?? 0);
      if ($("st-with-fp")) $("st-with-fp").textContent = `${sum.with_fingerprint ?? 0} / ${sum.total_scripts ?? 0}`;
      if ($("st-cached-9r")) $("st-cached-9r").textContent = String(sum.cached_9router_pairs ?? sum.cached_pairs ?? 0);
      if ($("st-cached-pairs")) $("st-cached-pairs").textContent = String(sum.cached_pairs ?? 0);
      if ($("st-missing-pairs")) $("st-missing-pairs").textContent = String(sum.missing_pairs ?? 0);

      if (!_clusterInitThreshApplied) {
        if ($("inp-low-threshold") && sum.low_threshold_pct) $("inp-low-threshold").value = sum.low_threshold_pct;
        if ($("inp-cluster-threshold") && sum.cluster_threshold_pct) $("inp-cluster-threshold").value = sum.cluster_threshold_pct;
        _clusterInitThreshApplied = true;
      }

      latestClusterReport = sum.latest_report || null;
      latestOutlineReport = sum.latest_outline_report || null;
      latestOutlineVsScript = sum.outline_vs_script || null;
      latestOutlineItemsInKho = Array.isArray(sum.outline_items) ? sum.outline_items : [];
      if ($("cls-cnt-outlines-kho")) $("cls-cnt-outlines-kho").textContent = String(latestOutlineItemsInKho.length);
      const clBanner = $("cluster-outlines-banner");
      if (clBanner) {
        if (latestOutlineItemsInKho.length > 0 && !latestOutlineReport) {
          clBanner.classList.remove("hidden");
          clBanner.innerHTML = `🧩 Kho gốc hiện đang có <strong>${latestOutlineItemsInKho.length} Dàn Ý đã viết xong</strong> (chưa chấm trùng 9router). Bấm tab <strong>📝 Dàn Ý Trong Kho (${latestOutlineItemsInKho.length})</strong> để xem ngay, hoặc bấm <strong>🧩 Check Trùng Dàn Ý</strong>!`;
        } else if (latestOutlineItemsInKho.length > 0) {
          clBanner.classList.remove("hidden");
          clBanner.innerHTML = `🧩 Hiện có <strong>${latestOutlineItemsInKho.length} Dàn Ý</strong> trong Kho chưa viết Kịch bản.`;
        } else {
          clBanner.classList.add("hidden");
        }
      }

      const parts = [];
      if (latestOutlineReport) {
        parts.push(`DY: ${latestOutlineReport.so_dan_y_dat} Đạt / ${latestOutlineReport.so_dan_y_trung} Trùng`);
      } else if (latestOutlineItemsInKho.length > 0) {
        parts.push(`${latestOutlineItemsInKho.length} DY sẵn sàng check trùng`);
      }
      if (latestClusterReport) {
        const midN = latestClusterReport.so_trung_nhe ?? latestClusterReport.so_bai_trung_nhe ?? 0;
        parts.push(`🟢 ${latestClusterReport.so_hat_giong_doc_lap} Sạch | 🟡 ${midN} Nhẹ | 🔴 ${latestClusterReport.so_cum_trung} Cụm`);
      }
      if ($("st-last-summary")) $("st-last-summary").textContent = parts.length ? parts.join(" · ") : "Chưa phân loại";
      if (window.StudioDistUI) window.StudioDistUI.updateFromSummary(sum);
      renderClusterTable();
    } catch (_) {}
  }

  // Tab 3: Title Engine V5.2
  let teProjectsByAccMX = {};
  let teSyncedProjectsMX = {};

  function updateTitleProjectSyncBadgeMX(explicitUrl) {
    const pill = $("te-project-sync-pill");
    if (!pill) return;
    const rawUrl = (explicitUrl !== undefined ? explicitUrl : ($("te-project-url") ? $("te-project-url").value : "")).trim().replace(/\/+$/, "");
    if (!rawUrl) {
      pill.className = "pill warn";
      pill.textContent = "Chưa có Project cho Nick này (sẽ tự tạo + nạp bảng tiêu đề)";
      return;
    }
    const rec = teSyncedProjectsMX[rawUrl];
    if (rec && rec.synced_at) {
      pill.className = "pill ok";
      pill.textContent = `✅ Đã nạp ${rec.count || 0} tiêu đề (${rec.method || "synced"}) · ${rec.synced_at}`;
    } else {
      pill.className = "pill warn";
      pill.textContent = "⚠️ Project mới chưa nạp bảng tiêu đề từ máy";
    }
  }

  function collectTitleEngineConfigMX() {
    return {
      default_count: Math.max(5, Math.min(150, Number(($("te-count") && $("te-count").value) || 50))),
      raw_generate_count: Math.max(5, Math.min(150, Number(($("te-count") && $("te-count").value) || 50))),
      score_min: Math.max(60, Math.min(98, Number(($("te-score-min") && $("te-score-min").value) || 90))),
      dup_max: Math.max(20, Math.min(80, Number(($("te-dup-max") && $("te-dup-max").value) || 50))),
      use_chatgpt_web: $("te-use-chatgpt-web") ? $("te-use-chatgpt-web").checked : true,
      auto_rotate_account: $("te-auto-rotate-acc") ? $("te-auto-rotate-acc").checked : true,
      auto_upload_archive_on_new_project: $("te-auto-upload-archive") ? $("te-auto-upload-archive").checked : true,
      chatgpt_acc_id: $("te-cg-acc") ? ($("te-cg-acc").value || "acc_1") : "acc_1",
      title_project_name: $("te-proj-name") ? ($("te-proj-name").value.trim() || "MEXICO_TIM_TIEU_DE") : "MEXICO_TIM_TIEU_DE",
      title_project_url: $("te-project-url") ? $("te-project-url").value.trim() : "",
    };
  }

  async function refreshTitleEngineConfigMX() {
    if (!$("te-proj-name") && !$("te-cg-acc")) return;
    try {
      const res = await api("/api/title-engine/config");
      const cfg = res.config || {};
      teProjectsByAccMX = cfg.title_projects_by_acc || {};
      teSyncedProjectsMX = cfg.synced_title_projects || {};
      if ($("te-count") && cfg.default_count) $("te-count").value = cfg.default_count;
      if ($("te-score-min") && cfg.score_min) $("te-score-min").value = cfg.score_min;
      if ($("te-dup-max") && cfg.dup_max) $("te-dup-max").value = cfg.dup_max;
      if ($("te-use-chatgpt-web")) $("te-use-chatgpt-web").checked = cfg.use_chatgpt_web !== false;
      if ($("te-auto-rotate-acc")) $("te-auto-rotate-acc").checked = cfg.auto_rotate_account !== false;
      if ($("te-auto-upload-archive")) $("te-auto-upload-archive").checked = cfg.auto_upload_archive_on_new_project !== false;
      if ($("te-cg-acc") && cfg.chatgpt_acc_id) $("te-cg-acc").value = cfg.chatgpt_acc_id;
      if ($("te-proj-name")) $("te-proj-name").value = cfg.title_project_name || "MEXICO_TIM_TIEU_DE";
      if ($("te-project-url")) $("te-project-url").value = cfg.title_project_url || "";
      updateTitleProjectSyncBadgeMX(cfg.title_project_url || "");
    } catch (_) {}
  }

  if ($("te-cg-acc")) {
    $("te-cg-acc").addEventListener("change", async () => {
      const newAcc = $("te-cg-acc").value || "acc_1";
      const mappedUrl = teProjectsByAccMX[newAcc] || "";
      if ($("te-project-url")) $("te-project-url").value = mappedUrl;
      updateTitleProjectSyncBadgeMX(mappedUrl);
      try {
        const res = await api("/api/title-engine/config", "POST", {
          chatgpt_acc_id: newAcc,
          title_project_url: mappedUrl,
        });
        if (res && res.config) {
          teProjectsByAccMX = res.config.title_projects_by_acc || teProjectsByAccMX;
          teSyncedProjectsMX = res.config.synced_title_projects || teSyncedProjectsMX;
          if ($("te-project-url")) $("te-project-url").value = res.config.title_project_url || "";
          updateTitleProjectSyncBadgeMX(res.config.title_project_url || "");
        }
      } catch (_) {}
    });
  }
  if ($("te-project-url")) {
    $("te-project-url").addEventListener("input", () => updateTitleProjectSyncBadgeMX());
  }
  if ($("btn-te-save-cfg")) {
    $("btn-te-save-cfg").addEventListener("click", async () => {
      try {
        const res = await api("/api/title-engine/config", "POST", collectTitleEngineConfigMX());
        if (res && res.config) {
          teProjectsByAccMX = res.config.title_projects_by_acc || teProjectsByAccMX;
          teSyncedProjectsMX = res.config.synced_title_projects || teSyncedProjectsMX;
        }
        alert("✅ Đã lưu cấu hình Tạo Tiêu Đề PADRE MX.");
      } catch (e) { alert(e.message); }
    });
  }
  if ($("btn-te-create-project")) {
    $("btn-te-create-project").addEventListener("click", async () => {
      const cfg = collectTitleEngineConfigMX();
      const btn = $("btn-te-create-project");
      const oldTxt = btn.textContent;
      btn.disabled = true;
      btn.textContent = "⏳ Đang tạo Project & nạp bảng tiêu đề...";
      try {
        await api("/api/title-engine/config", "POST", cfg);
        const res = await api("/api/title-engine/ensure-project", "POST", {
          acc_id: cfg.chatgpt_acc_id,
          project_name: cfg.title_project_name,
          force_new: true,
          sync_archive: cfg.auto_upload_archive_on_new_project,
          auto_rotate: cfg.auto_rotate_account,
        });
        await refreshTitleEngineConfigMX();
        const rotNote = res.auto_rotated ? `\n🔁 Đã tự xoay tài khoản: ${res.from_acc_id} → ${res.acc_id}` : "";
        const syncNote = res.synced
          ? `\n📤 Đã nạp ${res.synced_count || 0} tiêu đề từ máy (${res.sync_method || "ok"}) lên Project mới!`
          : "";
        alert(`✅ Đã tạo Project-only Tìm Tiêu Đề (${res.acc_id || cfg.chatgpt_acc_id}):\n${res.project_url}${rotNote}${syncNote}`);
      } catch (e) {
        alert(e.message);
      } finally {
        btn.disabled = false;
        btn.textContent = oldTxt;
      }
    });
  }
  if ($("btn-te-sync-project-archive")) {
    $("btn-te-sync-project-archive").addEventListener("click", async () => {
      const cfg = collectTitleEngineConfigMX();
      const btn = $("btn-te-sync-project-archive");
      const oldTxt = btn.textContent;
      btn.disabled = true;
      btn.textContent = "⏳ Đang xuất & nạp lên Project...";
      try {
        await api("/api/title-engine/config", "POST", cfg);
        const res = await api("/api/title-engine/sync-project-archive", "POST", {
          acc_id: cfg.chatgpt_acc_id,
          project_name: cfg.title_project_name,
          force_new: false,
        });
        await refreshTitleEngineConfigMX();
        const rotNote = res.auto_rotated ? `\n🔁 Đã tự xoay Nick: ${res.from_acc_id} → ${res.acc_id}` : "";
        alert(`✅ Đã đồng bộ ${res.synced_count || 0} tiêu đề es-MX đã lưu ở máy lên Project (${res.sync_method || "ok"}):\n${res.project_url}${rotNote}`);
      } catch (e) {
        alert(e.message);
      } finally {
        btn.disabled = false;
        btn.textContent = oldTxt;
      }
    });
  }

  $("btn-te-shuffle").addEventListener("click", async () => {
    const res = await api("/api/title-engine/seeds/shuffle", "POST", {});
    alert(`Đã xáo ${res.count} từ khóa ngách Mexico mới!`);
  });
  $("btn-te-preview-v52").addEventListener("click", async () => {
    const res = await api("/api/title-engine/seeds/preview-cards?count=8");
    alert(res.cards.map((c) => `${c.seed_card_id}: ${c.seed_summary}`).join("\n\n"));
  });
  $("btn-te-research").addEventListener("click", async () => {
    const cfg = collectTitleEngineConfigMX();
    try {
      await api("/api/title-engine/config", "POST", cfg);
      await api("/api/title-engine/research", "POST", {
        use_chatgpt_web: cfg.use_chatgpt_web,
        acc_id: cfg.chatgpt_acc_id,
      });
    } catch (e) { alert(e.message); }
  });
  $("btn-te-generate").addEventListener("click", async () => {
    const cfg = collectTitleEngineConfigMX();
    try {
      await api("/api/title-engine/config", "POST", cfg);
      await api("/api/title-engine/generate", "POST", {
        count: cfg.default_count,
        score_min: cfg.score_min,
        dup_max: cfg.dup_max,
        use_chatgpt_web: cfg.use_chatgpt_web,
        acc_id: cfg.chatgpt_acc_id,
      });
    } catch (e) { alert(e.message); }
  });
  $("btn-te-stop").addEventListener("click", () => api("/api/title-engine/stop", "POST"));
  $("btn-te-sync").addEventListener("click", async () => { await api("/api/title-engine/sync-kho", "POST"); refreshTitleArchive(); });
  $("te-filter-status").addEventListener("change", refreshTitleArchive);
  $("te-chk-all").addEventListener("change", (e) => { document.querySelectorAll(".te-chk").forEach((c) => { c.checked = e.target.checked; }); });

  async function pushMexicoTitles(runNow) {
    const ids = Array.from(document.querySelectorAll(".te-chk:checked")).map((c) => c.value);
    if (!ids.length) return alert("Hãy chọn các tiêu đề Đạt cần đẩy sang Tab 1.");
    try {
      const res = await api("/api/title-engine/push-to-outlines", "POST", {
        story_ids: ids,
        run_outlines_now: !!runNow,
        ai_provider: ($("sel-ai-provider") && $("sel-ai-provider").value) || "chatgpt_web",
        preferred_acc_id: ($("sel-acc-web") && $("sel-acc-web").value) || null,
      });
      if ($("te-chk-all")) $("te-chk-all").checked = false;
      const tab1Btn = document.querySelector('.tab-btn[data-tab="tab-writer"]');
      if (tab1Btn) tab1Btn.click();
      await Promise.all([refreshIdeas(), refreshTitleArchive()]);
      const hasRunning = ideasCache.some((x) => x.status === "RUNNING");
      if ($("ideas-filter")) {
        $("ideas-filter").value = (runNow && (res.run_started || hasRunning)) ? "running_now" : "queue_pending";
        renderIdeas();
      }
      if (runNow) await poll();
      if ($("adas-status-msg")) {
        $("adas-status-msg").textContent = res.run_error
          ? `⚠️ Đã đẩy ${res.pushed_count} mã (${(res.ma_ids || []).join(", ")}) nhưng chưa tự chạy được: ${res.run_error}`
          : `✅ Đã đẩy ${res.pushed_count} mã (${(res.ma_ids || []).join(", ")})${runNow ? " & đang chạy viết Dàn Ý 7 Part!" : " sang Tab 1!"}`;
      }
      if (res.run_error) alert(`Đã đẩy ${res.pushed_count} mã sang Tab 1, nhưng chưa khởi chạy được Dàn Ý:\n${res.run_error}`);
    } catch (e) {
      alert(e.message);
    }
  }

  $("btn-te-push").addEventListener("click", () => pushMexicoTitles(false));
  if ($("btn-te-push-and-run")) {
    $("btn-te-push-and-run").addEventListener("click", () => pushMexicoTitles(true));
  }

  async function refreshTitleArchive() {
    try {
      const st = $("te-filter-status").value;
      const res = await api(`/api/title-engine/archive?status=${encodeURIComponent(st)}`);
      $("te-arch-stats").textContent = `${res.stats.qualified || 0} Đạt / ${res.stats.total || 0} Tổng`;
      $("te-tbody").innerHTML = (res.items || []).map((it) => `
        <tr>
          <td><input type="checkbox" class="te-chk" value="${it.story_id}" /></td>
          <td>${it.story_id}</td>
          <td>${it.title_es || it.title_ja || ""}</td>
          <td>${(it.candidate_v52 && it.candidate_v52.branch) || it.pillar || ""}</td>
          <td><strong>${it.quality_score || 0}</strong>/100</td>
          <td>${it.max_story_sim || 0}%</td>
          <td><span class="pill ${it.status === "ACCEPTED" || it.status === "PROVISIONAL" ? "ok" : "warn"}">${it.status}</span></td>
        </tr>
      `).join("");
    } catch (_) {}
  }

  // Polling live states & logs
  let _wasClusterRunning = false;
  let _wasAdasRunning = false;
  let _wasTitleRunning = false;
  async function poll() {
    try {
      const [ad, cl, te, lg] = await Promise.all([
        api("/api/adas/status"),
        api("/api/cluster/status"),
        api("/api/title-engine/status"),
        api("/api/system/logs?limit=40"),
      ]);
      lastAdasStateMX = ad || null;
      $("adas-progress").style.width = `${ad.progress || 0}%`;
      $("adas-status-msg").textContent = ad.message || "";
      if (ad.running) {
        refreshIdeas();
      } else if (_wasAdasRunning) {
        await refreshIdeas();
        if ($("ideas-filter") && $("ideas-filter").value === "running_now") {
          const stillRun = ideasCache.some((x) => x.status === "RUNNING");
          if (!stillRun) {
            const hasOl = ideasCache.some((x) => !x.has_script && !!x.has_outline);
            $("ideas-filter").value = hasOl ? "outline_ready" : "queue_pending";
            renderIdeas();
          }
        }
        refreshCluster();
      }
      _wasAdasRunning = !!ad.running;

      $("cls-progress").style.width = `${Math.min(100, Math.max(0, cl.progress || 0))}%`;
      if ($("cls-pct")) $("cls-pct").textContent = `${Math.round(cl.progress || 0)}%`;
      $("cls-status-msg").textContent = cl.message || "Sẵn sàng kiểm tra trùng kho.";
      if ($("btn-cluster-run")) $("btn-cluster-run").disabled = !!cl.running;
      if ($("btn-cluster-reclassify")) $("btn-cluster-reclassify").disabled = !!cl.running;
      if ($("btn-check-outlines")) $("btn-check-outlines").disabled = !!cl.running;
      if ($("btn-cluster-stop")) $("btn-cluster-stop").classList.toggle("hidden", !cl.running);
      if (_wasClusterRunning && !cl.running) {
        refreshCluster();
        refreshIdeas();
      }
      _wasClusterRunning = !!cl.running;

      $("te-progress").style.width = `${te.progress || 0}%`;
      $("te-status-msg").textContent = te.message || "";
      if ($("btn-te-create-project")) $("btn-te-create-project").disabled = !!te.running;
      if ($("btn-te-sync-project-archive")) $("btn-te-sync-project-archive").disabled = !!te.running;
      if (_wasTitleRunning && !te.running) {
        refreshTitleEngineConfigMX();
        refreshTitleArchive();
      }
      _wasTitleRunning = !!te.running;
      $("sys-logs").innerHTML = (lg.logs || []).map((l) => `<div>[${escapeHtml(l.ts || "")}] [${escapeHtml(l.category || "")}] ${escapeHtml(l.message || l.msg || "")}</div>`).join("");
    } catch (_) {}
  }

  if (window.StudioDistUI) {
    window.StudioDistUI.init({
      groupHostId: "dist-group-stats-host",
      distHostId: "dist-panel-host",
      getSelectedTab1Ids: () => Array.from(selectedIdeaIdsSet),
      onFilterGroup: (gid, _tier) => {
        if (gid === "__SEED_CLEAN__") setActiveClusterFilter("01_HAT_GIONG_DOC_LAP");
        else if (gid === "__MILD_OVERLAP__") setActiveClusterFilter("02_TRUNG_NHE");
        else if (gid === "__UNCLASSIFIED__") setActiveClusterFilter("all");
        else setActiveClusterFilter("group:" + gid);
      },
      onViewOutlineReport: () => setActiveClusterFilter("outline_report"),
      onAfterDistributionChange: () => { refreshIdeas(); refreshCluster(); },
    });
  }
  if (window.StudioProjectHealthUI) {
    window.StudioProjectHealthUI.init({
      hostId: "cg-health-panel-host",
      showProjectList: true,
      onChanged: () => { refreshIdeas(); refreshAccounts(); },
    });
  }
  loadWfConfig();
  loadNineRouter();
  refreshAccounts();
  refreshIdeas();
  refreshCluster();
  refreshTitleEngineConfigMX();
  refreshTitleArchive();
  setInterval(poll, 2200);
  setInterval(refreshAccounts, 12000);
})();
