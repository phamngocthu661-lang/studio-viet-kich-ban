(() => {
  const curScript = document.currentScript;
  const urlParams = new URLSearchParams(window.location.search);
  const CHANNEL_KEY =
    (curScript && curScript.getAttribute("data-channel")) ||
    urlParams.get("channel") ||
    "nhat_drama";
  window.__STUDIO_CHANNEL__ = CHANNEL_KEY;

  if (urlParams.get("embedded") === "1") {
    const st = document.createElement("style");
    st.textContent = `
      .topbar .brand { display: none !important; }
      .topbar { padding: 6px 14px !important; background: #0d1526 !important; border-bottom: 1px solid #1e293b !important; }
      body { padding-top: 0 !important; }
    `;
    document.head.appendChild(st);
  }

  const origFetch = window.fetch.bind(window);
  window.fetch = async (input, init = {}) => {
    const reqUrl = typeof input === "string" ? input : (input && input.url) || "";
    const opts = Object.assign({}, init || {});
    if (reqUrl.startsWith("/api/") || reqUrl.includes("/api/")) {
      const hdrs = new Headers(opts.headers || (input instanceof Request ? input.headers : undefined) || {});
      if (!hdrs.has("X-Studio-Channel")) {
        hdrs.set("X-Studio-Channel", CHANNEL_KEY);
      }
      opts.headers = hdrs;
    }
    const resp = await origFetch(input, opts);
    if (resp.status === 403 && window.parent && window.parent.StudioHost && typeof window.parent.StudioHost.onLicenseForbidden === "function") {
      try {
        const clone = resp.clone();
        const errData = await clone.json();
        window.parent.StudioHost.onLicenseForbidden(errData.detail || "Chưa kích hoạt Key bản quyền!", CHANNEL_KEY);
      } catch (_) {
        window.parent.StudioHost.onLicenseForbidden("Chưa kích hoạt Key bản quyền cho kênh này!", CHANNEL_KEY);
      }
    }
    return resp;
  };

  const OrigWS = window.WebSocket;
  window.WebSocket = function (url, protocols) {
    let fixedUrl = String(url || "");
    if (fixedUrl.includes("/ws") && !fixedUrl.includes("channel=")) {
      fixedUrl += (fixedUrl.includes("?") ? "&" : "?") + "channel=" + encodeURIComponent(CHANNEL_KEY);
    }
    return protocols !== undefined ? new OrigWS(fixedUrl, protocols) : new OrigWS(fixedUrl);
  };
  window.WebSocket.prototype = OrigWS.prototype;
})();
