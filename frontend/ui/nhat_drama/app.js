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

  async function openFolder(rawPath = "", kind = "", maId = "") {
    const clean = String(rawPath || "").trim();
    const safePath = ["—", "-", "undefined", "null"].includes(clean) ? "" : clean;
    try {
      await api("/api/cluster/open-dir", "POST", {
        path: safePath,
        kind: kind || null,
        ma_id: maId || null,
      });
    } catch (e) {
      alert("Không mở được thư mục: " + (e && e.message ? e.message : e));
    }
  }

  // -------------------- Tabs --------------------
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(btn.dataset.tab).classList.add("active");
      if (btn.dataset.tab === "tab-write") { refreshIdeas(); pollWriteStatus(); }
      if (btn.dataset.tab === "tab-cluster") refreshClusterSummary();
      if (btn.dataset.tab === "tab-title-engine" && typeof refreshTitleEngineAll === "function") refreshTitleEngineAll();
    });
  });

  // -------------------- Chrome Accounts --------------------
  async function refreshAccounts() {
    try {
      const data = await api("/api/accounts/status");
      const gpt = (data.chatgpt && data.chatgpt.accounts) || {};
      for (let i = 1; i <= 5; i++) {
        const aid = `acc_${i}`;
        const dot = $(`dot-gpt-${i}`);
        const st = gpt[aid];
        if (!dot || !st) continue;
        dot.classList.remove("on", "limit");
        if (st.cooldown_remaining_sec > 0) dot.classList.add("limit");
        else if (st.logged_in) dot.classList.add("on");
        const btn = dot.closest("button");
        const realEm = (st.user_email || (st.logged_in ? st.email : "") || "").trim();
        if (btn) {
          btn.title = st.logged_in
            ? `GPT #${i}: ${realEm || "Đã đăng nhập"}${st.cooldown_remaining_sec > 0 ? ` (Nghỉ limit ${st.cooldown_remaining_sec}s)` : ""}`
            : `GPT #${i}: ${st.email || "Chưa đăng nhập"} (Bấm để mở Chrome đăng nhập)`;
        }
        [$("acc-select"), $("te-cg-acc")].forEach((sel) => {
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
        const stG = gem[`acc_${i}`];
        if (!dotG || !stG) continue;
        dotG.classList.remove("on", "limit");
        if (stG.cooldown_remaining_sec > 0) dotG.classList.add("limit");
        else if (stG.logged_in) dotG.classList.add("on");
      }
    } catch (_) {}
  }

  document.querySelectorAll("[data-gpt]").forEach((b) => {
    b.addEventListener("click", () => api("/api/chatgpt/open-login", "POST", { acc_id: b.dataset.gpt }).then(refreshAccounts).catch((e) => alert(e.message)));
  });
  document.querySelectorAll("[data-gem]").forEach((b) => {
    b.addEventListener("click", () => api("/api/gemini/open-login", "POST", { acc_id: b.dataset.gem }).then(refreshAccounts).catch((e) => alert(e.message)));
  });
  $("btn-show-chrome").addEventListener("click", () => api("/api/chrome/toggle-visibility", "POST", { visible: true }).catch((e) => alert(e.message)));
  $("btn-hide-chrome").addEventListener("click", () => api("/api/chrome/toggle-visibility", "POST", { visible: false }).catch((e) => alert(e.message)));
  $("btn-sweep-tabs").addEventListener("click", () => api("/api/chrome/sweep-tabs", "POST", {}).catch((e) => alert(e.message)));

  // -------------------- Tab 1: Story Cards & Viết KB --------------------
  let ideasCache = [];
  let latestWriteState = { status: "idle", current_step: "", message: "", progress: 0, current_ma_id: "" };
  let lastWriteStateStatus = "idle";
  let lastBatchFinishNotice = "";
  let latestOutlineItemsInKho = [];
  const selectedIdeaIdsSet = new Set();
  const selectedTab2OutlineIds = new Set();

  function _syncMasterCheckbox(masterEl, itemEls) {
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

  function updateIdeasSelUI() {
    const validIds = new Set(ideasCache.map((x) => String(x.ma_id || "")));
    Array.from(selectedIdeaIdsSet).forEach((id) => {
      if (!validIds.has(id)) selectedIdeaIdsSet.delete(id);
    });
    const cnt = selectedIdeaIdsSet.size;
    if ($("ideas-sel-count")) $("ideas-sel-count").textContent = String(cnt);
    if ($("ideas-sel-dist-count")) $("ideas-sel-dist-count").textContent = String(cnt);
    _syncMasterCheckbox($("chk-all-ideas"), document.querySelectorAll("#ideas-table-body .idea-chk"));
  }

  function updateTab2SelUI() {
    const cnt = selectedTab2OutlineIds.size;
    if ($("tab2-sel-count")) $("tab2-sel-count").textContent = String(cnt);
    if ($("tab2-sel-btn-cnt")) $("tab2-sel-btn-cnt").textContent = String(cnt);
    _syncMasterCheckbox($("chk-all-tab2-outlines"), document.querySelectorAll("#cluster-tbody .tab2-ol-chk"));
  }

  async function batchApproveOutlineIds(maIds, approved) {
    const clean = Array.from(new Set((maIds || []).map((x) => String(x || "").trim()).filter(Boolean)));
    if (!clean.length) return;
    await api("/api/adas/approve-outline", "POST", { ma_ids: clean, approved: !!approved });
    const acted = new Set(clean);
    clean.forEach((id) => {
      selectedIdeaIdsSet.delete(id);
      selectedTab2OutlineIds.delete(id);
    });
    if (latestOutlineReport && Array.isArray(latestOutlineReport.chi_tiet_bai)) {
      latestOutlineReport.chi_tiet_bai.forEach((r) => {
        if (acted.has(String(r.ma_id || "").trim())) r.approved_for_script = !!approved;
      });
    }
    if (Array.isArray(latestOutlineItemsInKho)) {
      latestOutlineItemsInKho.forEach((r) => {
        if (acted.has(String(r.ma_id || "").trim())) r.approved_for_script = !!approved;
      });
    }
    await Promise.all([refreshIdeas(), refreshClusterSummary()]);
    updateIdeasSelUI();
    updateTab2SelUI();
  }

  async function refreshIdeas() {
    try {
      const data = await api("/api/adas/ideas");
      ideasCache = data.ideas || [];
      $("ideas-count").textContent = ideasCache.length;
      renderIdeasTable();
      refreshCgProjects();
    } catch (_) {}
  }

  function setIdeasFilter(val) {
    if ($("ideas-filter")) $("ideas-filter").value = val;
    document.querySelectorAll("#ideas-pool-bar [data-ideas-pool]").forEach((b) => {
      b.classList.toggle("btn-blue", b.dataset.ideasPool === val);
    });
    renderIdeasTable();
  }

  function updateIdeasLiveBanner(cntRunning, cntOutlineDone, cntAwait) {
    const banner = $("ideas-live-banner");
    if (!banner) return;
    if (latestWriteState.status === "running" || cntRunning > 0) {
      const runningIds = ideasCache.filter((x) => x.status === "RUNNING").map((x) => x.ma_id).filter(Boolean);
      const idsTag = runningIds.length ? ` (${runningIds.slice(0, 8).join(", ")}${runningIds.length > 8 ? "..." : ""})` : "";
      const curId = latestWriteState.current_ma_id ? `<strong>${escapeHtml(latestWriteState.current_ma_id)}</strong> · ` : "";
      const stepTxt = escapeHtml(latestWriteState.current_step || latestWriteState.message || "Đang xử lý...");
      banner.classList.remove("hidden");
      banner.style.borderColor = "#3b82f6";
      banner.style.background = "rgba(37, 99, 235, 0.14)";
      banner.style.color = "#dbeafe";
      banner.innerHTML = `⏳ <strong>Đang chạy (${cntRunning} mã${escapeHtml(idsTag)})</strong>: ${curId}${stepTxt} <span class="muted">· Tự cập nhật mỗi 2.5s</span> <button class="btn btn-sm btn-blue" id="btn-banner-show-running-jp" type="button" style="margin-left:8px;">⏳ Xem Mã Đang Chạy</button>`;
      const jumpBtn = $("btn-banner-show-running-jp");
      if (jumpBtn) jumpBtn.addEventListener("click", () => setIdeasFilter("running_now"));
      return;
    }
    if (lastBatchFinishNotice || cntOutlineDone > 0) {
      const noticePart = lastBatchFinishNotice ? `<strong>${escapeHtml(lastBatchFinishNotice)}</strong>` : "";
      const dyPart = cntOutlineDone > 0
        ? `🧩 Kho hiện có <strong>${cntOutlineDone} mã Đã Xong Dàn Ý</strong>${cntAwait > 0 ? ` (<strong>${cntAwait} mã</strong> đang chờ bạn kiểm tra &amp; duyệt)` : ""} — bấm <strong>Xem</strong> / <strong>Duyệt KB</strong> hoặc chuyển sang Tab 2 để Check Trùng Dàn Ý.`
        : "";
      banner.classList.remove("hidden");
      banner.style.borderColor = "#10b981";
      banner.style.background = "rgba(16, 185, 129, 0.12)";
      banner.style.color = "#d1fae5";
      banner.innerHTML = [noticePart, dyPart].filter(Boolean).join(" &nbsp;|&nbsp; ");
      return;
    }
    banner.classList.add("hidden");
  }

  function renderIdeasTable() {
    const filter = ($("ideas-filter") && $("ideas-filter").value) || "queue_pending";
    document.querySelectorAll("#ideas-pool-bar [data-ideas-pool]").forEach((b) => {
      b.classList.toggle("btn-blue", b.dataset.ideasPool === filter);
    });
    const reqApproval = !($("chk-require-outline-approval") && $("chk-require-outline-approval").checked === false);
    const cntPending = ideasCache.filter((it) => !it.has_script && it.approved_for_script !== true).length;
    const cntRunning = ideasCache.filter((it) => it.status === "RUNNING").length;
    const cntOutlineDone = ideasCache.filter((it) => !it.has_script && !!it.has_outline).length;
    const cntScriptDone = ideasCache.filter((it) => !!it.has_script).length;
    const cntDispatched = ideasCache.filter((it) => !!it.has_script || it.approved_for_script === true).length;
    const cntAwait = ideasCache.filter((it) => !(it.has_script && it.has_seo) && !!it.has_outline && it.approved_for_script !== true).length;
    if ($("ideas-cnt-pending")) $("ideas-cnt-pending").textContent = cntPending;
    if ($("ideas-cnt-running")) $("ideas-cnt-running").textContent = cntRunning;
    if ($("ideas-cnt-outline-done")) $("ideas-cnt-outline-done").textContent = cntOutlineDone;
    if ($("ideas-cnt-script-done")) $("ideas-cnt-script-done").textContent = cntScriptDone;
    if ($("ideas-cnt-dispatched")) $("ideas-cnt-dispatched").textContent = cntDispatched;
    if ($("ideas-cnt-await")) $("ideas-cnt-await").textContent = cntAwait;
    if ($("ideas-cnt-all")) $("ideas-cnt-all").textContent = ideasCache.length;
    updateIdeasLiveBanner(cntRunning, cntOutlineDone, cntAwait);

    const _ideaRankJP = (it) => {
      if (it.status === "RUNNING") return 0;
      if (!it.has_outline && !it.has_script) return 1;
      if (it.has_outline && !it.has_script) return 2;
      return 3;
    };
    const rows = ideasCache.filter((it) => {
      const done = !!(it.has_script && it.has_seo);
      const isDispatched = !!it.has_script || it.approved_for_script === true;
      if (filter === "running_now") return it.status === "RUNNING";
      if (filter === "outline_done") return !it.has_script && !!it.has_outline;
      if (filter === "script_done") return !!it.has_script;
      if (filter === "queue_pending") return !isDispatched;
      if (filter === "dispatched") return isDispatched;
      if (filter === "done") return done;
      if (filter === "pending") return !done;
      if (filter === "awaiting_approval") return !done && !!it.has_outline && it.approved_for_script !== true;
      return true;
    }).slice().sort((a, b) => _ideaRankJP(a) - _ideaRankJP(b));
    const tbody = $("ideas-table-body");
    if (!rows.length) {
      const emptyMsg = filter === "queue_pending"
        ? 'Không còn mã nào chưa đưa đi viết Kịch bản. Chuyển sang mục "🎬 Đã Đưa Đi / Đã Viết KB" để xem các bài đã tách (vẫn giữ Check trùng).'
        : "Chưa có dự án nào khớp bộ lọc.";
      tbody.innerHTML = `<tr><td colspan="5" class="muted">${emptyMsg}</td></tr>`;
      updateIdeasSelUI();
      return;
    }
    tbody.innerHTML = rows.map((it) => {
      const mid = it.ma_id || "";
      const isRunningRow = it.status === "RUNNING";
      const title = (it.locked_title || it.draft_title_ja || it.dich_y_tieu_de_vi || "(Chưa có tiêu đề)").slice(0, 90);
      const chars = it.pure_char_count || 0;
      const runningBadge = isRunningRow ? '<span class="pill pill-blue">⏳ Đang chạy</span>' : "";
      const cardBadge = it.story_card_id
        ? (it.card_pass ? `<span class="pill pill-green">Thẻ ${it.card_adherence_pct || 100}%</span>` : (it.card_adherence_pct !== undefined ? `<span class="pill pill-red">Thẻ ${it.card_adherence_pct}%</span>` : `<span class="pill pill-blue">Thẻ S</span>`))
        : (it.title_engine_story_id ? '<span class="pill pill-blue">Kho TĐ</span>' : '<span class="pill pill-yellow">Tự do</span>');
      let outlineBadge = '<span class="pill">Chưa DY</span>';
      if (it.has_outline) {
        if (it.outline_pass === true) {
          const pctTxt = it.outline_max_pct !== undefined && it.outline_max_pct !== null ? ` ${it.outline_max_pct}%` : "";
          outlineBadge = `<span class="pill pill-green" title="${escapeHtml(it.outline_reason || "")}">🟢 DY Đạt${pctTxt}</span>`;
        } else if (it.outline_pass === false) {
          const pctTxt = it.outline_max_pct !== undefined && it.outline_max_pct !== null ? ` ${it.outline_max_pct}%` : "";
          outlineBadge = `<span class="pill pill-red" title="${escapeHtml((it.outline_match_with ? "Trùng " + it.outline_match_with + ": " : "") + (it.outline_reason || ""))}">🔴 DY Trùng${pctTxt}</span>`;
        } else {
          outlineBadge = '<span class="pill pill-green">🧩 Đã xong DY</span>';
        }
      }
      const needsGate = !!(it.needs_manual_approval || reqApproval);
      const isApproved = it.approved_for_script === true;
      let approvalBadge = "";
      if (it.has_outline && !it.has_script && needsGate) {
        approvalBadge = isApproved
          ? '<span class="pill pill-green">✅ Đã Duyệt KB</span>'
          : '<span class="pill pill-yellow">👀 Chờ Kiểm Tra</span>';
      }
      const seoBadge = it.has_seo ? '<span class="pill pill-green">SEO</span>' : '<span class="pill">Chưa SEO</span>';
      const kbBadge = it.has_script ? `<span class="pill pill-green">${chars.toLocaleString()} chữ</span>` : `<span class="pill">${it.script_parts_done || it.completed_parts_count || 0}/3 Part</span>`;
      const projDead = it.bound_cg_project_id && (it.bound_project_health === "DEAD_ACCOUNT" || it.bound_project_health === "INACCESSIBLE" || it.bound_project_health === "IDENTITY_CHANGED" || it.bound_project_usable === false);
      const deadTag = it.bound_project_health === "INACCESSIBLE" ? "404" : (it.bound_project_health === "IDENTITY_CHANGED" ? "Đổi Email" : "Nick Out");
      const ownerTag = it.bound_owner_email ? ` (${it.bound_owner_email})` : "";
      const projBadge = it.bound_cg_project_id
        ? (projDead
            ? `<span class="pill pill-red" title="${escapeHtml(it.bound_project_health_reason || "Nick/Project cũ đã Out")}">⚠️ ${escapeHtml(it.bound_acc_id || "")} (${escapeHtml(deadTag)})</span> <button class="btn btn-sm" onclick="window.StudioProjectHealthUI && window.StudioProjectHealthUI.cleanupSingle('${escapeHtml(mid)}')" title="Gỡ link Project cũ khỏi mã này để viết tiếp trên Nick/Email mới" type="button">🧹 Gỡ link</button>`
            : `<a href="${escapeHtml(it.bound_cg_project_url || "#")}" target="_blank" class="pill pill-blue" style="text-decoration:none;" title="${escapeHtml((it.bound_project_health_reason || "Project đang sống") + ownerTag)}">📁 ${escapeHtml(it.bound_acc_id || "")}${ownerTag ? ` (${escapeHtml(it.bound_owner_email)})` : ""} · ${escapeHtml(it.bound_project_name || it.bound_cg_project_id)}</a>`)
        : (it.bound_gemini_acc_id
            ? `<span class="pill pill-green" title="Khóa 1-1 trên Gemini Nick ${escapeHtml(it.bound_gemini_acc_id)}">✨ ${escapeHtml(it.bound_gemini_label || it.bound_gemini_acc_id)}</span>`
            : "");
      const distBadge = it.assigned_channel_name
        ? `<span class="pill pill-blue" title="Đã phân bổ ${escapeHtml(it.assigned_group_label || "")} lúc ${escapeHtml(it.assigned_at || "")}">📺 ${escapeHtml(it.assigned_channel_name)}</span>`
        : (it.outline_cluster_id
            ? `<span class="pill pill-red" title="Thuộc Cụm >30%: ${escapeHtml(it.outline_cluster_id)}">🧩 ${escapeHtml(it.outline_cluster_id.slice(0, 18))}</span>`
            : (it.has_script ? '<span class="pill pill-yellow" title="Chưa vào Cụm >30% (đang ở Kho Chờ Nhóm)">⏳ Chờ nhóm ≤30%</span>' : ""));
      const approveBtnHtml = (!it.has_script && it.has_outline)
        ? (isApproved
            ? `<button class="btn btn-sm" data-unapprove="${mid}" type="button" title="Đưa về chờ kiểm tra">Hoàn</button>`
            : `<button class="btn btn-sm btn-blue" data-approve="${mid}" type="button" title="Đánh dấu đã kiểm tra Dàn ý -> mở khóa viết Kịch bản">Duyệt KB</button>`)
        : "";
      const runBtnLabel = (!it.has_outline && !it.has_script && needsGate) ? "Tạo DY" : "Viết";
      const rowBg = isRunningRow
        ? ' style="background:rgba(56,189,248,0.09);"'
        : (it.has_outline && !it.has_script ? ' style="background:rgba(16,185,129,0.05);"' : "");
      const stepCls = isRunningRow ? 'style="color:#7dd3fc; font-weight:600;"' : (it.has_outline && !it.has_script ? 'style="color:#6ee7b7;"' : 'class="muted"');
      return `
        <tr${rowBg}>
          <td style="text-align:center;"><input type="checkbox" class="idea-chk" value="${escapeHtml(mid)}" ${selectedIdeaIdsSet.has(mid) ? "checked" : ""} /></td>
          <td class="mono"><strong>${mid}</strong></td>
          <td>
            <div style="font-weight:600; color:#f1f5f9;">${escapeHtml(title)}</div>
            <div ${stepCls}>${escapeHtml(it.current_step || "Chờ chạy")}</div>
          </td>
          <td>
            <div class="row" style="gap:4px;">${runningBadge} ${outlineBadge} ${approvalBadge} ${kbBadge} ${seoBadge} ${cardBadge} ${projBadge} ${distBadge}</div>
          </td>
          <td>
            <div class="row" style="gap:4px;">
              ${approveBtnHtml}
              <button class="btn btn-sm btn-primary" data-run="${mid}" type="button">${runBtnLabel}</button>
              <button class="btn btn-sm" data-view="${mid}" type="button">Xem</button>
              <button class="btn btn-sm" data-open-proj="${escapeHtml(mid)}" data-proj-dir="${escapeHtml(it.project_dir || "")}" type="button" title="Mở thư mục dự án trên máy">📂</button>
              <button class="btn btn-sm btn-danger" data-del="${mid}" type="button">Xóa</button>
            </div>
          </td>
        </tr>`;
    }).join("");

    tbody.querySelectorAll(".idea-chk").forEach((chk) => {
      chk.addEventListener("change", () => {
        const val = String(chk.value || "").trim();
        if (chk.checked) selectedIdeaIdsSet.add(val);
        else selectedIdeaIdsSet.delete(val);
        updateIdeasSelUI();
      });
    });
    updateIdeasSelUI();
    tbody.querySelectorAll("[data-approve]").forEach((b) => {
      b.addEventListener("click", async () => {
        try {
          await batchApproveOutlineIds([b.dataset.approve], true);
        } catch (e) { alert(e.message); }
      });
    });
    tbody.querySelectorAll("[data-unapprove]").forEach((b) => {
      b.addEventListener("click", async () => {
        try {
          await batchApproveOutlineIds([b.dataset.unapprove], false);
        } catch (e) { alert(e.message); }
      });
    });
    tbody.querySelectorAll("[data-run]").forEach((b) => {
      b.addEventListener("click", () => runSingleIdea(b.dataset.run));
    });
    tbody.querySelectorAll("[data-view]").forEach((b) => {
      b.addEventListener("click", () => openDetailModal(b.dataset.view));
    });
    tbody.querySelectorAll("[data-open-proj]").forEach((b) => {
      b.addEventListener("click", () => openFolder(b.dataset.projDir || "", "project", b.dataset.openProj || ""));
    });
    tbody.querySelectorAll("[data-del]").forEach((b) => {
      b.addEventListener("click", async () => {
        if (!confirm(`Xóa mã ${b.dataset.del}?`)) return;
        await api(`/api/adas/ideas/${encodeURIComponent(b.dataset.del)}`, "DELETE");
        refreshIdeas();
      });
    });
  }

  $("ideas-filter").addEventListener("change", renderIdeasTable);
  document.querySelectorAll("#ideas-pool-bar [data-ideas-pool]").forEach((b) => {
    b.addEventListener("click", () => setIdeasFilter(b.dataset.ideasPool));
  });

  async function runSingleIdea(mid) {
    try {
      const it = ideasCache.find((x) => x.ma_id === mid) || {};
      const reqApproval = !($("chk-require-outline-approval") && $("chk-require-outline-approval").checked === false);
      const onlyDy = !it.has_outline && !it.has_script && (reqApproval || !!it.needs_manual_approval);
      await api("/api/adas/run-project", "POST", {
        ma_id: mid,
        ai_provider: $("ai-provider-select").value,
        preferred_acc_id: $("acc-select").value || null,
        only_outline: onlyDy,
        require_approval: reqApproval,
      });
      await refreshIdeas();
      pollWriteStatus();
    } catch (e) { alert(e.message); }
  }

  $("btn-save-ideas").addEventListener("click", async () => {
    const raw = $("raw-ideas-input").value.trim();
    if (!raw) return alert("Vui lòng dán tiêu đề hoặc tóm tắt trước.");
    try {
      const reqApproval = !($("chk-require-outline-approval") && $("chk-require-outline-approval").checked === false);
      const res = await api("/api/adas/save-idea", "POST", {
        raw_text: raw,
        custom_id: $("custom-id-input").value.trim() || null,
        require_approval: reqApproval,
      });
      $("raw-ideas-input").value = "";
      alert(`Đã lưu ${res.saved_count} ý tưởng vào kho.`);
      refreshIdeas();
    } catch (e) { alert(e.message); }
  });

  if ($("chk-all-ideas")) {
    $("chk-all-ideas").addEventListener("change", (e) => {
      const checked = !!e.target.checked;
      document.querySelectorAll("#ideas-table-body .idea-chk").forEach((chk) => {
        chk.checked = checked;
        const val = String(chk.value || "").trim();
        if (checked) selectedIdeaIdsSet.add(val);
        else selectedIdeaIdsSet.delete(val);
      });
      updateIdeasSelUI();
    });
  }
  if ($("btn-select-clean-ideas")) {
    $("btn-select-clean-ideas").addEventListener("click", () => {
      const byMid = new Map(ideasCache.map((x) => [String(x.ma_id || ""), x]));
      let picked = 0;
      document.querySelectorAll("#ideas-table-body .idea-chk").forEach((chk) => {
        const mid = String(chk.value || "").trim();
        const it = byMid.get(mid);
        const okClean = !!it && !it.has_script && !!it.has_outline && it.outline_pass !== false && it.approved_for_script !== true;
        if (okClean) {
          chk.checked = true;
          selectedIdeaIdsSet.add(mid);
          picked++;
        }
      });
      updateIdeasSelUI();
      if (!picked) alert("Không có mã Dàn Ý Đạt nào đang chờ duyệt trong bộ lọc hiện tại.");
    });
  }
  if ($("btn-select-done-scripts")) {
    $("btn-select-done-scripts").addEventListener("click", () => {
      const byMid = new Map(ideasCache.map((x) => [String(x.ma_id || ""), x]));
      if ($("ideas-filter") && $("ideas-filter").value !== "script_done" && $("ideas-filter").value !== "all") {
        setIdeasFilter("script_done");
      }
      let picked = 0;
      document.querySelectorAll("#ideas-table-body .idea-chk").forEach((chk) => {
        const mid = String(chk.value || "").trim();
        const it = byMid.get(mid);
        if (it && !!it.has_script) {
          chk.checked = true;
          selectedIdeaIdsSet.add(mid);
          picked++;
        }
      });
      updateIdeasSelUI();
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
  if ($("btn-approve-selected")) {
    $("btn-approve-selected").addEventListener("click", async () => {
      const ids = Array.from(selectedIdeaIdsSet);
      if (!ids.length) return alert("Hãy tích chọn ít nhất 1 mã ID để duyệt viết Kịch bản.");
      if (!confirm(`Xác nhận duyệt viết Kịch bản cho ${ids.length} mã ID đã chọn (${ids.slice(0, 12).join(", ")}${ids.length > 12 ? "..." : ""})?`)) return;
      try {
        await batchApproveOutlineIds(ids, true);
      } catch (e) { alert(e.message); }
    });
  }
  if ($("btn-unapprove-selected")) {
    $("btn-unapprove-selected").addEventListener("click", async () => {
      const ids = Array.from(selectedIdeaIdsSet);
      if (!ids.length) return alert("Hãy tích chọn các mã ID cần hoàn về chờ kiểm tra.");
      try {
        await batchApproveOutlineIds(ids, false);
      } catch (e) { alert(e.message); }
    });
  }
  if ($("btn-approve-all-clean")) {
    $("btn-approve-all-clean").addEventListener("click", async () => {
      const targets = ideasCache
        .filter((it) => !(it.has_script && it.has_seo) && !!it.has_outline && it.outline_pass !== false && it.approved_for_script !== true)
        .map((it) => it.ma_id);
      if (!targets.length) return alert("Không có mã Dàn Ý ĐẠT nào đang chờ duyệt.");
      if (!confirm(`Xác nhận bạn đã kiểm tra & duyệt ${targets.length} mã Dàn Ý Đạt (${targets.join(", ")}) để mở khóa viết Kịch bản?`)) return;
      try {
        await batchApproveOutlineIds(targets, true);
      } catch (e) { alert(e.message); }
    });
  }

  $("btn-run-all-write").addEventListener("click", async () => {
    const reqApproval = !($("chk-require-outline-approval") && $("chk-require-outline-approval").checked === false);
    const ids = ideasCache.filter((it) => {
      if (it.has_script && it.has_seo) return false;
      if (reqApproval || it.needs_manual_approval) return it.approved_for_script === true;
      return true;
    }).map((it) => it.ma_id);
    if (!ids.length) {
      return alert("Chưa có mã nào được bạn kiểm tra & Duyệt Dàn Ý! Hãy bấm '📝 1. Chỉ Viết Dàn Ý', kiểm tra xong bấm 'Duyệt KB' trước.");
    }
    try {
      lastBatchFinishNotice = "";
      await api("/api/adas/run-batch", "POST", {
        ma_ids: ids,
        ai_provider: $("ai-provider-select").value,
        preferred_acc_id: $("acc-select").value || null,
        require_approval: reqApproval,
      });
      await refreshIdeas();
      pollWriteStatus();
    } catch (e) { alert(e.message); }
  });

  $("btn-run-outlines").addEventListener("click", async () => {
    const ids = ideasCache.filter((it) => !it.has_outline && !(it.has_script && it.has_seo)).map((it) => it.ma_id);
    if (!ids.length) return alert("Không có mã nào chưa có Dàn Ý để chạy.");
    try {
      lastBatchFinishNotice = "";
      await api("/api/adas/run-outlines", "POST", {
        ma_ids: ids,
        ai_provider: $("ai-provider-select").value,
        preferred_acc_id: $("acc-select").value || null,
        only_outline: true,
      });
      await refreshIdeas();
      if ($("ideas-filter") && !["queue_pending", "running_now", "pending", "all"].includes($("ideas-filter").value)) {
        setIdeasFilter("running_now");
      }
      pollWriteStatus();
    } catch (e) { alert(e.message); }
  });

  $("btn-run-clean-outlines").addEventListener("click", async () => {
    const reqApproval = !($("chk-require-outline-approval") && $("chk-require-outline-approval").checked === false);
    const cleanIds = ideasCache.filter((it) => {
      if (it.has_script && it.has_seo) return false;
      if (it.outline_pass === false) return false;
      if ((reqApproval || it.needs_manual_approval) && it.approved_for_script !== true) return false;
      return true;
    }).map((it) => it.ma_id);
    if (!cleanIds.length) {
      return alert("Chưa có mã Dàn Ý Đạt nào ĐÃ ĐƯỢC BẠN KIỂM TRA DUYỆT! Hãy bấm 'Xem' hoặc 'Duyệt KB' sau khi xem Dàn ý.");
    }
    try {
      lastBatchFinishNotice = "";
      await api("/api/adas/run-clean-outlines", "POST", {
        ma_ids: cleanIds,
        ai_provider: $("ai-provider-select").value,
        preferred_acc_id: $("acc-select").value || null,
        require_approval: reqApproval,
      });
      await refreshIdeas();
      pollWriteStatus();
    } catch (e) { alert(e.message); }
  });

  $("btn-go-check-outlines").addEventListener("click", async () => {
    const clusterTabBtn = document.querySelector('.tab-btn[data-tab="tab-cluster"]');
    if (clusterTabBtn) clusterTabBtn.click();
    setActiveClusterFilter("outline_report");
    await refreshClusterSummary();
  });

  $("btn-stop-write").addEventListener("click", () => api("/api/adas/stop", "POST", {}).catch((e) => alert(e.message)));
  $("btn-clear-all-ideas").addEventListener("click", async () => {
    if (!confirm("Xóa danh sách ý tưởng khỏi hàng đợi?")) return;
    await api("/api/adas/clear-all", "POST", {});
    refreshIdeas();
  });
  $("btn-open-kho-dir").addEventListener("click", () => openFolder("", "projects"));

  let writePollTimer = null;
  let hasInitialWritePollSynced = false;
  async function pollWriteStatus() {
    clearTimeout(writePollTimer);
    writePollTimer = null;
    try {
      const st = await api("/api/adas/status");
      latestWriteState = st || { status: "idle" };
      $("write-step-text").textContent = st.current_step || "Sẵn sàng";
      $("write-pct-text").textContent = `${Math.round(st.progress || 0)}%`;
      $("write-progress-bar").style.width = `${Math.min(100, Math.max(0, st.progress || 0))}%`;
      $("write-status-msg").textContent = st.message || "";
      if (st.status === "running") {
        lastWriteStateStatus = "running";
        hasInitialWritePollSynced = true;
        refreshIdeas();
        writePollTimer = setTimeout(pollWriteStatus, 2500);
      } else {
        const justFinished = lastWriteStateStatus === "running";
        if (justFinished) {
          lastBatchFinishNotice = st.message || st.current_step || "✅ Đã hoàn tất đợt chạy!";
          refreshClusterSummary();
          await refreshIdeas();
          if ($("ideas-filter") && $("ideas-filter").value === "running_now") {
            const stillRunning = ideasCache.some((x) => x.status === "RUNNING");
            if (!stillRunning) {
              const hasOl = ideasCache.some((x) => !x.has_script && !!x.has_outline);
              setIdeasFilter(hasOl ? "outline_done" : "queue_pending");
            }
          }
        } else if (!hasInitialWritePollSynced) {
          hasInitialWritePollSynced = true;
          renderIdeasTable();
        }
        lastWriteStateStatus = st.status || "idle";
      }
    } catch (_) {}
  }

  // --- Story Cards V2 & Cổng 1 ---
  let storyPollTimer = null;
  async function refreshStoryStatus() {
    clearTimeout(storyPollTimer);
    try {
      const { state, history } = await api("/api/stories/status");
      const by = history.trang_thai || {};
      const used = (by.ACCEPTED || 0) + (by.WRITTEN || 0);
      $("story-history-badge").textContent = `Lịch sử: ${used} mới · ${history.truyen_cu_da_nhap} cũ · S${String(history.ma_cao_nhat_da_cap).padStart(5, "0")} · kho ${history.phien_ban_kho || "—"}`;
      $("btn-story-generate").disabled = $("btn-story-measure-synopses").disabled = state.running;
      $("btn-story-stop").classList.toggle("hidden", !state.running);
      if (state.task) {
        let msg = state.running ? `⏳ ${state.progress}% — ${state.message}` : state.message;
        const r = state.result || {};
        if (!state.running && r.trung_noi_dung_cao_nhat_pct !== undefined) {
          msg = `${r.dat ? "✅ Cổng 1 ĐẠT" : "❌ Cổng 1 CHƯA ĐẠT"}: cao nhất ${r.trung_noi_dung_cao_nhat_pct}%, TB ${r.trung_noi_dung_trung_binh_pct}% (${r.so_cap} cặp).`;
        } else if (!state.running && r.cong_1_tom_tat) {
          const c1 = r.cong_1_tom_tat;
          msg = `${c1.dat ? "✅ Cổng 1 ĐẠT" : "⚠️ Cổng 1 CHƯA ĐẠT"}: ${(r.accepted || []).length} bài — cao nhất ${c1.trung_noi_dung_cao_nhat_pct}% (${c1.so_cap} cặp).`;
        }
        $("story-status-msg").textContent = msg;
      }
      if (state.running) storyPollTimer = setTimeout(refreshStoryStatus, 2500);
      else {
        await refreshIdeas();
        pollWriteStatus();
      }
    } catch (_) {}
  }

  $("btn-story-generate").addEventListener("click", async () => {
    try {
      const count = parseInt($("story-count").value, 10) || 10;
      await api("/api/stories/generate", "POST", {
        count,
        write_after: $("story-write-after").checked,
        preferred_acc_id: $("acc-select").value || null,
        ai_provider: $("ai-provider-select").value,
      });
      refreshStoryStatus();
    } catch (e) { alert(e.message); }
  });

  $("btn-story-measure-synopses").addEventListener("click", async () => {
    try {
      const ids = ideasCache
        .filter((it) => /^S\d{5}$/.test(it.ma_id || "") && (it.story_synopsis || it.summary_vi))
        .map((it) => it.ma_id).sort().slice(-20);
      if (ids.length < 2) return alert("Cần ít nhất 2 tiêu đề/tóm tắt có thẻ (mã S) để đo Cổng 1.");
      await api("/api/stories/measure-synopses", "POST", { ma_ids: ids });
      refreshStoryStatus();
    } catch (e) { alert(e.message); }
  });

  $("btn-story-export").addEventListener("click", async () => {
    try {
      const res = await api("/api/stories/export", "POST", {});
      $("story-status-msg").textContent = `Đã xuất ${res.rows} dòng: ${res.path}`;
    } catch (e) { alert(e.message); }
  });
  $("btn-story-stop").addEventListener("click", () => api("/api/stories/stop", "POST", {}).catch((e) => alert(e.message)));

  // -------------------- Tab 2: Check Trùng & Phân Loại --------------------
  let latestClusterReport = null;
  let latestOutlineReport = null;
  let latestOutlineVsScript = null;
  let activeClusterFilter = "all";

  function setActiveClusterFilter(filterKey) {
    activeClusterFilter = filterKey || "all";
    document.querySelectorAll("[data-cfilter]").forEach((x) => {
      x.classList.toggle("btn-blue", x.dataset.cfilter === activeClusterFilter);
    });
    if (window.StudioDistUI) {
      window.StudioDistUI.setStatsTab(activeClusterFilter === "outline_report" || activeClusterFilter === "outlines_in_kho" ? "outline" : "script");
    }
    renderClusterTable();
  }

  function _updateRotatorPill(st) {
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
    pill.className = "pill " + (active ? "pill-green" : "pill-yellow");
    pill.textContent = active
      ? `Đang chạy: ${active} (${healthy.length} sống${cooled ? ` · ${cooled} nghỉ` : ""})`
      : `Kho 9router: ${st.total_catalog || 0} model (${cooled} tạm nghỉ)`;
  }

  function applyNineRouterConfigToUI(cfg) {
    if (!cfg) return;
    if ($("nr-base-url")) $("nr-base-url").value = cfg.base_url || "http://localhost:20128/v1";
    if ($("nr-api-key") && cfg.api_key !== undefined) $("nr-api-key").value = cfg.api_key || "";
    if ($("nr-workers")) $("nr-workers").value = cfg.workers || 3;
    if ($("nr-provider-mode") && cfg.provider_mode) $("nr-provider-mode").value = cfg.provider_mode;
    if ($("sel-cluster-mode") && cfg.prefilter_mode) $("sel-cluster-mode").value = cfg.prefilter_mode;
    if ($("inp-top-k") && cfg.top_k !== undefined) $("inp-top-k").value = cfg.top_k;
    if ($("inp-batch-size") && cfg.batch_size !== undefined) $("inp-batch-size").value = cfg.batch_size;
    if ($("inp-core-lock") && cfg.core_lock_pct !== undefined) $("inp-core-lock").value = cfg.core_lock_pct;
    if ($("inp-max-cluster-size") && cfg.max_cluster_size !== undefined) $("inp-max-cluster-size").value = cfg.max_cluster_size;
    if ($("chk-nr-auto-rotate")) $("chk-nr-auto-rotate").checked = cfg.auto_rotate !== false;
    if ($("chk-nr-auto-fallback-web")) $("chk-nr-auto-fallback-web").checked = cfg.auto_fallback_web !== false;
    const model = ((cfg.model || "auto").trim()) || "auto";
    if ($("nr-model-input")) $("nr-model-input").value = model;
    const sel = $("nr-model-select");
    if (sel) {
      let hasAuto = false;
      let exists = false;
      for (const opt of sel.options) {
        if (opt.value === "auto") hasAuto = true;
        if (opt.value === model) exists = true;
      }
      if (!hasAuto) {
        const oa = document.createElement("option");
        oa.value = "auto";
        oa.textContent = "🤖 Tự động chọn model sống & xoay vòng (auto)";
        sel.insertBefore(oa, sel.firstChild);
      }
      if (!exists) {
        const o = document.createElement("option");
        o.value = model;
        o.textContent = model;
        sel.appendChild(o);
      }
      sel.value = model;
    }
    const badge = $("nr-status-badge");
    const prov = ($("nr-provider-mode") && $("nr-provider-mode").value) || "9router";
    if (badge) {
      if (prov === "chatgpt_web") {
        badge.className = "pill pill-green";
        badge.textContent = "Nguồn: 5 Nick ChatGPT Web ($0)";
      } else if (model === "auto") {
        badge.className = "pill pill-green";
        badge.textContent = "🤖 9router: Tự động chọn & xoay vòng (auto)";
      } else {
        badge.className = "pill pill-green";
        badge.textContent = cfg.auto_rotate !== false ? `9router: ${model} (+ Tự xoay)` : `9router: ${model}`;
      }
    }
  }

  function readMaxClusterSizeFromUI() {
    const raw = $("inp-max-cluster-size") ? $("inp-max-cluster-size").value : "50";
    if (raw === "" || raw === undefined || raw === null) return 50;
    const n = parseInt(raw, 10);
    return Number.isFinite(n) ? Math.max(0, Math.min(5000, n)) : 50;
  }

  function readNineRouterPayloadFromUI() {
    const typed = ($("nr-model-input") && $("nr-model-input").value || "").trim();
    const picked = ($("nr-model-select") && $("nr-model-select").value || "").trim();
    return {
      base_url: ($("nr-base-url") && $("nr-base-url").value || "http://localhost:20128/v1").trim(),
      api_key: ($("nr-api-key") && $("nr-api-key").value || "").trim(),
      model: typed || picked || "auto",
      workers: parseInt(($("nr-workers") && $("nr-workers").value) || "3", 10) || 3,
      provider_mode: ($("nr-provider-mode") && $("nr-provider-mode").value) || "9router",
      prefilter_mode: ($("sel-cluster-mode") && $("sel-cluster-mode").value) || "hybrid",
      top_k: parseInt(($("inp-top-k") && $("inp-top-k").value) || "16", 10) || 16,
      batch_size: parseInt(($("inp-batch-size") && $("inp-batch-size").value) || "8", 10) || 8,
      core_lock_pct: parseFloat(($("inp-core-lock") && $("inp-core-lock").value) || "50") || 50,
      max_cluster_size: readMaxClusterSizeFromUI(),
      auto_rotate: $("chk-nr-auto-rotate") ? $("chk-nr-auto-rotate").checked : true,
      auto_fallback_web: $("chk-nr-auto-fallback-web") ? $("chk-nr-auto-fallback-web").checked : true,
    };
  }

  if ($("nr-provider-mode")) {
    $("nr-provider-mode").addEventListener("change", () => saveNineRouterFromUI(false).catch(() => {}));
  }

  async function saveNineRouterFromUI(silent = false) {
    const payload = readNineRouterPayloadFromUI();
    const res = await api("/api/nine-router/config", "POST", payload);
    applyNineRouterConfigToUI(res.config);
    if (!silent) {
      const badge = $("nr-status-badge");
      if (badge) {
        badge.className = "pill pill-green";
        badge.textContent = payload.model === "auto"
          ? "Đã lưu: Tự động chọn & xoay model (auto)"
          : `Đã lưu: ${payload.model}`;
      }
    }
    return res.config;
  }

  if ($("nr-model-select")) {
    $("nr-model-select").addEventListener("change", () => {
      if ($("nr-model-select").value && $("nr-model-input")) {
        $("nr-model-input").value = $("nr-model-select").value;
      }
    });
  }

  if ($("btn-nr-fetch-models")) {
    $("btn-nr-fetch-models").addEventListener("click", async () => {
      const badge = $("nr-status-badge");
      try {
        if (badge) { badge.className = "pill pill-blue"; badge.textContent = "Đang tải danh sách model..."; }
        const p = readNineRouterPayloadFromUI();
        const res = await api("/api/nine-router/models", "POST", p);
        const sel = $("nr-model-select");
        const curModel = ($("nr-model-input") && $("nr-model-input").value || "auto").trim() || "auto";
        sel.innerHTML = '<option value="auto">🤖 Tự động chọn model sống &amp; xoay vòng (auto)</option>' +
          (res.models || []).map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");
        const chosen = (curModel === "auto" || (curModel && (res.models || []).includes(curModel))) ? curModel : "auto";
        sel.value = chosen;
        if ($("nr-model-input")) $("nr-model-input").value = chosen;
        await saveNineRouterFromUI(true);
        if (badge) {
          badge.className = "pill " + ((res.models || []).length ? "pill-green" : "pill-yellow");
          badge.textContent = `Đã tải ${(res.models || []).length} model · Chế độ: ${chosen}`;
        }
        if (!(res.models || []).length) {
          alert("Đã kết nối 9router (API Key hợp lệ), nhưng Key này hiện đang có 0 model được cấp quyền.\n\nVào http://localhost:20128 → mục Keys → mở Sửa Key này và bật quyền Allowed Models = All (hoặc chọn Combo/Model Antigravity), đồng thời kiểm tra Providers đã Active.");
        }
      } catch (e) {
        if (badge) { badge.className = "pill pill-red"; badge.textContent = "Lỗi tải model"; }
        alert(e.message);
      }
    });
  }

  if ($("btn-nr-test")) {
    $("btn-nr-test").addEventListener("click", async () => {
      const badge = $("nr-status-badge");
      try {
        if (badge) { badge.className = "pill pill-blue"; badge.textContent = "Đang dò model sống trên 9router..."; }
        const p = readNineRouterPayloadFromUI();
        const res = await api("/api/nine-router/test", "POST", p);
        if (res.rotator_status) _updateRotatorPill(res.rotator_status);
        await saveNineRouterFromUI(true);
        if (badge) {
          badge.className = "pill " + (res.tested_model ? "pill-green" : "pill-yellow");
          badge.textContent = res.tested_model
            ? `✅ Sống ${((res.healthy_models || []).length || 1)} model · Ưu tiên: ${res.tested_model}`
            : "Key hợp lệ · Chưa dò được model sống";
        }
        alert(res.message || "Kết nối 9router thành công!");
      } catch (e) {
        if (badge) { badge.className = "pill pill-red"; badge.textContent = "Lỗi kết nối 9router"; }
        alert(e.message);
      }
    });
  }

  if ($("btn-nr-save")) {
    $("btn-nr-save").addEventListener("click", () => {
      saveNineRouterFromUI(false).catch((e) => alert(e.message));
    });
  }

  let outlineSplitDir = "";
  let outlineSentDir = "";

  async function refreshClusterSummary() {
    try {
      const s = await api("/api/cluster/summary");
      $("lbl-projects-dir").textContent = s.projects_dir;
      $("lbl-classify-dir").textContent = s.classify_output_dir;
      outlineSplitDir = s.outline_split_dir || "";
      outlineSentDir = s.outline_sent_dir || "";
      if ($("st-new-outlines")) $("st-new-outlines").textContent = s.new_outlines_count ?? 0;
      $("st-total-scripts").textContent = s.total_scripts;
      $("st-with-fp").textContent = `${s.with_fingerprint} / ${s.total_scripts}`;
      if ($("st-cached-9r")) $("st-cached-9r").textContent = s.cached_9router_pairs ?? 0;
      $("st-cached-pairs").textContent = s.cached_pairs;
      $("st-missing-pairs").textContent = s.missing_pairs;
      if (s.nine_router) applyNineRouterConfigToUI(s.nine_router);
      if (s.nine_router_status) _updateRotatorPill(s.nine_router_status);
      latestClusterReport = s.latest_report || null;
      latestOutlineReport = s.latest_outline_report || null;
      latestOutlineVsScript = s.outline_vs_script || null;
      latestOutlineItemsInKho = Array.isArray(s.outline_items) ? s.outline_items : [];
      if ($("cls-cnt-outlines-kho")) $("cls-cnt-outlines-kho").textContent = String(latestOutlineItemsInKho.length);
      const clBanner = $("cluster-outlines-banner");
      if (clBanner) {
        if (latestOutlineItemsInKho.length > 0 && !latestOutlineReport) {
          clBanner.classList.remove("hidden");
          clBanner.innerHTML = `🧩 Kho gốc hiện đang có <strong>${latestOutlineItemsInKho.length} Dàn Ý đã viết xong</strong> (chưa chấm trùng 9router). Bấm tab <strong>📝 Dàn Ý Có Trong Kho (${latestOutlineItemsInKho.length})</strong> để xem danh sách ngay, hoặc bấm <strong>🧩 Check Trùng &amp; Chia Folder Dàn Ý</strong>!`;
        } else if (latestOutlineItemsInKho.length > 0) {
          clBanner.classList.remove("hidden");
          clBanner.innerHTML = `🧩 Hiện có <strong>${latestOutlineItemsInKho.length} Dàn Ý</strong> đang nằm trong Kho chưa viết Kịch bản · Đã có kết quả Check Dàn Ý ở tab <strong>🧩 Kết Quả Check Dàn Ý</strong>.`;
        } else {
          clBanner.classList.add("hidden");
        }
      }

      const summaryParts = [];
      if (latestOutlineReport) {
        if (latestOutlineReport.outline_split_dir) outlineSplitDir = latestOutlineReport.outline_split_dir;
        summaryParts.push(`DY: ${latestOutlineReport.so_dan_y_dat} Đạt / ${latestOutlineReport.so_dan_y_trung} Trùng (${latestOutlineReport.ty_le_trung_dan_y_pct}%)`);
      } else if (latestOutlineItemsInKho.length > 0) {
        summaryParts.push(`${latestOutlineItemsInKho.length} DY sẵn sàng check trùng`);
      }
      if (latestClusterReport) {
        summaryParts.push(`KB: ${latestClusterReport.so_hat_giong_doc_lap} Hạt giống · ${latestClusterReport.so_trung_nhe} Nhẹ · ${latestClusterReport.so_cum_trung} Cụm trùng`);
      }
      if (summaryParts.length) {
        $("st-last-summary").textContent = summaryParts.join(" | ");
      }
      if (window.StudioDistUI) window.StudioDistUI.updateFromSummary(s);
      renderClusterTable();
    } catch (_) {}
  }

  function _bindTab2CheckboxesJP(tbody) {
    if ($("chk-all-tab2-outlines")) {
      $("chk-all-tab2-outlines").addEventListener("change", (e) => {
        const checked = !!e.target.checked;
        tbody.querySelectorAll(".tab2-ol-chk").forEach((chk) => {
          if (chk.disabled) return;
          chk.checked = checked;
          const val = String(chk.value || "").trim();
          if (checked) selectedTab2OutlineIds.add(val);
          else selectedTab2OutlineIds.delete(val);
        });
        updateTab2SelUI();
      });
    }
    tbody.querySelectorAll(".tab2-ol-chk").forEach((chk) => {
      chk.addEventListener("change", () => {
        const val = String(chk.value || "").trim();
        if (chk.checked) selectedTab2OutlineIds.add(val);
        else selectedTab2OutlineIds.delete(val);
        updateTab2SelUI();
      });
    });
    updateTab2SelUI();
  }

  function _renderPendingOutlinesFallbackJP(thead, tbody, bannerText) {
    if ($("tab2-outline-select-bar")) $("tab2-outline-select-bar").classList.remove("hidden");
    thead.innerHTML = '<tr><th style="width:32px; text-align:center;"><input id="chk-all-tab2-outlines" type="checkbox" title="Chọn tất cả" /></th><th style="width:95px;">Mã Bài</th><th>Tiêu Đề / Dàn Ý Có Trong Kho</th><th style="width:170px;">Trạng Thái</th><th style="width:180px;">Thao tác</th></tr>';
    const actRow = `
      <tr style="background:#0f172a;">
        <td colspan="5">
          <div class="row" style="justify-content:space-between;">
            <span>${bannerText}</span>
            <button class="btn btn-sm btn-warn" id="btn-inline-check-outlines-jp" type="button">🧩 Chạy Check Trùng ${latestOutlineItemsInKho.length} Dàn Ý Ngay</button>
          </div>
        </td>
      </tr>`;
    const rowsHtml = latestOutlineItemsInKho.map((it) => {
      const mid = String(it.ma_id || "");
      const apprPill = it.approved_for_script
        ? '<span class="pill pill-green">🔒 Đã duyệt viết KB</span>'
        : '<span class="pill pill-yellow">⏳ Chưa check trùng / Chờ duyệt</span>';
      return `
        <tr>
          <td style="text-align:center;"><input type="checkbox" class="tab2-ol-chk" value="${escapeHtml(mid)}" ${selectedTab2OutlineIds.has(mid) ? "checked" : ""} /></td>
          <td class="mono"><strong>${escapeHtml(mid)}</strong></td>
          <td>${escapeHtml((it.title_ja || "(Chưa có tiêu đề)").slice(0, 100))}</td>
          <td>${apprPill}</td>
          <td>
            <div class="row" style="gap:4px;">
              <button class="btn btn-sm" data-view-ol="${escapeHtml(mid)}" type="button">Xem DY</button>
              <button class="btn btn-sm" data-open-sub-folder="${escapeHtml(it.dir || "")}" data-mid="${escapeHtml(mid)}" type="button">📂 Mở Folder</button>
            </div>
          </td>
        </tr>`;
    }).join("");
    tbody.innerHTML = actRow + rowsHtml;
    _bindTab2CheckboxesJP(tbody);
    if ($("btn-inline-check-outlines-jp")) {
      $("btn-inline-check-outlines-jp").addEventListener("click", () => startCheckOutlines());
    }
    tbody.querySelectorAll("[data-view-ol]").forEach((b) => {
      b.addEventListener("click", () => openDetailModal(b.dataset.viewOl || ""));
    });
    tbody.querySelectorAll("[data-open-sub-folder]").forEach((b) => {
      b.addEventListener("click", () => openFolder(b.dataset.openSubFolder || "", "project", b.dataset.mid || ""));
    });
  }

  function renderClusterTable() {
    const rep = latestClusterReport;
    const thead = $("cluster-thead");
    const tbody = $("cluster-tbody");
    const showTab2Select = activeClusterFilter === "outlines_in_kho" || activeClusterFilter === "outline_report";
    if ($("tab2-outline-select-bar")) {
      $("tab2-outline-select-bar").classList.toggle("hidden", !showTab2Select);
    }

    if (activeClusterFilter === "outlines_in_kho") {
      thead.innerHTML = '<tr><th style="width:32px; text-align:center;"><input id="chk-all-tab2-outlines" type="checkbox" title="Chọn tất cả" /></th><th style="width:95px;">Mã Bài</th><th>Tiêu Đề / Dàn Ý Trong Kho</th><th style="width:150px;">Trạng Thái Duyệt</th><th style="width:180px;">Thao tác</th></tr>';
      if (!latestOutlineItemsInKho.length) {
        tbody.innerHTML = '<tr><td colspan="5" class="muted">Hiện chưa có Dàn Ý nào chưa viết Kịch bản trong Kho gốc.</td></tr>';
        updateTab2SelUI();
        return;
      }
      tbody.innerHTML = latestOutlineItemsInKho.map((it) => {
        const mid = String(it.ma_id || "");
        const apprPill = it.approved_for_script
          ? '<span class="pill pill-green">🔒 Đã duyệt viết KB</span>'
          : '<span class="pill pill-yellow">👀 Chờ kiểm tra &amp; duyệt</span>';
        return `
          <tr>
            <td style="text-align:center;"><input type="checkbox" class="tab2-ol-chk" value="${escapeHtml(mid)}" ${selectedTab2OutlineIds.has(mid) ? "checked" : ""} /></td>
            <td class="mono"><strong>${escapeHtml(mid)}</strong></td>
            <td>${escapeHtml((it.title_ja || "(Chưa có tiêu đề)").slice(0, 100))}</td>
            <td>${apprPill}</td>
            <td>
              <div class="row" style="gap:4px;">
                <button class="btn btn-sm" data-view-ol="${escapeHtml(mid)}" type="button">Xem DY</button>
                <button class="btn btn-sm" data-open-sub-folder="${escapeHtml(it.dir || "")}" data-mid="${escapeHtml(mid)}" type="button">📂 Mở Folder</button>
              </div>
            </td>
          </tr>`;
      }).join("");
      _bindTab2CheckboxesJP(tbody);
      tbody.querySelectorAll("[data-view-ol]").forEach((b) => {
        b.addEventListener("click", () => openDetailModal(b.dataset.viewOl || ""));
      });
      tbody.querySelectorAll("[data-open-sub-folder]").forEach((b) => {
        b.addEventListener("click", () => openFolder(b.dataset.openSubFolder || "", "project", b.dataset.mid || ""));
      });
      return;
    }

    if (activeClusterFilter === "outline_report") {
      thead.innerHTML = '<tr><th style="width:32px; text-align:center;"><input id="chk-all-tab2-outlines" type="checkbox" title="Chọn tất cả" /></th><th style="width:85px;">Mã Bài</th><th>Tiêu Đề / Trạng Thái Dàn Ý</th><th style="width:125px;">Đánh Giá</th><th style="width:85px;">Trùng Max</th><th style="width:110px;">Trùng Với</th><th>Lý Do &amp; Folder Chia Riêng</th></tr>';
      const outRep = latestOutlineReport;
      const items = outRep ? (outRep.chi_tiet_bai || []) : [];
      if ((!outRep || !items.length) && latestOutlineItemsInKho.length > 0) {
        _renderPendingOutlinesFallbackJP(
          thead,
          tbody,
          `🧩 Kho đang có <strong>${latestOutlineItemsInKho.length} Dàn Ý</strong> chưa chấm trùng 9router.`
        );
        return;
      }
      if (!outRep) {
        tbody.innerHTML = '<tr><td colspan="7" class="muted">Chưa có báo cáo Check Trùng Dàn Ý. Hãy bấm "🧩 Check Trùng &amp; Chia Folder Dàn Ý".</td></tr>';
        updateTab2SelUI();
        return;
      }
      const unchkNote = latestOutlineItemsInKho.length > items.length
        ? ` · <span class="pill pill-yellow">Kho đang có ${latestOutlineItemsInKho.length} DY — bấm Check Trùng để chấm lô mới nhất</span>`
        : "";
      const pf = outRep.prefilter_stats && outRep.prefilter_stats.raw_possible_pairs
        ? ` · <span class="pill pill-blue">Phễu: ${outRep.prefilter_stats.raw_possible_pairs} → ${outRep.prefilter_stats.selected_pairs} cặp (-${outRep.prefilter_stats.savings_pct}%)</span>`
        : "";
      const cmpLbl = (outRep.max_compare_scripts && outRep.max_compare_scripts > 0)
        ? `${outRep.so_kho_cu_doi_chieu}/${outRep.max_compare_scripts}`
        : `${outRep.so_kho_cu_doi_chieu} (100% kho)`;
      const clList = Array.isArray(outRep.clusters_summary) ? outRep.clusters_summary : [];
      const cumCnt = outRep.so_cum_trung ?? clList.length;
      const ovDelNote = outRep.so_dan_y_tu_dong_xoa > 0
        ? ` · <span class="pill pill-red">🗑️ Tự xóa: ${outRep.so_dan_y_tu_dong_xoa} bài (&gt;${outRep.max_cluster_size ?? 50}/cụm)</span>`
        : "";
      const bannerRow = `
        <tr style="background:#0f172a;">
          <td colspan="7">
            <strong>Tổng hợp Check Dàn Ý (&le; ${outRep.cluster_threshold_pct ?? 30}% · Khóa Lõi &ge; ${outRep.core_lock_pct ?? 50}%):</strong> ${outRep.tong_dan_y_moi} dàn ý mới (đối chiếu ${cmpLbl} kịch bản)
            · <span class="pill pill-green">Đạt: ${outRep.so_dan_y_dat}</span>
            · <span class="pill pill-red">Trùng: ${outRep.so_dan_y_trung} (${outRep.ty_le_trung_dan_y_pct}%)</span>
            · <span class="pill pill-yellow">${cumCnt} Cụm riêng</span>${ovDelNote}
            · Cặp vượt ngưỡng: <strong>${outRep.so_cap_vuot_nguong}</strong> · Max: <strong>${outRep.trung_cao_nhat_pct}%</strong> · TB: <strong>${outRep.trung_trung_binh_pct}%</strong>${pf}${unchkNote}
          </td>
        </tr>`;
      const clusterSummaryRows = clList.map((cl) => {
        const mems = (cl.members || []).map((m) => {
          if ((cl.refs || []).includes(m)) return `<span class="pill pill-blue">${escapeHtml(m)} (KB gốc)</span>`;
          if (cl.keep_id === m) return `<span class="pill pill-green">${escapeHtml(m)} (Giữ)</span>`;
          return `<span class="pill pill-red">${escapeHtml(m)}</span>`;
        }).join(" ");
        const ovDelTxt = cl.overflow_deleted_count > 0
          ? ` <span class="pill pill-red">🗑️ đã tự xóa ${cl.overflow_deleted_count} bài dư</span>`
          : "";
        const openClBtn = cl.folder
          ? `<button class="btn btn-sm btn-open-sub-folder" data-fpath="${escapeHtml(cl.folder)}" data-mid="${escapeHtml(cl.anchor || "")}" type="button" style="padding:2px 6px;">📂 Mở Cụm</button>`
          : "";
        return `
          <tr style="background:#172033;">
            <td style="text-align:center;" class="muted">—</td>
            <td class="mono"><span class="pill pill-red">${escapeHtml(cl.cluster_name || "CỤM")}</span></td>
            <td colspan="2">${mems}${ovDelTxt}</td>
            <td><strong>${cl.max_pct ?? 0}%</strong></td>
            <td class="mono">${escapeHtml(cl.anchor || "—")}</td>
            <td>Cụm ${cl.count || (cl.members || []).length} bài cùng chủ đề ${openClBtn}</td>
          </tr>`;
      }).join("");
      if (!items.length) {
        tbody.innerHTML = bannerRow + '<tr><td colspan="7" class="muted">Không có dàn ý mới nào chưa viết kịch bản để kiểm tra.</td></tr>';
        updateTab2SelUI();
        return;
      }
      const rowsHtml = items.map((it) => {
        const mid = String(it.ma_id || "");
        const cls = it.outline_pass ? "pill-green" : "pill-red";
        const lbl = it.deleted_overflow
          ? "🗑️ Đã tự xóa (>cụm)"
          : (it.approved_for_script ? "🔒 Đã Đưa Đi KB" : (it.outline_pass ? "🟢 Đạt (Viết KB)" : "🔴 Trùng (>30%)"));
        const clBadge = it.cluster_id ? `<span class="pill pill-yellow" style="margin-left:4px;">${escapeHtml(it.cluster_id)}</span>` : "";
        const openBtn = it.folder_path
          ? ` <button class="btn btn-sm btn-open-sub-folder" data-fpath="${escapeHtml(it.folder_path)}" data-mid="${escapeHtml(mid)}" type="button" style="padding:2px 6px;">📂 Mở Folder</button>`
          : "";
        return `
          <tr>
            <td style="text-align:center;"><input type="checkbox" class="tab2-ol-chk" value="${escapeHtml(mid)}" ${it.deleted_overflow ? "disabled" : ""} ${selectedTab2OutlineIds.has(mid) && !it.deleted_overflow ? "checked" : ""} /></td>
            <td class="mono"><strong>${escapeHtml(mid)}</strong></td>
            <td>${escapeHtml((it.title_ja || "(Chưa có tiêu đề)").slice(0, 95))}</td>
            <td><span class="pill ${cls}">${lbl}</span>${clBadge}</td>
            <td><strong>${it.max_pct ?? 0}%</strong></td>
            <td class="mono">${escapeHtml(it.match_with || "—")}</td>
            <td class="muted">${escapeHtml(it.reason || "")}${openBtn}</td>
          </tr>`;
      }).join("");
      tbody.innerHTML = bannerRow + clusterSummaryRows + rowsHtml;
      _bindTab2CheckboxesJP(tbody);
      tbody.querySelectorAll(".btn-open-sub-folder").forEach((b) => {
        b.addEventListener("click", () => {
          openFolder(b.dataset.fpath || "", "", b.dataset.mid || "");
        });
      });
      return;
    }

    if (activeClusterFilter === "outline_vs_script") {
      thead.innerHTML = '<tr><th>Hạng Mục / Cặp So Sánh</th><th style="width:180px;">Lúc Check Dàn Ý</th><th style="width:180px;">Sau Khi Viết Kịch Bản</th><th>Nhận Xét / Chênh Lệch</th></tr>';
      const cmp = latestOutlineVsScript;
      if (!cmp || (!cmp.co_bao_cao_dan_y && !cmp.co_bao_cao_kich_ban)) {
        tbody.innerHTML = '<tr><td colspan="4" class="muted">Chưa có đủ dữ liệu. Cần chạy ít nhất Check Trùng Dàn Ý hoặc Check Trùng Kịch Bản.</td></tr>';
        return;
      }
      const d = cmp.dan_y || {};
      const k = cmp.kich_ban || {};
      const fmtVal = (v, suffix = "") => (v === undefined || v === null ? "—" : `${v}${suffix}`);
      const fmtDelta = (v1, v2, suffix = "") => {
        if (v1 === undefined || v1 === null || v2 === undefined || v2 === null) return '<span class="muted">Chờ đủ 2 bước</span>';
        const diff = Math.round((v2 - v1) * 10) / 10;
        if (diff < 0) return `<span class="pill pill-green">Giảm ${Math.abs(diff)}${suffix}</span>`;
        if (diff > 0) return `<span class="pill pill-yellow">Tăng +${diff}${suffix}</span>`;
        return '<span class="pill pill-blue">Không đổi (0)</span>';
      };
      const metricRows = [
        { name: "Số lượng bài kiểm tra", v1: fmtVal(d.tong_dan_y_moi), v2: fmtVal(k.tong_kich_ban), note: '<span class="muted">Dàn ý mới vs Tổng KB trong kho</span>' },
        { name: "Tỷ lệ bài trùng / gom cụm (%)", v1: fmtVal(d.ty_le_bai_trung_pct, "%"), v2: fmtVal(k.ty_le_bai_trung_pct, "%"), note: fmtDelta(d.ty_le_bai_trung_pct, k.ty_le_bai_trung_pct, "%") },
        { name: "Số bài trùng / trong cụm trùng", v1: fmtVal(d.so_dan_y_trung), v2: fmtVal(k.so_bai_trong_cum_trung), note: fmtDelta(d.so_dan_y_trung, k.so_bai_trong_cum_trung, " bài") },
        { name: "Số cặp vượt ngưỡng trùng", v1: fmtVal(d.so_cap_vuot_nguong), v2: fmtVal(k.so_cap_vuot_nguong), note: fmtDelta(d.so_cap_vuot_nguong, k.so_cap_vuot_nguong, " cặp") },
        { name: "Mức trùng cặp cao nhất (%)", v1: fmtVal(d.trung_cao_nhat_pct, "%"), v2: fmtVal(k.trung_cao_nhat_pct, "%"), note: fmtDelta(d.trung_cao_nhat_pct, k.trung_cao_nhat_pct, "%") },
      ].map((r) => `<tr><td><strong>${r.name}</strong></td><td>${r.v1}</td><td>${r.v2}</td><td>${r.note}</td></tr>`).join("");

      const pairs = cmp.matched_pairs || [];
      const pairRows = pairs.length
        ? pairs.slice(0, 80).map((p) => {
          const capArr = Array.isArray(p.cap) ? p.cap : String(p.cap || "").split("|");
          return `<tr><td class="mono">${escapeHtml(capArr[0] || "")} ↔ ${escapeHtml(capArr[1] || "")}</td><td><strong>${p.outline_pct}%</strong></td><td><strong>${p.script_pct}%</strong></td><td>${fmtDelta(p.outline_pct, p.script_pct, "%")}</td></tr>`;
        }).join("")
        : '<tr><td colspan="4" class="muted">Chưa có cặp bài nào vừa có điểm Dàn Ý vừa có điểm Kịch Bản để đối chiếu từng cặp.</td></tr>';
      tbody.innerHTML = metricRows + '<tr style="background:#0f172a;"><td colspan="4"><strong>Chi tiết các cặp đã đo cả Dàn Ý và Kịch Bản</strong></td></tr>' + pairRows;
      return;
    }

    if (!rep) {
      if (activeClusterFilter === "all" && latestOutlineItemsInKho.length > 0) {
        _renderPendingOutlinesFallbackJP(
          thead,
          tbody,
          `🧩 Kho hiện có <strong>${latestOutlineItemsInKho.length} Dàn Ý</strong> đã viết xong (chưa có báo cáo phân loại Kịch bản).`
        );
        return;
      }
      tbody.innerHTML = '<tr><td colspan="6" class="muted">Chưa có báo cáo phân loại kịch bản.</td></tr>';
      return;
    }

    if (activeClusterFilter === "top_pairs") {
      thead.innerHTML = "<tr><th>Bài 1</th><th>Bài 2</th><th>Mức trùng (%)</th><th>Đánh giá</th></tr>";
      const pairs = rep.top_pairs || [];
      if (!pairs.length) {
        tbody.innerHTML = '<tr><td colspan="4" class="muted">Chưa có dữ liệu cặp nào.</td></tr>';
        return;
      }
      tbody.innerHTML = pairs.map((p) => {
        const cls = p.pct > rep.cluster_threshold_pct ? "pill-red" : (p.pct > rep.low_threshold_pct ? "pill-yellow" : "pill-green");
        const label = p.pct > rep.cluster_threshold_pct ? "Vượt ngưỡng -> Gom cụm" : (p.pct > rep.low_threshold_pct ? "Trùng nhẹ" : "Sạch độc lập");
        return `<tr><td class="mono">${p.cap[0]}</td><td class="mono">${p.cap[1]}</td><td><strong>${p.pct}%</strong></td><td><span class="pill ${cls}">${label}</span></td></tr>`;
      }).join("");
      return;
    }

    thead.innerHTML = `<tr><th>Nhóm / Folder Đầu Ra</th><th style="width:110px;">Tầng</th><th style="width:70px;">Số bài</th><th style="width:90px;">Trùng Max</th><th>Thành viên & Gợi ý chọn</th><th style="width:110px;">Thao tác</th></tr>`;
    const isGroupExact = String(activeClusterFilter || "").startsWith("group:");
    const targetGid = isGroupExact ? activeClusterFilter.slice(6) : "";
    const groups = (rep.groups || []).filter((g) => activeClusterFilter === "all" || (isGroupExact ? g.group_id === targetGid : g.tier === activeClusterFilter));
    if (!groups.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted">Không có nhóm nào trong mục lọc này.</td></tr>';
      return;
    }
    tbody.innerHTML = groups.map((g) => {
      const pillCls = g.tier === "03_CUM_TRUNG" ? "pill-red" : (g.tier === "02_TRUNG_NHE" ? "pill-yellow" : "pill-green");
      const tierTxt = g.tier === "03_CUM_TRUNG" ? "Cụm trùng" : (g.tier === "02_TRUNG_NHE" ? "Trùng nhẹ" : "Hạt giống");
      const extra = g.type === "cluster"
        ? `<div><strong>Khuyên chọn:</strong> <span class="mono">${g.best_pick}</span></div><div class="muted">Thành viên: ${g.members.join(", ")}</div>${Array.isArray(g.trimmed_ids) && g.trimmed_ids.length ? `<div class="muted" style="color:#fbbf24;">✂️ Bỏ copy ${g.trimmed_ids.length} bản vượt giới hạn ${rep.max_cluster_size ?? 50}/cụm (giữ KB gốc)</div>` : ""}`
        : `<div class="mono">${g.members[0]}</div><div class="muted">${(g.top_matches || []).map((m) => `${m.ma_id} (${m.pct}%)`).join(", ") || "Độc lập"}</div>`;
      return `
        <tr>
          <td class="mono"><strong>${escapeHtml(g.group_id)}</strong></td>
          <td><span class="pill ${pillCls}">${tierTxt}</span></td>
          <td>${g.count}</td>
          <td><strong>${g.max_pct}%</strong></td>
          <td>${extra}</td>
          <td><button class="btn btn-sm" data-open-group="${escapeHtml(g.folder)}" type="button">📂 Mở Folder</button></td>
        </tr>`;
    }).join("");

    tbody.querySelectorAll("[data-open-group]").forEach((b) => {
      b.addEventListener("click", () => openFolder(b.dataset.openGroup || "", "classify"));
    });
  }

  document.querySelectorAll("[data-cfilter]").forEach((b) => {
    b.addEventListener("click", () => setActiveClusterFilter(b.dataset.cfilter));
  });
  if ($("btn-tab2-select-clean")) {
    $("btn-tab2-select-clean").addEventListener("click", () => {
      const repRows = (latestOutlineReport && latestOutlineReport.chi_tiet_bai) || [];
      const usingKho = activeClusterFilter === "outlines_in_kho" || (!repRows.length && latestOutlineItemsInKho.length > 0);
      const items = usingKho ? latestOutlineItemsInKho : repRows;
      let picked = 0;
      const byMid = new Map(items.map((x) => [String(x.ma_id || ""), x]));
      document.querySelectorAll("#cluster-tbody .tab2-ol-chk").forEach((chk) => {
        if (chk.disabled) return;
        const mid = String(chk.value || "").trim();
        const it = byMid.get(mid);
        const isClean = usingKho
          ? (!!it && !it.approved_for_script)
          : (!!it && !!it.outline_pass && !it.approved_for_script && !it.deleted_overflow);
        if (isClean) {
          chk.checked = true;
          selectedTab2OutlineIds.add(mid);
          picked++;
        }
      });
      updateTab2SelUI();
      if (!picked) alert("Không có mã Dàn Ý Đạt nào đang chờ duyệt trong bảng hiện tại.");
    });
  }
  if ($("btn-tab2-clear-select")) {
    $("btn-tab2-clear-select").addEventListener("click", () => {
      selectedTab2OutlineIds.clear();
      document.querySelectorAll("#cluster-tbody .tab2-ol-chk").forEach((c) => { c.checked = false; });
      updateTab2SelUI();
    });
  }
  if ($("btn-tab2-approve-selected")) {
    $("btn-tab2-approve-selected").addEventListener("click", async () => {
      const ids = Array.from(selectedTab2OutlineIds);
      if (!ids.length) return alert("Hãy tích chọn ít nhất 1 mã ID trong bảng Check Dàn Ý để duyệt viết Kịch bản.");
      if (!confirm(`Xác nhận duyệt viết Kịch bản cho ${ids.length} mã đã chọn (${ids.slice(0, 12).join(", ")}${ids.length > 12 ? "..." : ""})?`)) return;
      try {
        await batchApproveOutlineIds(ids, true);
      } catch (e) { alert(e.message); }
    });
  }
  if ($("btn-tab2-unapprove-selected")) {
    $("btn-tab2-unapprove-selected").addEventListener("click", async () => {
      const ids = Array.from(selectedTab2OutlineIds);
      if (!ids.length) return alert("Hãy tích chọn các mã ID cần hoàn về chờ kiểm tra.");
      try {
        await batchApproveOutlineIds(ids, false);
      } catch (e) { alert(e.message); }
    });
  }

  async function importExternalToKho() {
    try {
      const res = await api("/api/cluster/import-external", "POST", {});
      if (res.cancelled) return;
      alert(`Đã nhập ${res.imported_count} kịch bản mới vào kho (bỏ qua ${res.skipped_count} bài trùng y hệt sẵn có).`);
      refreshIdeas();
      refreshClusterSummary();
    } catch (e) { alert(e.message); }
  }

  $("btn-import-to-write").addEventListener("click", importExternalToKho);
  $("btn-cluster-import").addEventListener("click", importExternalToKho);
  $("btn-cluster-refresh").addEventListener("click", refreshClusterSummary);

  $("btn-browse-projects-dir").addEventListener("click", async () => {
    const res = await api("/api/cluster/set-dirs", "POST", { browse_target: "projects" });
    if (!res.cancelled) { refreshClusterSummary(); refreshIdeas(); }
  });
  $("btn-browse-classify-dir").addEventListener("click", async () => {
    const res = await api("/api/cluster/set-dirs", "POST", { browse_target: "classify" });
    if (!res.cancelled) refreshClusterSummary();
  });
  $("btn-open-projects-dir").addEventListener("click", () => openFolder($("lbl-projects-dir").textContent, "projects"));
  $("btn-open-classify-dir").addEventListener("click", () => openFolder($("lbl-classify-dir").textContent, "classify"));
  if ($("lbl-projects-dir")) $("lbl-projects-dir").addEventListener("click", () => openFolder($("lbl-projects-dir").textContent, "projects"));
  if ($("lbl-classify-dir")) $("lbl-classify-dir").addEventListener("click", () => openFolder($("lbl-classify-dir").textContent, "classify"));

  let clusterPollTimer = null;
  async function pollClusterStatus() {
    clearTimeout(clusterPollTimer);
    try {
      const st = await api("/api/cluster/status");
      $("cluster-task-msg").textContent = st.message || "Sẵn sàng.";
      $("cluster-pct").textContent = `${Math.round(st.progress || 0)}%`;
      $("cluster-progress-bar").style.width = `${Math.min(100, Math.max(0, st.progress || 0))}%`;
      $("btn-cluster-run").disabled = $("btn-cluster-reclassify").disabled = !!st.running;
      if ($("btn-cluster-check-outlines")) $("btn-cluster-check-outlines").disabled = !!st.running;
      $("btn-cluster-stop").classList.toggle("hidden", !st.running);
      if (st.running) {
        clusterPollTimer = setTimeout(pollClusterStatus, 2000);
      } else {
        refreshClusterSummary();
        refreshIdeas();
      }
    } catch (_) {}
  }

  async function startCluster(reclassifyOnly) {
    try {
      const forceRescore = !reclassifyOnly && !!($("chk-force-rescore-all") && $("chk-force-rescore-all").checked);
      if (forceRescore && !confirm("Chấm lại toàn bộ kho từ đầu sẽ trích lại dấu vân tay và chấm lại các cặp đã lọc. Tiếp tục?")) {
        return;
      }
      if (!reclassifyOnly) {
        await saveNineRouterFromUI(true);
      }
      await api("/api/cluster/run", "POST", {
        low_threshold: parseFloat($("inp-low-threshold").value) || 20,
        cluster_threshold: parseFloat($("inp-cluster-threshold").value) || 30,
        recheck_from: parseFloat($("inp-recheck-from").value) || 25,
        mode: ($("sel-cluster-mode") && $("sel-cluster-mode").value) || "hybrid",
        reclassify_only: reclassifyOnly,
        force_rescore_all: forceRescore,
        top_k: parseInt(($("inp-top-k") && $("inp-top-k").value) || "16", 10) || 16,
        core_lock_pct: parseFloat(($("inp-core-lock") && $("inp-core-lock").value) || "50") || 50,
        provider_mode: ($("nr-provider-mode") && $("nr-provider-mode").value) || "9router",
        max_cluster_size: readMaxClusterSizeFromUI(),
      });
      pollClusterStatus();
    } catch (e) { alert(e.message); }
  }

  async function startCheckOutlines(reclassifyOnly = false) {
    try {
      const isReclassify = reclassifyOnly === true;
      const forceRescore = !isReclassify && !!($("chk-force-rescore-all") && $("chk-force-rescore-all").checked);
      if (forceRescore && !confirm("Chấm lại toàn bộ Dàn Ý từ đầu (bỏ qua cache điểm cũ)?")) {
        return;
      }
      const rawThresh = parseFloat($("inp-cluster-threshold").value) || 30;
      const outlineThresh = Math.min(rawThresh, 30);
      const rawMax = parseInt(($("inp-max-scripts") && $("inp-max-scripts").value) || "0", 10);
      const maxKb = Number.isFinite(rawMax) ? Math.max(0, Math.min(5000, rawMax)) : 0;
      if (!isReclassify) {
        await saveNineRouterFromUI(true);
      }
      await api("/api/cluster/check-outlines", "POST", {
        low_threshold: parseFloat($("inp-low-threshold").value) || 20,
        cluster_threshold: outlineThresh,
        recheck_from: parseFloat($("inp-recheck-from").value) || 25,
        mode: ($("sel-cluster-mode") && $("sel-cluster-mode").value) || "hybrid",
        reclassify_only: isReclassify,
        force_rescore_all: forceRescore,
        max_scripts: maxKb,
        top_k: parseInt(($("inp-top-k") && $("inp-top-k").value) || "16", 10) || 16,
        core_lock_pct: parseFloat(($("inp-core-lock") && $("inp-core-lock").value) || "50") || 50,
        provider_mode: ($("nr-provider-mode") && $("nr-provider-mode").value) || "9router",
        max_cluster_size: readMaxClusterSizeFromUI(),
      });
      setActiveClusterFilter("outline_report");
      pollClusterStatus();
    } catch (e) { alert(e.message); }
  }

  if ($("btn-cluster-check-outlines")) {
    $("btn-cluster-check-outlines").addEventListener("click", () => startCheckOutlines(false));
  }
  if ($("btn-reclassify-outlines")) {
    $("btn-reclassify-outlines").addEventListener("click", () => startCheckOutlines(true));
  }
  if ($("btn-open-outline-split-dir")) {
    $("btn-open-outline-split-dir").addEventListener("click", () => openFolder(outlineSplitDir || "", "outline_split"));
  }
  if ($("btn-open-outline-sent-dir")) {
    $("btn-open-outline-sent-dir").addEventListener("click", () => openFolder(outlineSentDir || "", "outline_sent"));
  }
  $("btn-cluster-run").addEventListener("click", () => startCluster(false));
  $("btn-cluster-reclassify").addEventListener("click", () => {
    if (activeClusterFilter === "outline_report" || (!latestClusterReport && latestOutlineItemsInKho.length > 0)) {
      startCheckOutlines(true);
      return;
    }
    startCluster(true);
  });
  $("btn-cluster-stop").addEventListener("click", () => api("/api/cluster/stop", "POST", {}).catch((e) => alert(e.message)));

  // -------------------- Detail Modal --------------------
  let currentDetail = null;
  let currentDetailMid = "";
  async function openDetailModal(mid) {
    try {
      currentDetailMid = mid;
      currentDetail = await api(`/api/adas/project-detail/${encodeURIComponent(mid)}`);
      $("modal-title").textContent = `Chi tiết mã ${mid}`;
      if ($("modal-tabs")) $("modal-tabs").classList.remove("hidden");
      const it = ideasCache.find((x) => x.ma_id === mid) || {};
      const appBtn = $("btn-modal-approve");
      if (appBtn) {
        const showApp = !!it.has_outline && !it.has_script && it.approved_for_script !== true;
        appBtn.classList.toggle("hidden", !showApp);
      }
      if ($("btn-modal-open-dir")) $("btn-modal-open-dir").classList.remove("hidden");
      setModalTab(currentDetail.script_clean ? "script_clean" : (currentDetail.step3_output ? "step3_output" : "handoff_22"));
      $("detail-modal").classList.add("open");
    } catch (e) { alert(e.message); }
  }
  function openPlainTextModal(title, content) {
    currentDetail = null;
    currentDetailMid = "";
    $("modal-title").textContent = title || "Xem nội dung";
    if ($("modal-tabs")) $("modal-tabs").classList.add("hidden");
    if ($("btn-modal-approve")) $("btn-modal-approve").classList.add("hidden");
    if ($("btn-modal-open-dir")) $("btn-modal-open-dir").classList.add("hidden");
    $("modal-textarea").value = content || "(Trống)";
    $("detail-modal").classList.add("open");
  }
  if ($("btn-modal-open-dir")) {
    $("btn-modal-open-dir").addEventListener("click", () => {
      if (!currentDetailMid) return;
      const it = ideasCache.find((x) => x.ma_id === currentDetailMid) || {};
      openFolder(it.project_dir || "", "project", currentDetailMid);
    });
  }
  function setModalTab(key) {
    if (!currentDetail) return;
    document.querySelectorAll("[data-mtab]").forEach((b) => b.classList.toggle("btn-blue", b.dataset.mtab === key));
    $("modal-textarea").value = currentDetail[key] || "(Chưa có nội dung ở mục này)";
  }
  if ($("btn-modal-approve")) {
    $("btn-modal-approve").addEventListener("click", async () => {
      if (!currentDetailMid) return;
      try {
        await batchApproveOutlineIds([currentDetailMid], true);
        $("btn-modal-approve").classList.add("hidden");
        alert(`✅ Đã duyệt mã ${currentDetailMid}! Giờ bạn có thể bấm viết Kịch bản & SEO.`);
      } catch (e) { alert(e.message); }
    });
  }
  document.querySelectorAll("[data-mtab]").forEach((b) => b.addEventListener("click", () => setModalTab(b.dataset.mtab)));
  $("btn-modal-close").addEventListener("click", () => $("detail-modal").classList.remove("open"));
  $("btn-modal-copy").addEventListener("click", async () => {
    await navigator.clipboard.writeText($("modal-textarea").value || "");
    alert("Đã copy vào clipboard.");
  });

  // -------------------- Logs --------------------
  async function refreshLogs() {
    try {
      const data = await api("/api/system/logs?limit=80");
      const lines = (data.logs || []).slice(-60).map((l) => {
        if (typeof l === "string") return escapeHtml(l);
        return `[${escapeHtml(l.ts || "")}] [${escapeHtml(l.level || "INFO")}] [${escapeHtml(l.category || "")}] ${escapeHtml(l.message || "")}`;
      });
      $("sys-logs-content").innerHTML = lines.join("<br/>") || '<span class="muted">Chưa có log.</span>';
    } catch (_) {}
  }
  $("btn-clear-logs").addEventListener("click", () => api("/api/system/clear-logs", "POST", {}).then(refreshLogs));

  function escapeHtml(s) {
    return String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  // -------------------- ChatGPT Project-Only Pool --------------------
  let cgProjCfgLoaded = false;

  async function refreshCgProjects(loadConfigToo = false) {
    if (!$("cg-projects-list")) return;
    try {
      const res = await api("/api/projects/list");
      const cfg = res.config || {};
      if (!cgProjCfgLoaded || loadConfigToo) {
        cgProjCfgLoaded = true;
        if ($("cg-proj-enabled")) $("cg-proj-enabled").checked = cfg.use_project_only_workflow !== false;
        if ($("cg-proj-max-items")) $("cg-proj-max-items").value = cfg.max_items_per_cg_project || 10;
        if ($("cg-proj-tabs-acc")) $("cg-proj-tabs-acc").value = cfg.tabs_per_account || 3;
        if ($("cg-proj-directive")) $("cg-proj-directive").value = cfg.anti_dup_project_directive || "";
        if ($("chk-require-outline-approval")) $("chk-require-outline-approval").checked = cfg.require_manual_outline_approval !== false;
        if ($("chk-auto-extract-d1-d10")) $("chk-auto-extract-d1-d10").checked = cfg.auto_extract_d1_d10_web !== false;
      }
      const projs = res.projects || [];
      if ($("cg-proj-summary-pill")) {
        const deadTxt = res.dead_projects ? ` · ${res.dead_projects} Out/Hỏng` : "";
        $("cg-proj-summary-pill").textContent = `${projs.length} Project (${res.open_projects || 0} Mở · ${res.full_projects || 0} Đầy${deadTxt})`;
      }
      if (window.StudioProjectHealthUI) {
        window.StudioProjectHealthUI.updateFromListRes(res);
      }
      if (!projs.length) {
        $("cg-projects-list").innerHTML = '<span class="muted">Chưa có ChatGPT Project nào được tạo. Khi chạy Dàn ý hệ thống sẽ tự tạo tối đa 3 Project-only / nick.</span>';
        return;
      }
      $("cg-projects-list").innerHTML = projs.map((p) => {
        const slotTxt = p.tab_slot !== null && p.tab_slot !== undefined ? `Tab ${Number(p.tab_slot) + 1}` : "Thủ công";
        const isUsable = p.project_usable !== false;
        const stCls = !isUsable ? "pill-red" : (p.status === "OPEN" ? "pill-green" : (p.status === "FULL" ? "pill-yellow" : "pill"));
        const healthPill = p.project_health_label
          ? `<span class="pill ${isUsable ? "pill-green" : "pill-red"}" title="${escapeHtml(p.project_health_reason || "")}">${escapeHtml(p.project_health_label)}</span>`
          : "";
        const busyTxt = p.in_use_by ? `<span class="pill pill-blue">Đang viết ${escapeHtml(p.in_use_by)}</span>` : "";
        const archBtnLabel = p.status === "ARCHIVED_MANUAL" ? "Mở lại" : "Khóa";
        const archNext = p.status === "ARCHIVED_MANUAL" ? "false" : "true";
        return `
          <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; padding:4px 0; border-bottom:1px solid #1e293b;">
            <div style="min-width:0;">
              <span class="pill pill-blue">${escapeHtml(p.acc_id)} · ${slotTxt}</span>
              <strong style="color:#f1f5f9;">${escapeHtml(p.name || p.cg_project_id)}</strong>
              <span class="pill ${stCls}">${p.active_count || 0}/${p.max_items || 10} bài · ${escapeHtml(p.status)}</span>
              ${healthPill}
              ${busyTxt}
            </div>
            <div class="row" style="gap:4px; flex-shrink:0;">
              <a class="btn btn-sm" href="${escapeHtml(p.project_url || "#")}" target="_blank">Mở</a>
              <button class="btn btn-sm" data-proj-arch="${escapeHtml(p.cg_project_id)}" data-arch-next="${archNext}" type="button">${archBtnLabel}</button>
            </div>
          </div>`;
      }).join("");
      $("cg-projects-list").querySelectorAll("[data-proj-arch]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            await api("/api/projects/archive", "POST", {
              cg_project_id: btn.dataset.projArch,
              archived: btn.dataset.archNext === "true",
            });
            refreshCgProjects(false);
          } catch (e) {
            alert(e.message);
          }
        });
      });
    } catch (_) {}
  }

  if ($("btn-save-proj-cfg")) {
    $("btn-save-proj-cfg").addEventListener("click", async () => {
      try {
        $("cg-proj-cfg-status").textContent = "Đang lưu...";
        const enabled = $("cg-proj-enabled").checked;
        const reqApprove = !($("chk-require-outline-approval") && $("chk-require-outline-approval").checked === false);
        const autoD1D10 = !($("chk-auto-extract-d1-d10") && $("chk-auto-extract-d1-d10").checked === false);
        await api("/api/projects/config", "POST", {
          use_project_only_workflow: enabled,
          skip_step2_in_project_mode: enabled,
          skip_step5_in_project_mode: enabled,
          auto_extract_d1_d10_web: autoD1D10,
          require_manual_outline_approval: reqApprove,
          max_items_per_cg_project: Number($("cg-proj-max-items").value || 10),
          tabs_per_account: Number($("cg-proj-tabs-acc").value || 3),
          anti_dup_project_directive: $("cg-proj-directive").value || "",
        });
        $("cg-proj-cfg-status").textContent = "✅ Đã lưu cấu hình Project-Only!";
        refreshCgProjects(true);
      } catch (e) {
        $("cg-proj-cfg-status").textContent = "❌ " + e.message;
      }
    });
  }

  if ($("chk-auto-extract-d1-d10")) {
    $("chk-auto-extract-d1-d10").addEventListener("change", async () => {
      try {
        await api("/api/projects/config", "POST", {
          auto_extract_d1_d10_web: $("chk-auto-extract-d1-d10").checked,
        });
      } catch (_) {}
    });
  }

  if ($("chk-require-outline-approval")) {
    $("chk-require-outline-approval").addEventListener("change", async () => {
      try {
        await api("/api/projects/config", "POST", {
          require_manual_outline_approval: $("chk-require-outline-approval").checked,
        });
        refreshIdeas();
      } catch (_) {}
    });
  }

  if ($("btn-add-manual-proj")) {
    $("btn-add-manual-proj").addEventListener("click", async () => {
      const url = ($("manual-proj-url").value || "").trim();
      if (!url) return alert("Vui lòng dán link ChatGPT Project (Project-only) trước.");
      try {
        await api("/api/projects/add-manual", "POST", {
          acc_id: $("manual-proj-acc").value || "acc_1",
          project_url: url,
        });
        $("manual-proj-url").value = "";
        refreshCgProjects(false);
      } catch (e) {
        alert(e.message);
      }
    });
  }

  // -------------------- TAB 3: NHẬT_DRAMA Title Research & 50-Title Engine --------------------
  let teArchiveCache = [];
  let teSelectedIds = new Set();
  let teBatchesDir = "";
  let tePollTimer = null;
  let teWasRunning = false;
  let teSeedCatalogCache = null;
  let teProjectsByAcc = {};
  let teSyncedProjects = {};

  function updateTitleProjectSyncBadge(explicitUrl) {
    const pill = $("te-project-sync-pill");
    if (!pill) return;
    const rawUrl = (explicitUrl !== undefined ? explicitUrl : ($("te-project-url") ? $("te-project-url").value : "")).trim().replace(/\/+$/, "");
    if (!rawUrl) {
      pill.className = "pill pill-yellow";
      pill.textContent = "Chưa có Project cho Nick này (sẽ tự tạo + nạp bảng tiêu đề)";
      return;
    }
    const rec = teSyncedProjects[rawUrl];
    if (rec && rec.synced_at) {
      pill.className = "pill pill-green";
      pill.textContent = `✅ Đã nạp ${rec.count || 0} tiêu đề (${rec.method || "synced"}) · ${rec.synced_at}`;
    } else {
      pill.className = "pill pill-yellow";
      pill.textContent = "⚠️ Project mới chưa nạp bảng tiêu đề từ máy";
    }
  }

  function getSelectedSeedCategories() {
    const box = $("te-seed-categories");
    if (!box) return [];
    const chks = Array.from(box.querySelectorAll(".te-seed-cat-chk"));
    if (!chks.length) {
      return (teSeedCatalogCache && teSeedCatalogCache.seed_categories) || [];
    }
    const picked = chks.filter((c) => c.checked).map((c) => c.value);
    return picked.length ? picked : chks.map((c) => c.value);
  }

  function renderSeedCatalogUI(catData, selectedIdsOverride) {
    teSeedCatalogCache = catData || teSeedCatalogCache;
    const d = teSeedCatalogCache || {};
    const metaEl = $("te-seed-meta");
    if (metaEl) {
      const gfTxt = d.gf41_enabled
        ? `GF(41) ${d.gf41_axes_count || 18} trục (${Number(d.gf41_max_cards || 68921).toLocaleString("vi-VN")} thẻ · <=${d.max_overlap_pct || 23}% trùng)`
        : "Chế độ dự phòng đa trục";
      metaEl.innerHTML = `Kho chuẩn: <strong>${d.total_default_keywords || 56} từ khóa / ${(d.categories || []).length || 8} ngách</strong> · Đã quét: <strong>${d.scanned_keywords_count || 0}</strong> · ${gfTxt} · Thẻ kế tiếp: <strong>${escapeHtml(d.next_card_ma_id || "S00001")}</strong>`;
    }
    const box = $("te-seed-categories");
    if (!box) return;
    const activeSet = new Set(
      (Array.isArray(selectedIdsOverride) && selectedIdsOverride.length
        ? selectedIdsOverride
        : d.seed_categories) || (d.categories || []).map((c) => c.id)
    );
    box.innerHTML = (d.categories || []).map((c) => {
      const chk = activeSet.has(c.id) ? "checked" : "";
      return `<label style="display:inline-flex; align-items:center; gap:4px; padding:2px 7px; border-radius:999px; background:rgba(148,163,184,0.12); font-size:11px; cursor:pointer;">
        <input type="checkbox" class="te-seed-cat-chk" value="${escapeHtml(c.id)}" ${chk} />
        <span>${escapeHtml(c.label)} (${c.count || 0})</span>
      </label>`;
    }).join("");
  }

  async function refreshTitleEngineSeedCatalog(selectedIdsOverride) {
    if (!$("te-seed-categories") && !$("te-seed-meta")) return;
    try {
      const res = await api("/api/title-engine/seeds");
      renderSeedCatalogUI(res, selectedIdsOverride);
    } catch (_) {}
  }

  function collectTitleEngineConfig() {
    const kws = ($("te-keywords") ? $("te-keywords").value : "")
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
    const chs = ($("te-channels") ? $("te-channels").value : "")
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
    const cntVal = Math.max(1, Math.min(150, Number(($("te-count") && $("te-count").value) || 100)));
    const cats = getSelectedSeedCategories();
    return {
      default_count: cntVal,
      raw_generate_count: cntVal,
      auto_fill_until_target: $("te-auto-fill") ? $("te-auto-fill").checked : false,
      select_all_qualified: $("te-select-all-qualified") ? $("te-select-all-qualified").checked : true,
      rotate_research_keywords: $("te-rotate-keywords") ? $("te-rotate-keywords").checked : true,
      use_story_cards: $("te-use-story-cards") ? $("te-use-story-cards").checked : true,
      seed_categories: cats.length ? cats : undefined,
      dup_max: Math.max(10, Math.min(80, Number(($("te-dup-max") && $("te-dup-max").value) || 50))),
      score_min: Math.max(50, Math.min(98, Number(($("te-score-min") && $("te-score-min").value) || 90))),
      repair_max: Math.max(0, Math.min(4, Number(($("te-repair-max") && $("te-repair-max").value) || 2))),
      auto_research_before_generate: $("te-auto-research") ? $("te-auto-research").checked : true,
      use_ytdlp_search: $("te-use-ytdlp") ? $("te-use-ytdlp").checked : true,
      auto_repair_after_check: $("te-auto-repair") ? $("te-auto-repair").checked : true,
      use_chatgpt_web: $("te-use-chatgpt-web") ? $("te-use-chatgpt-web").checked : true,
      auto_rotate_account: $("te-auto-rotate-acc") ? $("te-auto-rotate-acc").checked : true,
      auto_upload_archive_on_new_project: $("te-auto-upload-archive") ? $("te-auto-upload-archive").checked : true,
      chatgpt_acc_id: $("te-cg-acc") ? ($("te-cg-acc").value || "acc_1") : "acc_1",
      title_project_name: $("te-project-name") ? ($("te-project-name").value.trim() || "NHAT_TIM_TIEU_DE") : "NHAT_TIM_TIEU_DE",
      title_project_url: $("te-project-url") ? $("te-project-url").value.trim() : "",
      keywords: kws,
      competitor_channels: chs,
      vidiq_raw_import: $("te-vidiq-raw") ? $("te-vidiq-raw").value : "",
    };
  }

  async function refreshTitleEngineConfig() {
    if (!$("te-keywords")) return;
    try {
      const res = await api("/api/title-engine/config");
      const cfg = res.config || {};
      teProjectsByAcc = cfg.title_projects_by_acc || {};
      teSyncedProjects = cfg.synced_title_projects || {};
      $("te-keywords").value = (cfg.keywords || []).join("\n");
      $("te-channels").value = (cfg.competitor_channels || []).join("\n");
      $("te-vidiq-raw").value = cfg.vidiq_raw_import || "";
      $("te-count").value = cfg.default_count || 100;
      if ($("te-auto-fill")) $("te-auto-fill").checked = !!cfg.auto_fill_until_target;
      if ($("te-select-all-qualified")) $("te-select-all-qualified").checked = cfg.select_all_qualified !== false;
      if ($("te-rotate-keywords")) $("te-rotate-keywords").checked = cfg.rotate_research_keywords !== false;
      if ($("te-use-story-cards")) $("te-use-story-cards").checked = cfg.use_story_cards !== false;
      $("te-dup-max").value = cfg.dup_max || 50;
      $("te-score-min").value = cfg.score_min || 90;
      $("te-repair-max").value = cfg.repair_max !== undefined ? cfg.repair_max : 2;
      $("te-auto-research").checked = cfg.auto_research_before_generate !== false;
      $("te-use-ytdlp").checked = cfg.use_ytdlp_search !== false;
      $("te-auto-repair").checked = cfg.auto_repair_after_check !== false;
      if ($("te-use-chatgpt-web")) $("te-use-chatgpt-web").checked = cfg.use_chatgpt_web !== false;
      if ($("te-auto-rotate-acc")) $("te-auto-rotate-acc").checked = cfg.auto_rotate_account !== false;
      if ($("te-auto-upload-archive")) $("te-auto-upload-archive").checked = cfg.auto_upload_archive_on_new_project !== false;
      if ($("te-cg-acc") && cfg.chatgpt_acc_id) $("te-cg-acc").value = cfg.chatgpt_acc_id;
      if ($("te-project-name")) $("te-project-name").value = cfg.title_project_name || "NHAT_TIM_TIEU_DE";
      if ($("te-project-url")) $("te-project-url").value = cfg.title_project_url || "";
      updateTitleProjectSyncBadge(cfg.title_project_url || "");
      await refreshTitleEngineSeedCatalog(cfg.seed_categories);
    } catch (_) {}
  }

  function renderResearchSummary(r) {
    const el = $("te-research-summary");
    if (!el) return;
    if (!r) {
      el.innerHTML = '<span class="muted">Chưa có dữ liệu Research gần đây.</span>';
      return;
    }
    const eng = r.research_engine ? ` · <strong>Engine:</strong> ${escapeHtml(r.research_engine)}` : "";
    const rotTxt = r.rotated_queries_count
      ? ` · Hạt giống quét: <strong>${r.rotated_queries_count}/${r.pool_keywords_count || r.rotated_queries_count}</strong>`
      : "";
    el.innerHTML = `
      <div><strong>Quan sát lúc:</strong> ${escapeHtml(r.observed_at || "")}${eng} · <span class="pill ${r.vidiq_status === "VERIFIED" ? "pill-green" : "pill-yellow"}">vidIQ: ${escapeHtml(r.vidiq_status || "UNAVAILABLE")}</span></div>
      <div>Gợi ý Autocomplete JP: <strong>${r.suggestions_count || 0}</strong> · Video SERP/Web Search: <strong>${r.outliers_count || 0}</strong> · Kênh: <strong>${r.competitors_count || 0}</strong> · Cơ chế: <strong>${r.mechanisms_count || 0}</strong>${rotTxt}</div>
      <div class="muted" style="margin-top:4px;">${escapeHtml(r.dna_summary || "")}</div>
    `;
  }

  async function refreshTitleEngineBatches(autoSelectLatest = false) {
    if (!$("te-batch-select")) return;
    try {
      const res = await api("/api/title-engine/batches");
      teBatchesDir = res.batches_dir || "";
      const batches = res.batches || [];
      const curBatch = $("te-batch-select").value;
      const curFilter = $("te-filter-batch-sel") ? $("te-filter-batch-sel").value : "";

      if (!batches.length) {
        $("te-batch-select").innerHTML = '<option value="">-- Chưa có Batch nào --</option>';
      } else {
        $("te-batch-select").innerHTML = batches
          .map((b) => `<option value="${escapeHtml(b.batch_id)}">${escapeHtml(b.batch_id)} (${b.generated_count || 0} bài · Sạch:${(b.accepted_count || 0) + (b.provisional_count || 0)} · Loại:${b.rejected_count || 0})</option>`)
          .join("");
        if (autoSelectLatest) {
          $("te-batch-select").value = batches[0].batch_id;
        } else if (curBatch && batches.some((b) => b.batch_id === curBatch)) {
          $("te-batch-select").value = curBatch;
        }
      }

      if ($("te-filter-batch-sel")) {
        $("te-filter-batch-sel").innerHTML = '<option value="">Tất cả đợt (Batch)</option>' +
          batches.map((b) => `<option value="${escapeHtml(b.batch_id)}">${escapeHtml(b.batch_id)} (${b.generated_count || 0})</option>`).join("");
        if (curFilter && batches.some((b) => b.batch_id === curFilter)) {
          $("te-filter-batch-sel").value = curFilter;
        }
      }
    } catch (_) {}
  }

  function renderTeStatusBadge(st) {
    const u = String(st || "DRAFT").toUpperCase();
    if (u === "ACCEPTED" || u === "LOCKED" || u === "PUBLISHED") return `<span class="pill pill-green">${escapeHtml(u)}</span>`;
    if (u === "PROVISIONAL" || u === "SENT_TO_OUTLINE" || u === "SCRIPTING") return `<span class="pill pill-blue">${escapeHtml(u)}</span>`;
    if (u === "REVIEW" || u === "RESERVED") return `<span class="pill pill-yellow">${escapeHtml(u)}</span>`;
    if (u === "REJECTED" || u === "RETIRED") return `<span class="pill pill-red">${escapeHtml(u)}</span>`;
    return `<span class="pill">${escapeHtml(u)}</span>`;
  }

  const TE_DISPATCHED_STATUSES = new Set(["SENT_TO_OUTLINE", "RESERVED", "LOCKED", "SCRIPTING", "PUBLISHED"]);
  const TE_BLOCKED_STATUSES = new Set(["REJECTED", "RETIRED"]);

  function setTeStatusFilter(val) {
    if ($("te-filter-status")) $("te-filter-status").value = val;
    document.querySelectorAll("#te-pool-bar [data-te-pool]").forEach((b) => {
      b.classList.toggle("btn-blue", b.dataset.tePool === val);
    });
    refreshTitleEngineArchive();
  }

  async function refreshTitleEngineArchive() {
    if (!$("te-archive-tbody")) return;
    try {
      const stFilter = $("te-filter-status") ? $("te-filter-status").value : "READY_POOL";
      document.querySelectorAll("#te-pool-bar [data-te-pool]").forEach((b) => {
        b.classList.toggle("btn-blue", b.dataset.tePool === stFilter);
      });
      const batchFilter = $("te-filter-batch-sel") ? $("te-filter-batch-sel").value : "";
      const searchQ = $("te-filter-search") ? $("te-filter-search").value.trim() : "";
      const qs = new URLSearchParams({ limit: "500" });
      if (stFilter && stFilter !== "ALL") qs.set("status", stFilter);
      if (batchFilter) qs.set("batch_id", batchFilter);
      if (searchQ) qs.set("search", searchQ);

      const res = await api(`/api/title-engine/archive?${qs.toString()}`);
      const stats = res.stats || {};
      const bySt = stats.by_status || {};
      const readyCnt = stats.ready_count ?? ((bySt.PROVISIONAL || 0) + (bySt.ACCEPTED || 0) + (bySt.REVIEW || 0));
      const sentCnt = stats.dispatched_count ?? ((bySt.SENT_TO_OUTLINE || 0) + (bySt.RESERVED || 0) + (bySt.LOCKED || 0) + (bySt.SCRIPTING || 0) + (bySt.PUBLISHED || 0));
      const blkCnt = stats.blocked_count ?? ((bySt.REJECTED || 0) + (bySt.RETIRED || 0));
      if ($("te-cnt-ready")) $("te-cnt-ready").textContent = readyCnt;
      if ($("te-cnt-sent")) $("te-cnt-sent").textContent = sentCnt;
      if ($("te-cnt-blocked")) $("te-cnt-blocked").textContent = blkCnt;
      if ($("te-cnt-all")) $("te-cnt-all").textContent = stats.total || 0;
      if ($("te-archive-stats")) {
        $("te-archive-stats").textContent = `Kho Check Trùng: ${stats.total || 0} · Chưa đưa đi: ${readyCnt} · Đã đưa đi DY/KB: ${sentCnt} · Chặn trùng: ${blkCnt}`;
      }
      teArchiveCache = res.items || [];
      if (!teArchiveCache.length) {
        const emptyHint = stFilter === "READY_POOL"
          ? 'Đã đẩy hết tiêu đề sạch đi tạo Dàn ý / Kịch bản! Chọn tab "🔒 Đã Đưa Đi Tạo DY / KB" để xem các mã đã đẩy (vẫn lưu trong kho để Check Trùng 4 tầng).'
          : "Kho tiêu đề trống hoặc không có mã phù hợp bộ lọc.";
        $("te-archive-tbody").innerHTML = `<tr><td colspan="6" class="muted">${emptyHint}</td></tr>`;
        return;
      }

      $("te-archive-tbody").innerHTML = teArchiveCache.map((it) => {
        const sid = it.story_id || "";
        const stUp = String(it.status || "").toUpperCase();
        const isDispatched = TE_DISPATCHED_STATUSES.has(stUp);
        const isBlocked = TE_BLOCKED_STATUSES.has(stUp);
        const blockedPush = isBlocked || isDispatched;
        const lockReason = isDispatched
          ? "🔒 Mã này đã đưa đi tạo Dàn ý / Kịch bản — chỉ lưu để Check Trùng 4 tầng"
          : "Mã REJECTED/RETIRED bị khóa đẩy — chỉ giữ trong kho để chặn trùng";
        const checked = !blockedPush && teSelectedIds.has(sid) ? "checked" : "";
        const dupCls = it.dup_status === "PASS" || it.dup_status === "BASELINE" ? "pill-green" : (it.dup_status === "REVIEW" ? "pill-yellow" : "pill-red");
        const capCls = it.capacity_gate === "PASS" ? "pill-green" : (it.capacity_gate === "RISK" ? "pill-yellow" : "pill-red");
        const linkHtml = it.linked_ma_id
          ? `<div class="muted" style="margin-top:3px;">→ Tab 1: <strong>${escapeHtml(it.linked_ma_id)}</strong> <button class="btn btn-sm te-btn-open-proj" data-mid="${escapeHtml(it.linked_ma_id)}" type="button" style="padding:1px 5px;" title="Mở thư mục dự án ${escapeHtml(it.linked_ma_id)}">📂</button></div>`
          : "";
        const retireDisabled = (stUp === "LOCKED" || stUp === "SCRIPTING" || stUp === "PUBLISHED") ? "disabled" : "";
        return `
          <tr>
            <td><input type="checkbox" class="te-row-chk" data-sid="${escapeHtml(sid)}" ${checked} ${blockedPush ? `disabled title="${lockReason}"` : ""} /></td>
            <td class="mono">
              <div><strong>${escapeHtml(sid)}</strong></div>
              <div class="muted">${escapeHtml(it.batch_alias || "")} · ${escapeHtml(it.batch_id || "")}</div>
              ${linkHtml}
            </td>
            <td>
              <div style="font-weight:600; color:#f1f5f9;">${escapeHtml(it.title_ja || "")} <span class="muted">(${it.title_char_len || (it.title_ja || "").length}c)</span></div>
              ${it.title_vi ? `<div class="muted" style="margin-top:2px;">→ ${escapeHtml(it.title_vi)}</div>` : ""}
              ${it.mini_outline_vi ? `<div class="muted" style="margin-top:2px; font-size:11px;">${escapeHtml(it.mini_outline_vi).slice(0, 170)}${(it.mini_outline_vi || "").length > 170 ? "..." : ""}</div>` : ""}
            </td>
            <td>
              <div><span class="pill">${escapeHtml(it.pillar || "")}</span> <span class="pill">${escapeHtml(it.style_id || "")}</span> <span class="pill">${escapeHtml(it.mechanism_id || "")}</span>${it.seed_card_id ? ` <span class="pill pill-blue" title="${escapeHtml(it.seed_elements_brief || "")}">${escapeHtml(it.seed_card_id)}</span>` : ""}</div>
              <div style="margin-top:4px;">Điểm: <strong>${it.quality_score || 0}/100</strong> · Cap: <span class="pill ${capCls}">${escapeHtml(it.capacity_gate || "-")}</span></div>
              <div class="muted" style="font-size:11px; margin-top:2px;">vidIQ: ${escapeHtml(it.vidiq_verdict || "UNAVAILABLE")}</div>
            </td>
            <td>
              <div><span class="pill ${dupCls}">${escapeHtml(it.dup_status || "-")}</span> · Sim: <strong>${Number(it.max_story_sim || 0).toFixed(1)}%</strong></div>
              ${it.nearest_id ? `<div class="muted" style="font-size:11px;">Gần nhất: ${escapeHtml(it.nearest_id)}</div>` : ""}
              ${it.dup_reason ? `<div class="muted" style="font-size:11px;">${escapeHtml(it.dup_reason).slice(0, 90)}</div>` : ""}
            </td>
            <td>
              <div style="margin-bottom:5px;">${renderTeStatusBadge(it.status)}</div>
              <div class="row" style="gap:4px;">
                <button class="btn btn-sm btn-blue te-btn-view" data-sid="${escapeHtml(sid)}" type="button">👁️ Xem</button>
                <button class="btn btn-sm btn-danger te-btn-retire" data-sid="${escapeHtml(sid)}" type="button" ${retireDisabled}>🗑️ Xóa/Retire</button>
              </div>
            </td>
          </tr>
        `;
      }).join("");

      $("te-archive-tbody").querySelectorAll(".te-row-chk").forEach((chk) => {
        chk.addEventListener("change", () => {
          const sid = chk.dataset.sid;
          if (chk.checked) teSelectedIds.add(sid);
          else teSelectedIds.delete(sid);
        });
      });

      $("te-archive-tbody").querySelectorAll(".te-btn-view").forEach((btn) => {
        btn.addEventListener("click", () => {
          const rec = teArchiveCache.find((x) => x.story_id === btn.dataset.sid);
          if (!rec) return;
          const fp = rec.fingerprint || {};
          const detailText = [
            `=== NHẬT_DRAMA TITLE ENGINE RECORD ===`,
            `Global ID: ${rec.story_id} | Alias: ${rec.batch_alias || "-"} | Batch: ${rec.batch_id}`,
            `Status: ${rec.status} | Quality Score: ${rec.quality_score}/100 | Capacity: ${rec.capacity_gate} (${rec.capacity_reason || ""})`,
            `Check Trùng 4 Tầng: ${rec.dup_status} | Max Story Sim: ${rec.max_story_sim}% | Nearest: ${rec.nearest_id || "-"}`,
            `Lý do trùng/lỗi: ${rec.dup_reason || "Sạch"}`,
            `Issues: ${(rec.score_issues || []).join(", ") || "Không có"}`,
            ``,
            `TIÊU ĐỀ NHẬT (${(rec.title_ja || "").length} ký tự):`,
            `${rec.title_ja || ""}`,
            `DỊCH Ý VI: ${rec.title_vi || ""}`,
            `Pillar: ${rec.pillar} | Style: ${rec.style_id} | Mechanism: ${rec.mechanism_id} | POV: ${rec.pov}`,
            ...(rec.seed_card_id ? [`Thẻ Hạt Giống GF(41): ${rec.seed_card_id} (${rec.seed_category || "-"})`, `Chi tiết Thẻ: ${rec.seed_elements_brief || ""}`] : []),
            `Keywords gợi ý: ${(rec.keywords || []).join(", ")} (vidIQ: ${rec.vidiq_verdict})`,
            ``,
            `--- MINI-OUTLINE & HỆ THỐNG REVEAL ---`,
            `Quan hệ: ${rec.relation || ""}`,
            `Bối cảnh: ${rec.setting || ""}`,
            `Biến cố mở đầu (Trigger): ${rec.trigger || ""}`,
            `Xung đột: ${rec.conflict || ""}`,
            `Protagonist: ${rec.protagonist_want_wound || ""}`,
            `Antagonist: ${rec.antagonist_motive || ""}`,
            `Vật chứng & Nguồn tiếp cận: ${rec.evidence_proof || ""} | ${rec.proof_origin || ""}`,
            `Reveal 1 (Fact): ${rec.reveal_1 || ""}`,
            `Reveal 2 (Deeper Fact): ${rec.reveal_2 || ""}`,
            `Reveal 3 (Đảo nghĩa): ${rec.reveal_3 || ""}`,
            `Payoff & Callback: ${rec.payoff || ""} | ${rec.callback || ""}`,
            `Câu hỏi giữ chân (Title Promise): ${rec.title_promise || ""}`,
            `Mini-Outline VI: ${rec.mini_outline_vi || ""}`,
            `Ghi chú logic: ${rec.logic_risk_note || ""}`,
            `Góc Thumbnail: ${rec.thumbnail_angle || ""}`,
            ``,
            `--- 10 TRỤC DẤU VÂN TAY ---`,
            ...Object.entries(fp).map(([k, v]) => `- ${k}: ${v}`),
          ].join("\n");
          openPlainTextModal(`Chi tiết Tiêu đề ${rec.story_id}`, detailText);
        });
      });

      $("te-archive-tbody").querySelectorAll(".te-btn-open-proj").forEach((btn) => {
        btn.addEventListener("click", () => {
          openFolder("", "project", btn.dataset.mid || "");
        });
      });

      $("te-archive-tbody").querySelectorAll(".te-btn-retire").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const sid = btn.dataset.sid;
          if (!confirm(`Đánh dấu RETIRED cho mã ${sid}? (Hệ thống vẫn giữ chữ ký để không bao giờ tạo trùng lại)`)) return;
          try {
            await api(`/api/title-engine/archive/${encodeURIComponent(sid)}`, "DELETE");
            teSelectedIds.delete(sid);
            refreshTitleEngineArchive();
          } catch (e) { alert(e.message); }
        });
      });
    } catch (_) {}
  }

  async function pollTitleEngineStatus() {
    if (!$("te-step-text")) return;
    try {
      const st = await api("/api/title-engine/status");
      const pct = Math.round(st.progress || 0);
      $("te-step-text").textContent = st.step || "Sẵn sàng";
      $("te-pct-text").textContent = `${pct}%`;
      $("te-progress-bar").style.width = `${pct}%`;
      $("te-status-msg").textContent = st.message || "";
      if ($("btn-te-stop")) $("btn-te-stop").classList.toggle("hidden", !st.running);
      if ($("btn-te-generate")) $("btn-te-generate").disabled = !!st.running;
      if ($("btn-te-research")) $("btn-te-research").disabled = !!st.running;
      if ($("btn-te-create-project")) $("btn-te-create-project").disabled = !!st.running;
      if ($("btn-te-sync-project-archive")) $("btn-te-sync-project-archive").disabled = !!st.running;
      if (st.last_research) {
        renderResearchSummary(st.last_research);
        if (st.last_research.title_project_url && $("te-project-url") && !$("te-project-url").value.trim()) {
          $("te-project-url").value = st.last_research.title_project_url;
        }
      }

      if (st.running) {
        teWasRunning = true;
        clearTimeout(tePollTimer);
        tePollTimer = setTimeout(pollTitleEngineStatus, 1500);
      } else {
        if (teWasRunning) {
          teWasRunning = false;
          await refreshTitleEngineConfig();
          await refreshTitleEngineBatches(true);
          await refreshTitleEngineArchive();
        }
      }
    } catch (_) {}
  }

  async function refreshTitleEngineAll() {
    await Promise.all([
      refreshTitleEngineConfig(),
      refreshTitleEngineBatches(false),
      refreshTitleEngineArchive(),
      pollTitleEngineStatus(),
    ]);
  }

  if ($("te-cg-acc")) {
    $("te-cg-acc").addEventListener("change", async () => {
      const newAcc = $("te-cg-acc").value || "acc_1";
      const mappedUrl = teProjectsByAcc[newAcc] || "";
      if ($("te-project-url")) $("te-project-url").value = mappedUrl;
      updateTitleProjectSyncBadge(mappedUrl);
      try {
        const res = await api("/api/title-engine/config", "POST", {
          chatgpt_acc_id: newAcc,
          title_project_url: mappedUrl,
        });
        if (res && res.config) {
          teProjectsByAcc = res.config.title_projects_by_acc || teProjectsByAcc;
          teSyncedProjects = res.config.synced_title_projects || teSyncedProjects;
          if ($("te-project-url")) $("te-project-url").value = res.config.title_project_url || "";
          updateTitleProjectSyncBadge(res.config.title_project_url || "");
        }
      } catch (_) {}
    });
  }

  if ($("te-project-url")) {
    $("te-project-url").addEventListener("input", () => updateTitleProjectSyncBadge());
  }

  if ($("btn-te-create-project")) {
    $("btn-te-create-project").addEventListener("click", async () => {
      const cfg = collectTitleEngineConfig();
      const btn = $("btn-te-create-project");
      const oldTxt = btn.textContent;
      btn.disabled = true;
      btn.textContent = "⏳ Đang tạo Project-only & nạp bảng tiêu đề...";
      try {
        await api("/api/title-engine/config", "POST", cfg);
        const res = await api("/api/title-engine/ensure-project", "POST", {
          acc_id: cfg.chatgpt_acc_id,
          project_name: cfg.title_project_name,
          force_new: true,
          sync_archive: cfg.auto_upload_archive_on_new_project,
          auto_rotate: cfg.auto_rotate_account,
        });
        await refreshTitleEngineConfig();
        const rotNote = res.auto_rotated ? `\n🔁 Đã tự xoay tài khoản: ${res.from_acc_id} → ${res.acc_id}` : "";
        const syncNote = res.synced
          ? `\n📤 Đã nạp ${res.synced_count || 0} tiêu đề từ máy (${res.sync_method || "ok"}) lên Project mới!`
          : "";
        alert(`✅ Đã tạo Project-only riêng cho Tìm Tiêu Đề (${res.acc_id || cfg.chatgpt_acc_id}):\n${res.project_url}${rotNote}${syncNote}`);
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
      const cfg = collectTitleEngineConfig();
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
        await refreshTitleEngineConfig();
        const rotNote = res.auto_rotated ? `\n🔁 Đã tự xoay Nick: ${res.from_acc_id} → ${res.acc_id}` : "";
        alert(`✅ Đã đồng bộ ${res.synced_count || 0} tiêu đề đã lưu ở máy lên Project (${res.sync_method || "ok"}):\n${res.project_url}${rotNote}`);
      } catch (e) {
        alert(e.message);
      } finally {
        btn.disabled = false;
        btn.textContent = oldTxt;
      }
    });
  }

  if ($("btn-te-save-cfg")) {
    $("btn-te-save-cfg").addEventListener("click", async () => {
      try {
        await api("/api/title-engine/config", "POST", collectTitleEngineConfig());
        alert("✅ Đã lưu cấu hình Title Engine.");
      } catch (e) { alert(e.message); }
    });
  }

  if ($("btn-te-shuffle-seeds")) {
    $("btn-te-shuffle-seeds").addEventListener("click", async () => {
      const cfg = collectTitleEngineConfig();
      try {
        const res = await api("/api/title-engine/seeds/shuffle", "POST", {
          seed_categories: cfg.seed_categories,
          count: 56,
          custom_keywords: cfg.keywords,
          save: false,
        });
        if ($("te-keywords") && Array.isArray(res.keywords)) {
          $("te-keywords").value = res.keywords.join("\n");
        }
        refreshTitleEngineSeedCatalog(cfg.seed_categories);
      } catch (e) { alert(e.message); }
    });
  }

  if ($("btn-te-preview-cards")) {
    $("btn-te-preview-cards").addEventListener("click", async () => {
      const cats = getSelectedSeedCategories();
      try {
        const qs = new URLSearchParams({ count: "10" });
        if (cats.length) qs.set("categories", cats.join(","));
        const res = await api(`/api/title-engine/seeds/preview-cards?${qs.toString()}`);
        const cards = res.cards || [];
        const txt = [
          `DỰ KIẾN GIEO 10 THẺ YẾU TỐ GF(41) KẾ TIẾP (Bắt đầu từ S${String(res.start_card_id || 1).padStart(5, "0")} · Chống trùng cấu trúc <=23%):`,
          "",
          ...cards.map((c, idx) => `${idx + 1}. ${c.seed_summary}`),
        ].join("\n\n");
        openPlainTextModal("Xem thử 10 Thẻ Yếu Tố GF(41) Đa Trục", txt);
      } catch (e) { alert(e.message); }
    });
  }

  if ($("btn-te-research")) {
    $("btn-te-research").addEventListener("click", async () => {
      const cfg = collectTitleEngineConfig();
      try {
        await api("/api/title-engine/config", "POST", cfg);
        await api("/api/title-engine/research", "POST", {
          keywords: cfg.keywords,
          seed_categories: cfg.seed_categories,
          rotate_keywords: cfg.rotate_research_keywords,
          competitor_channels: cfg.competitor_channels,
          vidiq_raw_import: cfg.vidiq_raw_import,
          use_ytdlp: cfg.use_ytdlp_search,
          use_chatgpt_web: cfg.use_chatgpt_web,
          acc_id: cfg.chatgpt_acc_id,
        });
        teWasRunning = true;
        pollTitleEngineStatus();
      } catch (e) { alert(e.message); }
    });
  }

  if ($("btn-te-generate")) {
    $("btn-te-generate").addEventListener("click", async () => {
      const cfg = collectTitleEngineConfig();
      try {
        await api("/api/title-engine/config", "POST", cfg);
        await api("/api/title-engine/generate", "POST", {
          count: cfg.default_count,
          raw_count: cfg.default_count,
          auto_fill: cfg.auto_fill_until_target,
          select_all_qualified: cfg.select_all_qualified,
          keywords: cfg.keywords,
          seed_categories: cfg.seed_categories,
          rotate_keywords: cfg.rotate_research_keywords,
          use_story_cards: cfg.use_story_cards,
          competitor_channels: cfg.competitor_channels,
          vidiq_raw_import: cfg.vidiq_raw_import,
          run_research: cfg.auto_research_before_generate,
          dup_max: cfg.dup_max,
          score_min: cfg.score_min,
          repair_max: cfg.repair_max,
          use_chatgpt_web: cfg.use_chatgpt_web,
          acc_id: cfg.chatgpt_acc_id,
        });
        teWasRunning = true;
        pollTitleEngineStatus();
      } catch (e) { alert(e.message); }
    });
  }

  if ($("btn-te-stop")) {
    $("btn-te-stop").addEventListener("click", () => api("/api/title-engine/stop", "POST", {}).catch((e) => alert(e.message)));
  }

  if ($("btn-te-view-file")) {
    $("btn-te-view-file").addEventListener("click", async () => {
      const bid = $("te-batch-select") ? $("te-batch-select").value : "";
      const fn = $("te-batch-file-select") ? $("te-batch-file-select").value : "";
      if (!bid || !fn) return alert("Chưa chọn Batch hoặc File để xem.");
      try {
        const res = await api(`/api/title-engine/batch/${encodeURIComponent(bid)}/file/${encodeURIComponent(fn)}`);
        openPlainTextModal(`${bid} / ${res.filename || fn}`, res.content || "");
      } catch (e) { alert(e.message); }
    });
  }

  if ($("btn-te-open-batch-dir")) {
    $("btn-te-open-batch-dir").addEventListener("click", () => openFolder(teBatchesDir || "", "batches"));
  }
  if ($("btn-te-open-selected-batch")) {
    $("btn-te-open-selected-batch").addEventListener("click", () => {
      const bid = $("te-batch-select") ? $("te-batch-select").value.trim() : "";
      if (!bid) return openFolder(teBatchesDir || "", "batches");
      openFolder("", "batch", bid);
    });
  }

  if ($("btn-te-sync-kho")) {
    $("btn-te-sync-kho").addEventListener("click", async () => {
      try {
        const res = await api("/api/title-engine/sync-kho", "POST", {});
        $("te-ext-result").textContent = `✅ Đã đồng bộ kho projects_kho: Thêm ${res.added || 0} bài, Cập nhật ${res.updated || 0} bài (Tổng kho tiêu đề: ${res.total || 0}).`;
        refreshTitleEngineArchive();
      } catch (e) { alert(e.message); }
    });
  }

  if ($("btn-te-check-dup")) {
    $("btn-te-check-dup").addEventListener("click", async () => {
      const raw = ($("te-ext-input") ? $("te-ext-input").value : "").trim();
      if (!raw) return alert("Vui lòng dán tiêu đề Nhật vào ô kiểm tra.");
      try {
        $("te-ext-result").textContent = "Đang chấm check trùng 4 tầng qua 9router...";
        const res = await api("/api/title-engine/check-dup", "POST", {
          raw_text: raw,
          dup_max: Number(($("te-dup-max") && $("te-dup-max").value) || 50),
        });
        const items = res.items || [];
        $("te-ext-result").innerHTML = items.map((c) => {
          const cls = c.dup_status === "PASS" ? "pill-green" : (c.dup_status === "REVIEW" ? "pill-yellow" : "pill-red");
          return `<div style="margin-bottom:4px;"><span class="pill ${cls}">${escapeHtml(c.dup_status)}</span> <strong>${Number(c.max_story_sim || 0).toFixed(1)}%</strong> (${escapeHtml(c.nearest_id || "-")}) — ${escapeHtml(c.title_ja)} <span class="muted">[${escapeHtml(c.dup_reason || "")}]</span></div>`;
        }).join("") || "Không có kết quả.";
      } catch (e) {
        $("te-ext-result").textContent = "❌ " + e.message;
      }
    });
  }

  if ($("btn-te-import-archive")) {
    $("btn-te-import-archive").addEventListener("click", async () => {
      const raw = ($("te-ext-input") ? $("te-ext-input").value : "").trim();
      if (!raw) return alert("Vui lòng dán danh sách tiêu đề hoặc CSV cần nhập vào Kho Lưu.");
      try {
        const res = await api("/api/title-engine/import-archive", "POST", { raw_text: raw });
        $("te-ext-result").textContent = `✅ Đã nhập ${res.imported || 0} tiêu đề mới (bỏ qua ${res.collisions || 0} tiêu đề trùng Exact). Tổng kho: ${res.total || 0} bài.`;
        $("te-ext-input").value = "";
        refreshTitleEngineArchive();
      } catch (e) { alert(e.message); }
    });
  }

  if ($("te-filter-status")) $("te-filter-status").addEventListener("change", refreshTitleEngineArchive);
  document.querySelectorAll("#te-pool-bar [data-te-pool]").forEach((b) => {
    b.addEventListener("click", () => setTeStatusFilter(b.dataset.tePool));
  });
  if ($("te-filter-batch-sel")) $("te-filter-batch-sel").addEventListener("change", refreshTitleEngineArchive);
  if ($("te-filter-search")) {
    let teSearchDebounce = null;
    $("te-filter-search").addEventListener("input", () => {
      clearTimeout(teSearchDebounce);
      teSearchDebounce = setTimeout(refreshTitleEngineArchive, 250);
    });
  }

  if ($("te-chk-all")) {
    $("te-chk-all").addEventListener("change", () => {
      const checked = $("te-chk-all").checked;
      document.querySelectorAll("#te-archive-tbody .te-row-chk:not(:disabled)").forEach((chk) => {
        chk.checked = checked;
        if (checked) teSelectedIds.add(chk.dataset.sid);
        else teSelectedIds.delete(chk.dataset.sid);
      });
    });
  }

  if ($("btn-te-select-clean")) {
    $("btn-te-select-clean").addEventListener("click", () => {
      let cnt = 0;
      document.querySelectorAll("#te-archive-tbody .te-row-chk:not(:disabled)").forEach((chk) => {
        chk.checked = true;
        teSelectedIds.add(chk.dataset.sid);
        cnt += 1;
      });
      if (!cnt) alert("Không có mã sạch nào đang hiển thị để chọn.");
    });
  }

  async function pushSelectedTitlesToOutlines(runNow) {
    const picked = Array.from(teSelectedIds).filter((sid) => {
      const rec = teArchiveCache.find((x) => x.story_id === sid);
      if (!rec) return true;
      const u = String(rec.status || "").toUpperCase();
      return !TE_BLOCKED_STATUSES.has(u) && !TE_DISPATCHED_STATUSES.has(u);
    });
    if (!picked.length) return alert("Hãy tick chọn ít nhất 1 mã tiêu đề chưa đưa đi ở bảng dưới trước!");
    try {
      const res = await api("/api/title-engine/push-to-outlines", "POST", {
        story_ids: picked,
        run_outlines_now: !!runNow,
        ai_provider: $("ai-provider-select") ? $("ai-provider-select").value : "chatgpt_web",
        preferred_acc_id: ($("acc-select") && $("acc-select").value) || null,
      });
      teSelectedIds.clear();
      if ($("te-chk-all")) $("te-chk-all").checked = false;
      const idsTxt = (res.ma_ids || []).join(", ");
      const targetFilter = (runNow && res.run_started) ? "running_now" : "queue_pending";
      lastBatchFinishNotice = res.run_error
        ? `⚠️ Đã đẩy ${res.pushed_count || 0} mã (${idsTxt}) sang Tab 1 nhưng chưa tự chạy: ${res.run_error}`
        : `✅ Đã đẩy ${res.pushed_count || 0} mã (${idsTxt}) sang Tab 1${runNow ? " — đang chạy STEP 3 Dàn Ý (dừng chờ kiểm tra trước khi viết KB)!" : " (ở trạng thái Chờ chạy Dàn Ý)."}`;
      if ($("ideas-filter")) setIdeasFilter(targetFilter);
      const tabWriterBtn = document.querySelector('.tab-btn[data-tab="tab-write"]');
      if (tabWriterBtn) tabWriterBtn.click();
      await Promise.all([refreshTitleEngineArchive(), refreshIdeas()]);
      const hasRunning = ideasCache.some((x) => x.status === "RUNNING");
      if ($("ideas-filter") && $("ideas-filter").value === "running_now" && !hasRunning && !res.run_started) {
        setIdeasFilter("queue_pending");
      }
      if (runNow) pollWriteStatus();
      if (res.run_error) {
        alert(`Đã đẩy ${res.pushed_count || 0} mã (${idsTxt}) sang Tab 1, nhưng chưa tự chạy được Dàn Ý:\n${res.run_error}`);
      }
    } catch (e) { alert(e.message); }
  }

  if ($("btn-te-push-outlines")) {
    $("btn-te-push-outlines").addEventListener("click", () => pushSelectedTitlesToOutlines(false));
  }
  if ($("btn-te-push-and-run")) {
    $("btn-te-push-and-run").addEventListener("click", () => pushSelectedTitlesToOutlines(true));
  }

  // -------------------- Init --------------------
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
      onAfterDistributionChange: () => { refreshIdeas(); refreshClusterSummary(); },
    });
  }
  if (window.StudioProjectHealthUI) {
    window.StudioProjectHealthUI.init({
      hostId: "cg-health-panel-host",
      showProjectList: false,
      onChanged: () => { refreshIdeas(); refreshAccounts(); refreshCgProjects(false); },
    });
  }
  refreshAccounts();
  refreshIdeas();
  refreshCgProjects(true);
  refreshStoryStatus();
  pollWriteStatus();
  refreshClusterSummary();
  refreshTitleEngineAll();
  refreshLogs();
  setInterval(refreshAccounts, 12000);
  setInterval(refreshLogs, 5000);
  setInterval(() => {
    if (!writePollTimer) pollWriteStatus();
  }, 4000);
})();
