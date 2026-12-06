// Shared UI Widget: Bảng Thống Kê Nhóm/Cụm & Phân Bổ Kịch Bản Sang Nhiều Kênh (dùng chung cho nhat_drama & padre_mx)
(() => {
  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  async function reqJson(url, method = "GET", body = null) {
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

  let _hostGroupEl = null;
  let _hostDistEl = null;
  let _hooks = {};
  let _state = null;
  let _statsTab = "script"; // "script" | "outline"
  let _selectedGroupIds = new Set();
  let _selectedTab1OverrideIds = [];
  let _lastPreview = null;

  function _injectStylesOnce() {
    if (document.getElementById("studio-dist-shared-css")) return;
    const st = document.createElement("style");
    st.id = "studio-dist-shared-css";
    st.textContent = `
      .sd-box { background: rgba(15, 23, 42, 0.72); border: 1px solid #334155; border-radius: 10px; padding: 12px 14px; margin-bottom: 12px; }
      .sd-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 10px; }
      .sd-title { font-weight: 700; font-size: 14px; color: #f8fafc; }
      .sd-kpi-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(145px, 1fr)); gap: 8px; margin-bottom: 10px; }
      .sd-kpi { background: #0b1220; border: 1px solid #28354d; border-radius: 8px; padding: 8px 10px; }
      .sd-kpi-lbl { font-size: 11px; color: #94a3b8; }
      .sd-kpi-val { font-size: 18px; font-weight: 800; color: #f8fafc; margin-top: 2px; }
      .sd-pill { display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 11px; font-weight: 700; border: 1px solid transparent; margin: 1px 2px; }
      .sd-pill-ok { background: rgba(16,185,129,0.16); color: #6ee7b7; border-color: rgba(16,185,129,0.35); }
      .sd-pill-warn { background: rgba(245,158,11,0.16); color: #fcd34d; border-color: rgba(245,158,11,0.35); }
      .sd-pill-bad { background: rgba(239,68,68,0.16); color: #fca5a5; border-color: rgba(239,68,68,0.35); }
      .sd-pill-blue { background: rgba(59,130,246,0.16); color: #93c5fd; border-color: rgba(59,130,246,0.35); }
      .sd-btn { border: 1px solid #334155; background: #1e293b; color: #e2e8f0; padding: 5px 9px; border-radius: 6px; cursor: pointer; font-size: 12px; font-weight: 600; }
      .sd-btn:hover { filter: brightness(1.15); border-color: #64748b; }
      .sd-btn-blue { background: #2563eb; border-color: #3b82f6; color: #fff; }
      .sd-btn-green { background: #059669; border-color: #10b981; color: #fff; }
      .sd-btn-amber { background: #b45309; border-color: #f59e0b; color: #fff; }
      .sd-btn-red { background: #991b1b; border-color: #ef4444; color: #fff; }
      .sd-grid-ch { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px; margin-top: 10px; }
      .sd-ch-card { background: #0b1220; border: 1px solid #28354d; border-radius: 8px; padding: 10px 12px; display: flex; flex-direction: column; gap: 6px; }
      .sd-tbl-wrap { max-height: 280px; overflow-y: auto; border: 1px solid #28354d; border-radius: 8px; }
      .sd-tbl { width: 100%; border-collapse: collapse; font-size: 12px; }
      .sd-tbl th, .sd-tbl td { padding: 7px 8px; border-bottom: 1px solid #28354d; text-align: left; vertical-align: middle; }
      .sd-tbl th { background: #111c30; color: #94a3b8; position: sticky; top: 0; z-index: 2; }
      .sd-in { background: #09101d; color: #f8fafc; border: 1px solid #334155; border-radius: 6px; padding: 5px 8px; font-size: 12px; }
    `;
    document.head.appendChild(st);
  }

  function _getSelectedTab1Ids() {
    if (Array.isArray(_selectedTab1OverrideIds) && _selectedTab1OverrideIds.length) {
      return _selectedTab1OverrideIds.slice();
    }
    if (typeof _hooks.getSelectedTab1Ids === "function") {
      try {
        return _hooks.getSelectedTab1Ids() || [];
      } catch (_) {}
    }
    return [];
  }

  function renderGroupStats() {
    if (!_hostGroupEl) return;
    const ov = _state || {};
    const gs = ov.group_stats || {};
    const kpi = gs.kpis || {};
    const scriptRows = Array.isArray(gs.script_groups) ? gs.script_groups : [];
    const outlineRows = Array.isArray(gs.outline_groups) ? gs.outline_groups : [];

    const validIds = new Set(scriptRows.map((r) => r.group_id));
    Array.from(_selectedGroupIds).forEach((gid) => {
      if (!validIds.has(gid)) _selectedGroupIds.delete(gid);
    });

    const kpiHtml = `
      <div class="sd-kpi-row">
        <div class="sd-kpi"><div class="sd-kpi-lbl">KB Đã Viết Xong</div><div class="sd-kpi-val" style="color:#34d399;">${gs.total_completed_scripts ?? 0}</div></div>
        <div class="sd-kpi"><div class="sd-kpi-lbl">🔴 Cụm Trùng &gt; 30%</div><div class="sd-kpi-val" style="color:#f87171;">${kpi.cluster_count ?? 0} cụm (${kpi.cluster_scripts_count ?? 0} KB)</div></div>
        <div class="sd-kpi"><div class="sd-kpi-lbl">⏳ Chờ Nhóm (&le; 30%)</div><div class="sd-kpi-val" style="color:#fbbf24;">${kpi.waiting_under_30_count ?? 0} KB</div></div>
        <div class="sd-kpi"><div class="sd-kpi-lbl">📺 Đã Phân Bổ Kênh</div><div class="sd-kpi-val" style="color:#60a5fa;">${gs.total_assigned_scripts ?? 0}</div></div>
        <div class="sd-kpi"><div class="sd-kpi-lbl">🔁 Cụm Chờ Thêm Kênh</div><div class="sd-kpi-val" style="color:#c084fc;">${kpi.held_cluster_overflow_count ?? 0} KB</div></div>
        <div class="sd-kpi"><div class="sd-kpi-lbl">⏳ Tổng Chưa Phân Bổ</div><div class="sd-kpi-val">${gs.total_unassigned_scripts ?? 0}</div></div>
      </div>
    `;

    let tableHtml = "";
    if (_statsTab === "script") {
      if (!scriptRows.length) {
        tableHtml = `<div style="padding:12px; color:#94a3b8;">Chưa có dữ liệu nhóm kịch bản. Hãy bấm <strong>Check Trùng Kịch Bản &amp; Phân Loại Kho</strong> (hoặc viết xong KB ở Tab 1).</div>`;
      } else {
        tableHtml = `
          <div class="sd-tbl-wrap">
            <table class="sd-tbl">
              <thead>
                <tr>
                  <th style="width:30px; text-align:center;"><input type="checkbox" id="sd-chk-all-groups" title="Chọn tất cả nhóm để phân bổ" /></th>
                  <th>Nhóm / Cụm Sau Phân Loại</th>
                  <th style="width:110px;">Số Lượng KB</th>
                  <th style="width:85px;">Trùng Max</th>
                  <th style="width:105px;">Chưa Phân Bổ</th>
                  <th>Đã Phân Bổ Theo Kênh</th>
                  <th style="width:230px;">Thao Tác Nhanh</th>
                </tr>
              </thead>
              <tbody>
                ${scriptRows
                  .map((r) => {
                    const isEligible = !!r.eligible_for_distribution;
                    const pillCls =
                      r.group_type === "cluster"
                        ? "sd-pill-bad"
                        : r.group_type === "mild_overlap"
                        ? "sd-pill-warn"
                        : r.group_type === "seed_clean"
                        ? "sd-pill-ok"
                        : "sd-pill-blue";
                    const bd = r.channel_breakdown || {};
                    const chBadges = Object.keys(bd).length
                      ? Object.entries(bd)
                          .map(([cn, cnt]) => `<span class="sd-pill sd-pill-blue">${esc(cn)}: ${cnt}</span>`)
                          .join("")
                      : (isEligible
                          ? '<span style="color:#64748b;">Chưa chia kênh</span>'
                          : '<span style="color:#fbbf24; font-size:11px;">Tạm giữ &le; 30% (chưa chia)</span>');
                    const trimTxt = r.trimmed_count > 0 ? ` <span class="sd-pill sd-pill-warn">✂️ ${r.trimmed_count} vượt giới hạn</span>` : "";
                    const unTxt = !isEligible
                      ? `<span class="sd-pill sd-pill-warn" title="${esc(r.waiting_reason || "")}">⏳ Chờ nhóm &gt;30% (${r.unassigned_count ?? r.ready_script_count ?? 0})</span>`
                      : (r.unassigned_count > 0
                          ? `<span class="sd-pill sd-pill-warn">${r.unassigned_count} chờ kênh</span>`
                          : `<span class="sd-pill sd-pill-ok">✅ Đủ</span>`);
                    const checkedAttr = isEligible && _selectedGroupIds.has(r.group_id) ? "checked" : "";
                    const samplePreview = (r.members || []).slice(0, 6).join(", ") + ((r.members || []).length > 6 ? "..." : "");
                    return `
                      <tr style="${isEligible ? "" : "opacity:0.86; background:rgba(245,158,11,0.04);"}">
                        <td style="text-align:center;">
                          ${isEligible
                            ? `<input type="checkbox" class="sd-grp-chk" value="${esc(r.group_id)}" ${checkedAttr} />`
                            : `<span title="Bài <= 30% tạm chưa phân bổ đến khi có nhóm > 30%">⏳</span>`}
                        </td>
                        <td>
                          <div><span class="sd-pill ${pillCls}">${esc(r.short_label)}</span>${trimTxt}</div>
                          <div style="font-size:11px; color:#94a3b8; margin-top:2px;">${esc(r.group_id)} · Mã: ${esc(samplePreview)}</div>
                        </td>
                        <td><strong>${r.count} kịch bản</strong>${r.ready_script_count !== undefined && r.ready_script_count !== r.count ? `<div style="font-size:10.5px; color:#6ee7b7;">(${r.ready_script_count} đã xong KB)</div>` : ""}</td>
                        <td><strong>${r.max_pct ?? 0}%</strong></td>
                        <td>${unTxt}</td>
                        <td>${chBadges}</td>
                        <td>
                          <div style="display:flex; flex-wrap:wrap; gap:4px;">
                            ${r.folder ? `<button type="button" class="sd-btn" data-sd-open-grp="${esc(r.folder)}">📂 Folder</button>` : ""}
                            <button type="button" class="sd-btn sd-btn-blue" data-sd-filter-grp="${esc(r.group_id)}" data-sd-tier="${esc(r.tier)}">🔍 Xem</button>
                            ${isEligible ? `<button type="button" class="sd-btn sd-btn-green" data-sd-dist-grp="${esc(r.group_id)}">📺 Chia Cụm (1/Kênh)</button>` : ""}
                          </div>
                        </td>
                      </tr>
                    `;
                  })
                  .join("")}
              </tbody>
            </table>
          </div>
        `;
      }
    } else {
      if (!outlineRows.length) {
        tableHtml = `<div style="padding:12px; color:#94a3b8;">Chưa có báo cáo Check Trùng Dàn Ý. Bấm nút <strong>Check Trùng Dàn Ý</strong> để thống kê từng cụm dàn ý.</div>`;
      } else {
        tableHtml = `
          <div class="sd-tbl-wrap">
            <table class="sd-tbl">
              <thead>
                <tr>
                  <th>Nhóm / Cụm Dàn Ý</th>
                  <th style="width:110px;">Số Lượng DY</th>
                  <th style="width:85px;">Trùng Max</th>
                  <th>Thành Viên &amp; Đại Diện Giữ</th>
                  <th style="width:185px;">Thao Tác</th>
                </tr>
              </thead>
              <tbody>
                ${outlineRows
                  .map((r) => {
                    const pillCls =
                      r.group_type === "outline_pass"
                        ? "sd-pill-ok"
                        : r.group_type === "outline_cluster"
                        ? "sd-pill-bad"
                        : "sd-pill-warn";
                    const refsSet = new Set(r.refs || []);
                    const memsHtml = (r.members || [])
                      .slice(0, 12)
                      .map((m) => {
                        if (refsSet.has(m)) return `<span class="sd-pill sd-pill-blue">${esc(m)} (KB gốc)</span>`;
                        if (r.keep_id === m) return `<span class="sd-pill sd-pill-ok">${esc(m)} (Giữ)</span>`;
                        return `<span class="sd-pill">${esc(m)}</span>`;
                      })
                      .join("") + ((r.members || []).length > 12 ? ` <span style="color:#94a3b8;">+${r.members.length - 12} mã nữa</span>` : "");
                    const ovTxt = r.overflow_deleted_count > 0 ? ` <span class="sd-pill sd-pill-bad">🗑️ tự xóa ${r.overflow_deleted_count} dư</span>` : "";
                    return `
                      <tr>
                        <td><span class="sd-pill ${pillCls}">${esc(r.short_label)}</span>${ovTxt}</td>
                        <td><strong>${r.count} dàn ý</strong></td>
                        <td><strong>${r.max_pct ?? 0}%</strong></td>
                        <td>${memsHtml || "—"}</td>
                        <td>
                          <div style="display:flex; gap:4px;">
                            ${r.folder ? `<button type="button" class="sd-btn" data-sd-open-grp="${esc(r.folder)}">📂 Mở Cụm</button>` : ""}
                            <button type="button" class="sd-btn sd-btn-blue" data-sd-view-outline="1">🔍 Xem Trong Bảng</button>
                          </div>
                        </td>
                      </tr>
                    `;
                  })
                  .join("")}
              </tbody>
            </table>
          </div>
        `;
      }
    }

    _hostGroupEl.innerHTML = `
      <div class="sd-box">
        <div class="sd-head">
          <div class="sd-title">📊 Bảng Thống Kê Nhóm &amp; Cụm Sau Phân Loại (${_selectedGroupIds.size ? `đang tích ${_selectedGroupIds.size} nhóm để chia` : "nhìn tổng quan số KB từng cụm"})</div>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <button type="button" class="sd-btn ${_statsTab === "script" ? "sd-btn-blue" : ""}" id="sd-tab-stat-script">📦 Cụm Kịch Bản (${scriptRows.length})</button>
            <button type="button" class="sd-btn ${_statsTab === "outline" ? "sd-btn-blue" : ""}" id="sd-tab-stat-outline">🧩 Cụm Dàn Ý (${outlineRows.length})</button>
            <button type="button" class="sd-btn sd-btn-green" id="sd-btn-dist-selected-groups">📺 Phân Bổ Các Nhóm Đã Tích (${_selectedGroupIds.size})</button>
          </div>
        </div>
        ${kpiHtml}
        ${tableHtml}
      </div>
    `;

    const tabSc = _hostGroupEl.querySelector("#sd-tab-stat-script");
    if (tabSc) tabSc.addEventListener("click", () => { _statsTab = "script"; renderGroupStats(); });
    const tabOl = _hostGroupEl.querySelector("#sd-tab-stat-outline");
    if (tabOl) tabOl.addEventListener("click", () => { _statsTab = "outline"; renderGroupStats(); });

    const chkAll = _hostGroupEl.querySelector("#sd-chk-all-groups");
    if (chkAll) {
      chkAll.addEventListener("change", (e) => {
        const ck = !!e.target.checked;
        _hostGroupEl.querySelectorAll(".sd-grp-chk").forEach((el) => {
          el.checked = ck;
          if (ck) _selectedGroupIds.add(el.value);
          else _selectedGroupIds.delete(el.value);
        });
        renderGroupStats();
        renderDistPanel();
      });
    }
    _hostGroupEl.querySelectorAll(".sd-grp-chk").forEach((el) => {
      el.addEventListener("change", () => {
        if (el.checked) _selectedGroupIds.add(el.value);
        else _selectedGroupIds.delete(el.value);
        renderGroupStats();
        renderDistPanel();
      });
    });

    _hostGroupEl.querySelectorAll("[data-sd-open-grp]").forEach((b) => {
      b.addEventListener("click", () => _openFolder(b.dataset.sdOpenGrp || "", "classify"));
    });
    _hostGroupEl.querySelectorAll("[data-sd-filter-grp]").forEach((b) => {
      b.addEventListener("click", () => {
        if (typeof _hooks.onFilterGroup === "function") {
          _hooks.onFilterGroup(b.dataset.sdFilterGrp || "", b.dataset.sdTier || "");
        }
      });
    });
    _hostGroupEl.querySelectorAll("[data-sd-view-outline]").forEach((b) => {
      b.addEventListener("click", () => {
        if (typeof _hooks.onViewOutlineReport === "function") _hooks.onViewOutlineReport();
      });
    });
    _hostGroupEl.querySelectorAll("[data-sd-dist-grp]").forEach((b) => {
      b.addEventListener("click", async () => {
        const gid = b.dataset.sdDistGrp || "";
        _selectedGroupIds = new Set([gid]);
        renderGroupStats();
        renderDistPanel("specific_groups");
        await _previewCurrentDist("specific_groups");
      });
    });
    const distSelBtn = _hostGroupEl.querySelector("#sd-btn-dist-selected-groups");
    if (distSelBtn) {
      distSelBtn.addEventListener("click", async () => {
        if (!_selectedGroupIds.size) {
          alert("Hãy tích chọn ít nhất 1 Nhóm/Cụm ở bảng thống kê bên dưới (hoặc chọn mode Chia tất cả trong khung Phân Bổ).");
          return;
        }
        renderDistPanel("specific_groups");
        await _previewCurrentDist("specific_groups");
        if (_hostDistEl) _hostDistEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
      });
    }
  }

  function _collectChannelsFromDom() {
    if (!_hostDistEl) return (_state && _state.channels) || [];
    const rows = Array.from(_hostDistEl.querySelectorAll(".sd-ch-row"));
    if (!rows.length) return (_state && _state.channels) || [];
    return rows.map((tr, idx) => ({
      target_id: tr.dataset.tid || "",
      name: (tr.querySelector(".sd-ch-name")?.value || `Kênh ${idx + 1}`).trim(),
      output_dir: (tr.querySelector(".sd-ch-dir")?.value || "").trim(),
      active: !!tr.querySelector(".sd-ch-active")?.checked,
      order: idx + 1,
    }));
  }

  function _getDistParamsFromDom(overrideSourceMode = null) {
    const modeEl = _hostDistEl?.querySelector("#sd-source-mode");
    const stratEl = _hostDistEl?.querySelector("#sd-pick-strategy");
    const onlyUnEl = _hostDistEl?.querySelector("#sd-only-unassigned");
    const copyEl = _hostDistEl?.querySelector("#sd-copy-folders");
    const limitEl = _hostDistEl?.querySelector("#sd-limit-per-ch");
    const sourceMode = overrideSourceMode || (modeEl ? modeEl.value : "all_classified");
    const targetIds = Array.from(_hostDistEl?.querySelectorAll(".sd-ch-row") || [])
      .filter((tr) => tr.querySelector(".sd-ch-active")?.checked)
      .map((tr) => tr.dataset.tid)
      .filter(Boolean);
    return {
      target_ids: targetIds,
      source_mode: sourceMode,
      group_ids: sourceMode === "specific_groups" ? Array.from(_selectedGroupIds) : [],
      ma_ids: sourceMode === "selected_ids" ? _getSelectedTab1Ids() : [],
      only_unassigned: onlyUnEl ? !!onlyUnEl.checked : true,
      pick_strategy: stratEl ? stratEl.value : "split_all",
      limit_per_channel: Number(limitEl ? limitEl.value : 0) || 0,
      copy_to_folders: copyEl ? !!copyEl.checked : true,
    };
  }

  async function _saveChannelConfigOnly(silent = false, skipRender = false) {
    const channels = _collectChannelsFromDom();
    const res = await reqJson("/api/distribution/config", "POST", { channels });
    _state = res.overview;
    if (!skipRender) renderDistPanel();
    if (!silent) alert("Đã lưu cấu hình danh sách Kênh YouTube phân bổ!");
  }

  async function _previewCurrentDist(overrideSourceMode = null) {
    try {
      const body = _getDistParamsFromDom(overrideSourceMode);
      await _saveChannelConfigOnly(true, true);
      body.target_ids = ((_state && _state.channels) || []).filter((c) => c.active !== false).map((c) => c.target_id);
      const prev = await reqJson("/api/distribution/preview", "POST", body);
      _lastPreview = prev;
      _renderPreviewBox();
    } catch (e) {
      alert(e.message);
    }
  }

  function _renderPreviewBox() {
    const box = _hostDistEl?.querySelector("#sd-preview-box");
    if (!box) return;
    if (!_lastPreview) {
      box.style.display = "none";
      box.innerHTML = "";
      return;
    }
    box.style.display = "block";
    const skipNotes = [];
    if (_lastPreview.skipped_assigned_count) skipNotes.push(`đã chia: ${_lastPreview.skipped_assigned_count}`);
    if (_lastPreview.skipped_cluster_cap_count) skipNotes.push(`giữ cùng Cụm chờ thêm Kênh: ${_lastPreview.skipped_cluster_cap_count}`);
    if (_lastPreview.skipped_under_30_count) skipNotes.push(`tạm giữ <=30% chờ nhóm: ${_lastPreview.skipped_under_30_count}`);
    const noteLine = skipNotes.length ? ` · ${skipNotes.join(" · ")}` : "";
    if (!_lastPreview.planned_count) {
      box.innerHTML = `<div style="color:#fbbf24;">⚠️ ${esc(_lastPreview.message || "Không có kịch bản mới nào phù hợp để phân bổ.")}${noteLine ? ` (${esc(noteLine.slice(3))})` : ""}</div>`;
      return;
    }
    const chLines = (_lastPreview.by_channel || [])
      .map((c) => {
        const bd = Object.entries(c.group_breakdown || {})
          .map(([g, n]) => `<span class="sd-pill sd-pill-blue">${esc(g)}: +${n}</span>`)
          .join("");
        return `<div style="margin:4px 0;"><strong>${esc(c.name)}</strong> (+<strong>${c.planned_count}</strong> bài → tổng ${c.total_after}): ${bd} <span style="color:#94a3b8; font-size:11px;">(${esc((c.sample_ids || []).join(", "))})</span></div>`;
      })
      .join("");
    box.innerHTML = `
      <div style="font-weight:700; color:#6ee7b7; margin-bottom:6px;">👁️ Xem Trước Kế Hoạch Chia (${_lastPreview.planned_count} KB · Khóa cứng tối đa 1 KB/Cụm/Kênh${esc(noteLine)}):</div>
      ${chLines}
    `;
  }

  function renderDistPanel(forceMode = null) {
    if (!_hostDistEl) return;
    const ov = _state || { channels: [] };
    const channels = ov.channels || [];
    const tab1Ids = _getSelectedTab1Ids();
    const curMode = forceMode || (_hostDistEl.querySelector("#sd-source-mode")?.value || (tab1Ids.length ? "selected_ids" : _selectedGroupIds.size ? "specific_groups" : "all_classified"));
    const curStrategy = _hostDistEl.querySelector("#sd-pick-strategy")?.value || "split_all";
    const curOnlyUn = _hostDistEl.querySelector("#sd-only-unassigned") ? !!_hostDistEl.querySelector("#sd-only-unassigned").checked : true;
    const curCopyFolders = _hostDistEl.querySelector("#sd-copy-folders") ? !!_hostDistEl.querySelector("#sd-copy-folders").checked : true;
    const curLimit = _hostDistEl.querySelector("#sd-limit-per-ch")?.value || "0";

    const cfgRowsHtml = channels
      .map(
        (c, idx) => `
        <tr class="sd-ch-row" data-tid="${esc(c.target_id)}">
          <td style="text-align:center;"><input type="checkbox" class="sd-ch-active" ${c.active !== false ? "checked" : ""} /></td>
          <td><input type="text" class="sd-in sd-ch-name" value="${esc(c.name)}" style="width:150px;" /></td>
          <td>
            <div style="display:flex; gap:4px; align-items:center;">
              <input type="text" class="sd-in sd-ch-dir" value="${esc(c.output_dir || "")}" placeholder="${esc(c.resolved_output_dir || "Tự tạo theo tên kênh")}" style="flex:1; min-width:210px;" />
              <button type="button" class="sd-btn" data-sd-browse-ch="${esc(c.target_id)}" title="Chọn thư mục xuất (trỏ thẳng vào thư mục Render của kênh)">📁</button>
              <button type="button" class="sd-btn" data-sd-open-ch="${esc(c.target_id)}" title="Mở thư mục Kênh">📂</button>
            </div>
          </td>
          <td><strong>${c.assigned_count ?? 0}</strong> bài</td>
          <td>${channels.length > 1 ? `<button type="button" class="sd-btn sd-btn-red" data-sd-del-ch="${esc(c.target_id)}">Xóa</button>` : `<span style="color:#64748b;">Kênh ${idx + 1}</span>`}</td>
        </tr>`
      )
      .join("");

    const cardsHtml = channels
      .map((c) => {
        const gBadges = Object.entries(c.group_breakdown || {})
          .map(([g, n]) => `<span class="sd-pill sd-pill-blue">${esc(g)}: ${n}</span>`)
          .join("") || '<span style="color:#64748b; font-size:11.5px;">Chưa có bài nào được phân bổ vào kênh này.</span>';
        const sample = (c.assigned_ids || []).slice(0, 12).join(", ") + ((c.assigned_ids || []).length > 12 ? ` (+${c.assigned_ids.length - 12})` : "");
        return `
          <div class="sd-ch-card">
            <div style="display:flex; justify-content:space-between; align-items:center;">
              <strong style="color:#f8fafc; font-size:13.5px;">📺 ${esc(c.name)}</strong>
              <span class="sd-pill sd-pill-ok">${c.assigned_count ?? 0} kịch bản</span>
            </div>
            <div style="font-size:11px; color:#94a3b8; word-break:break-all;">📁 ${esc(c.resolved_output_dir || "")}</div>
            <div>${gBadges}</div>
            ${sample ? `<div style="font-size:11px; color:#cbd5e1;">Mã: ${esc(sample)}</div>` : ""}
            <div style="display:flex; gap:6px; margin-top:4px; flex-wrap:wrap;">
              <button type="button" class="sd-btn sd-btn-blue" data-sd-open-ch="${esc(c.target_id)}">📂 Mở Folder Kênh</button>
              ${c.assigned_count > 0 ? `<button type="button" class="sd-btn sd-btn-red" data-sd-unassign-ch="${esc(c.target_id)}" data-sd-chname="${esc(c.name)}">↩️ Gỡ Toàn Bộ Kênh</button>` : ""}
            </div>
          </div>
        `;
      })
      .join("");

    _hostDistEl.innerHTML = `
      <div class="sd-box" id="sd-distribution-panel">
        <div class="sd-head">
          <div class="sd-title">📺 Phân Bổ Video / Kịch Bản Sang Nhiều Kênh (Khóa Cứng 1 Cụm &gt; 30% = Tối Đa 1 KB / Kênh)</div>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <button type="button" class="sd-btn" id="sd-btn-add-channel">➕ Thêm Kênh Mới</button>
            <button type="button" class="sd-btn sd-btn-blue" id="sd-btn-save-channels">💾 Lưu Cấu Hình Kênh</button>
          </div>
        </div>
        <div style="font-size:11.5px; color:#cbd5e1; background:rgba(59,130,246,0.10); border:1px solid rgba(59,130,246,0.3); border-radius:6px; padding:7px 10px; margin-bottom:10px;">
          ⚖️ <strong>Nguyên tắc:</strong> Mỗi <strong>Cụm trùng &gt; 30%</strong> chỉ phát tối đa <strong>1 kịch bản / 1 Kênh</strong> (tuyệt đối không đưa 2 KB cùng Cụm vào 1 Kênh). Các KB <strong>&le; 30%</strong> giữ nguyên ở <strong>Kho Chờ Nhóm</strong> chưa chia đến khi có nhóm &gt; 30%.
        </div>

        <div class="sd-tbl-wrap" style="max-height:210px; margin-bottom:10px;">
          <table class="sd-tbl">
            <thead>
              <tr>
                <th style="width:45px; text-align:center;">Bật</th>
                <th style="width:165px;">Tên Kênh YouTube</th>
                <th>Folder Xuất Sạch Cho Kênh (để trống = PHAN_BO_KENH/&lt;Tên Kênh&gt;)</th>
                <th style="width:85px;">Đã Nhận</th>
                <th style="width:65px;">Xóa</th>
              </tr>
            </thead>
            <tbody>${cfgRowsHtml}</tbody>
          </table>
        </div>

        <div style="display:flex; flex-wrap:wrap; gap:8px; align-items:center; background:#0b1220; border:1px solid #28354d; border-radius:8px; padding:9px 11px;">
          <label style="font-size:12px;">Nguồn KB:</label>
          <select id="sd-source-mode" class="sd-in" style="width:295px;">
            <option value="all_classified" ${curMode === "all_classified" ? "selected" : ""}>Tất cả Cụm &gt; 30% đã xong KB (1 KB/Cụm/Kênh)</option>
            <option value="specific_groups" ${curMode === "specific_groups" ? "selected" : ""}>Chỉ chia các Cụm đang tích (${_selectedGroupIds.size} nhóm)</option>
            <option value="selected_ids" ${curMode === "selected_ids" ? "selected" : ""}>Chỉ chia các mã đang tích ở Tab 1 (${tab1Ids.length} mã)</option>
          </select>
          <label style="font-size:12px;">Chiến lược:</label>
          <select id="sd-pick-strategy" class="sd-in" style="width:265px;">
            <option value="split_all" ${curStrategy === "split_all" ? "selected" : ""}>Chia đều toàn bộ bài từng Cụm sang Kênh (Khuyên dùng)</option>
            <option value="best_pick_only" ${curStrategy === "best_pick_only" ? "selected" : ""}>Chỉ lấy 1 bài tốt nhất mỗi Cụm + Hạt giống</option>
          </select>
          <label style="font-size:12px; display:inline-flex; gap:4px; align-items:center; cursor:pointer;"><input type="checkbox" id="sd-only-unassigned" ${curOnlyUn ? "checked" : ""} /> Chỉ chia bài chưa phân bổ</label>
          <label style="font-size:12px; display:inline-flex; gap:4px; align-items:center; cursor:pointer;"><input type="checkbox" id="sd-copy-folders" ${curCopyFolders ? "checked" : ""} /> Xuất bộ file sạch sang Folder Kênh</label>
          <label style="font-size:12px;">Giới hạn/Kênh:</label>
          <input type="number" id="sd-limit-per-ch" class="sd-in" value="${esc(curLimit)}" min="0" style="width:64px;" title="0 = chia hết không giới hạn" />
          <div style="margin-left:auto; display:flex; gap:6px; flex-wrap:wrap;">
            <button type="button" class="sd-btn sd-btn-amber" id="sd-btn-preview">👁️ Xem Trước Kế Hoạch Chia</button>
            <button type="button" class="sd-btn sd-btn-green" id="sd-btn-execute">🚀 Thực Hiện Phân Bổ &amp; Xuất Folder</button>
          </div>
        </div>

        <div id="sd-preview-box" style="display:none; margin-top:10px; background:#09101d; border:1px solid #10b981; border-radius:8px; padding:10px;"></div>

        <div class="sd-grid-ch">${cardsHtml}</div>
      </div>
    `;

    _renderPreviewBox();

    _hostDistEl.querySelector("#sd-btn-add-channel")?.addEventListener("click", async () => {
      const current = _collectChannelsFromDom();
      const nextIdx = current.length + 1;
      current.push({ target_id: "", name: `Kênh ${nextIdx}`, output_dir: "", active: true, order: nextIdx });
      try {
        const res = await reqJson("/api/distribution/config", "POST", { channels: current });
        _state = res.overview;
        renderDistPanel();
      } catch (e) { alert(e.message); }
    });

    _hostDistEl.querySelector("#sd-btn-save-channels")?.addEventListener("click", () => _saveChannelConfigOnly(false).catch((e) => alert(e.message)));

    _hostDistEl.querySelectorAll("[data-sd-del-ch]").forEach((b) => {
      b.addEventListener("click", async () => {
        const tid = b.dataset.sdDelCh;
        const current = _collectChannelsFromDom().filter((c) => c.target_id !== tid);
        try {
          const res = await reqJson("/api/distribution/config", "POST", { channels: current });
          _state = res.overview;
          renderDistPanel();
        } catch (e) { alert(e.message); }
      });
    });

    _hostDistEl.querySelectorAll("[data-sd-browse-ch]").forEach((b) => {
      b.addEventListener("click", async () => {
        const tr = b.closest(".sd-ch-row");
        const inp = tr?.querySelector(".sd-ch-dir");
        try {
          const res = await reqJson("/api/distribution/browse-dir", "POST", { initial_dir: inp?.value || "" });
          if (!res.cancelled && res.path && inp) {
            inp.value = res.path;
            await _saveChannelConfigOnly(true);
          }
        } catch (e) { alert(e.message); }
      });
    });

    _hostDistEl.querySelectorAll("[data-sd-open-ch]").forEach((b) => {
      b.addEventListener("click", async () => {
        try {
          await reqJson("/api/distribution/open-dir", "POST", { target_id: b.dataset.sdOpenCh || "" });
        } catch (e) { alert(e.message); }
      });
    });

    _hostDistEl.querySelectorAll("[data-sd-unassign-ch]").forEach((b) => {
      b.addEventListener("click", async () => {
        const tid = b.dataset.sdUnassignCh || "";
        const cname = b.dataset.sdChname || tid;
        if (!confirm(`Gỡ toàn bộ kịch bản đã phân bổ khỏi "${cname}" (và dọn folder xuất sạch của kênh này; kho gốc vẫn giữ nguyên)?`)) return;
        try {
          const res = await reqJson("/api/distribution/unassign", "POST", { target_id: tid, delete_copied_files: true });
          _state = res.overview;
          _lastPreview = null;
          renderGroupStats();
          renderDistPanel();
          if (typeof _hooks.onAfterDistributionChange === "function") _hooks.onAfterDistributionChange();
        } catch (e) { alert(e.message); }
      });
    });

    _hostDistEl.querySelector("#sd-btn-preview")?.addEventListener("click", () => _previewCurrentDist(null));
    _hostDistEl.querySelector("#sd-btn-execute")?.addEventListener("click", async () => {
      try {
        const body = _getDistParamsFromDom(null);
        await _saveChannelConfigOnly(true, true);
        body.target_ids = ((_state && _state.channels) || []).filter((c) => c.active !== false).map((c) => c.target_id);
        const res = await reqJson("/api/distribution/execute", "POST", body);
        _state = res.overview || _state;
        _lastPreview = null;
        _selectedTab1OverrideIds = [];
        renderGroupStats();
        renderDistPanel();
        if (typeof _hooks.onAfterDistributionChange === "function") _hooks.onAfterDistributionChange();
        alert(res.message || `Đã phân bổ ${res.executed_count || 0} kịch bản thành công!`);
      } catch (e) {
        alert(e.message);
      }
    });
  }

  function _openFolder(rawPath = "", kind = "") {
    reqJson("/api/cluster/open-dir", "POST", { path: rawPath, kind: kind || null }).catch((e) => alert(e.message));
  }

  window.StudioDistUI = {
    init(opts = {}) {
      _injectStylesOnce();
      _hostGroupEl = document.getElementById(opts.groupHostId || "dist-group-stats-host");
      _hostDistEl = document.getElementById(opts.distHostId || "dist-panel-host");
      _hooks = opts || {};
      this.refresh();
    },
    updateFromSummary(sum) {
      if (!sum) return;
      if (sum.distribution) {
        _state = sum.distribution;
      } else if (sum.group_stats) {
        _state = { ...(_state || {}), group_stats: sum.group_stats };
      }
      renderGroupStats();
      renderDistPanel();
    },
    async refresh() {
      try {
        _state = await reqJson("/api/distribution/state");
        renderGroupStats();
        renderDistPanel();
      } catch (_) {}
    },
    setStatsTab(tabName) {
      _statsTab = tabName === "outline" ? "outline" : "script";
      renderGroupStats();
    },
    preselectIdsFromTab1(maIds) {
      _selectedTab1OverrideIds = Array.from(new Set((maIds || []).map((x) => String(x || "").trim()).filter(Boolean)));
      renderDistPanel("selected_ids");
      setTimeout(() => {
        const panel = document.getElementById("sd-distribution-panel");
        if (panel) panel.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 120);
    },
  };

  // -------------------- Shared ChatGPT Project Health UI (2 kênh) --------------------
  let _phHostEl = null;
  let _phOpts = {};
  let _phData = null;
  let _phLastMsg = "";

  function _renderProjectHealthWidget() {
    if (!_phHostEl) return;
    const d = _phData || {};
    const projs = Array.isArray(d.projects) ? d.projects : (Array.isArray(d.slots) ? d.slots : []);
    const deadProjs = projs.filter((p) => p && p.project_usable === false);
    const aliveProjs = projs.filter((p) => p && p.project_usable !== false);
    const deadIdeas = Array.isArray(d.dead_bound_ideas) ? d.dead_bound_ideas : [];
    const aliveIdeasCnt = Number(d.alive_bound_ideas ?? 0);
    const deadIdeasCnt = Number(d.dead_bound_count ?? deadIdeas.length);

    let listHtml = "";
    if (_phOpts.showProjectList) {
      if (!projs.length) {
        listHtml = '<div style="font-size:11.5px; color:#94a3b8; margin-top:6px;">Chưa có ChatGPT Project nào được tạo. Khi chạy Dàn ý hệ thống sẽ tự tạo tối đa 3 Project-only / nick.</div>';
      } else {
        listHtml = `
          <div style="max-height:150px; overflow-y:auto; margin-top:6px; border-top:1px solid #28354d; padding-top:4px;">
            ${projs
              .map((p) => {
                const isAlive = p.project_usable !== false;
                const hPillCls = isAlive ? "sd-pill-ok" : "sd-pill-bad";
                const hLbl = p.project_health_label || (isAlive ? `🟢 ${p.acc_id} còn sống` : `🔴 ${p.acc_id} đã Out`);
                const tabNum = p.tab_slot !== null && p.tab_slot !== undefined ? Number(p.tab_slot) + 1 : (p.tab_index !== undefined ? Number(p.tab_index) + 1 : 1);
                const cnt = p.active_count ?? p.active_items_count ?? 0;
                const mx = p.max_items || 10;
                const pUrl = p.project_url || p.cg_project_url || "#";
                const emTag = p.owner_email ? ` (${p.owner_email})` : "";
                return `
                  <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; padding:4px 0; border-bottom:1px solid #1e293b; font-size:12px;">
                    <div style="min-width:0;">
                      <span class="sd-pill sd-pill-blue">${esc((p.acc_id || "") + emTag)} · Tab ${tabNum}</span>
                      <strong style="color:#f1f5f9;">${esc(p.name || p.cg_project_id || "")}</strong>
                      <span class="sd-pill">${cnt}/${mx} bài</span>
                      <span class="sd-pill ${hPillCls}" title="${esc(p.project_health_reason || "")}">${esc(hLbl)}</span>
                    </div>
                    <div style="flex-shrink:0;">
                      <a class="sd-btn" href="${esc(pUrl)}" target="_blank" style="text-decoration:none;">Mở</a>
                    </div>
                  </div>
                `;
              })
              .join("")}
          </div>
        `;
      }
    }

    const deadIdeaBanner = deadIdeasCnt > 0
      ? `<div style="margin-top:6px; padding:6px 9px; border-radius:6px; background:rgba(239,68,68,0.12); border:1px solid rgba(239,68,68,0.35); color:#fecaca; font-size:11.5px;">
           ⚠️ Phát hiện <strong>${deadIdeasCnt} Dàn Ý</strong> đang gắn với Nick/Project đã Out (${esc(deadIdeas.slice(0, 6).map((x) => `${x.ma_id}:${x.bound_acc_id}`).join(", "))}${deadIdeas.length > 6 ? "..." : ""}). Hãy bấm <strong>🧹 Gỡ Link Project Đã Out</strong> (hoặc bấm Viết KB để tự tạo Project mới trên Nick đang sống).
         </div>`
      : "";

    _phHostEl.innerHTML = `
      <div style="display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:6px;">
        <div style="display:flex; flex-wrap:wrap; align-items:center; gap:5px;">
          <strong style="font-size:12.5px; color:#f8fafc;">🩺 Sức Khỏe Project &amp; Dàn Ý:</strong>
          <span class="sd-pill sd-pill-ok" title="Project thuộc Nick còn đăng nhập dùng tiếp được">🟢 ${aliveProjs.length} Project sống</span>
          <span class="sd-pill ${deadProjs.length ? "sd-pill-bad" : ""}" title="Project thuộc Nick đã Out hoặc lỗi 404">🔴 ${deadProjs.length} Project chết/Out</span>
          <span class="sd-pill sd-pill-blue" title="Dàn ý đang gắn Project dùng tiếp được">🧩 ${aliveIdeasCnt} DY còn link</span>
          ${deadIdeasCnt ? `<span class="sd-pill sd-pill-bad">⚠️ ${deadIdeasCnt} DY dính Nick Out</span>` : `<span class="sd-pill sd-pill-ok">✅ 0 DY lỗi link</span>`}
        </div>
        <div style="display:flex; flex-wrap:wrap; align-items:center; gap:6px;">
          <label style="font-size:11.5px; display:inline-flex; align-items:center; gap:4px; cursor:pointer; color:#cbd5e1;" title="Mở kiểm tra trực tiếp từng link Project trên Chrome đang đăng nhập để phát hiện link 404/đã xóa">
            <input type="checkbox" id="ph-chk-deep-urls" /> Check sâu link 404
          </label>
          <button type="button" class="sd-btn sd-btn-blue" id="ph-btn-check-health">🩺 Check Sống/Chết</button>
          <button type="button" class="sd-btn ${deadIdeasCnt ? "sd-btn-red" : ""}" id="ph-btn-cleanup-dead">🧹 Gỡ Link Nick Out (${deadIdeasCnt})</button>
        </div>
      </div>
      ${_phLastMsg ? `<div style="margin-top:5px; font-size:11.5px; color:#93c5fd;">${esc(_phLastMsg)}</div>` : ""}
      ${deadIdeaBanner}
      ${listHtml}
    `;

    _phHostEl.querySelector("#ph-btn-check-health")?.addEventListener("click", async () => {
      const btn = _phHostEl.querySelector("#ph-btn-check-health");
      const verifyUrls = !!_phHostEl.querySelector("#ph-chk-deep-urls")?.checked;
      if (btn) {
        btn.disabled = true;
        btn.textContent = verifyUrls ? "⏳ Đang check sâu Chrome..." : "⏳ Đang kiểm tra...";
      }
      try {
        const res = await reqJson("/api/projects/check-health", "POST", { verify_urls: verifyUrls, auto_clean: false });
        _phData = res.summary || _phData;
        _phLastMsg = res.message || "";
        _renderProjectHealthWidget();
        if (typeof _phOpts.onChanged === "function") _phOpts.onChanged(_phData);
      } catch (e) {
        alert(e.message);
        _renderProjectHealthWidget();
      }
    });

    _phHostEl.querySelector("#ph-btn-cleanup-dead")?.addEventListener("click", async () => {
      try {
        const res = await reqJson("/api/projects/cleanup-dead", "POST", {});
        _phData = res.summary || _phData;
        _phLastMsg = res.message || "";
        _renderProjectHealthWidget();
        if (typeof _phOpts.onChanged === "function") _phOpts.onChanged(_phData);
        if (res.message) alert(res.message);
      } catch (e) {
        alert(e.message);
      }
    });
  }

  window.StudioProjectHealthUI = {
    init(opts = {}) {
      _injectStylesOnce();
      _phHostEl = document.getElementById(opts.hostId || "cg-health-panel-host");
      _phOpts = opts || {};
      this.refresh();
    },
    updateFromListRes(res) {
      if (!res) return;
      _phData = res;
      _renderProjectHealthWidget();
    },
    async refresh() {
      try {
        _phData = await reqJson("/api/projects/list");
        _renderProjectHealthWidget();
      } catch (_) {}
    },
    async cleanupSingle(maId) {
      const mid = String(maId || "").trim();
      if (!mid) return;
      if (!confirm(`Gỡ link ChatGPT Project cũ khỏi mã ${mid} (giữ nguyên file Dàn Ý để lần chạy sau tự tạo Project mới trên Nick đang sống)?`)) return;
      try {
        const res = await reqJson("/api/projects/cleanup-dead", "POST", { ma_ids: [mid] });
        _phData = res.summary || _phData;
        _phLastMsg = res.message || "";
        _renderProjectHealthWidget();
        if (typeof _phOpts.onChanged === "function") _phOpts.onChanged(_phData);
      } catch (e) {
        alert(e.message);
      }
    },
  };
})();
