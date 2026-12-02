export function createApi(tokenRef) {
  async function request(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (tokenRef.value) {
      headers.Authorization = "Bearer " + tokenRef.value;
    }
    if (options.body && !(options.body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(options.body);
    }
    const resp = await fetch(path, { ...options, headers });
    let data = null;
    const text = await resp.text();
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { raw: text };
      }
    }
  if (!resp.ok) {
      const msg = (data && (data.detail || data.message)) || resp.statusText;
      throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    }
    return data;
  }

  function withQuery(path, params) {
    if (!params) return path;
    const qs = new URLSearchParams(
      Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "")
    ).toString();
    return qs ? `${path}?${qs}` : path;
  }

  return {
    get: (p) => request(p),
    post: (p, body) => request(p, { method: "POST", body }),
    health: () => request("/api/health"),
    login: (username, password) =>
      request("/api/login", { method: "POST", body: { username, password } }),
    periods: () => request("/api/market/periods"),
    days: () => request("/api/market/days"),
    units: () => request("/api/market/units"),
    participants: () => request("/api/market/participants"),
    bids: (periodId) => request(`/api/market/bids/${periodId}`),
    dashboard: (periodId) => request(`/api/market/dashboard/${periodId}`),
    gates: () => request("/api/gates"),
    gateOverview: () => request("/api/gates/overview"),
    gateShadow: () => request("/api/gates/shadow"),
    certs: () => request("/api/certificates"),
    renewCert: (body) => request("/api/certificates/renew", { method: "POST", body }),
    certRelease: (body) => request("/api/gates/cert-release", { method: "POST", body }),
    certIntent: (body) => request("/api/gates/cert-intent", { method: "POST", body }),
    closeGate: (pid) => request(`/api/gates/${pid}/close`, { method: "POST" }),
    runClearing: (payload) => request("/api/clearings/run", { method: "POST", body: payload }),
    snapshots: () => request("/api/snapshots"),
    sealSnapshot: (id) => request(`/api/snapshots/${id}/seal`, { method: "POST" }),
    ledger: () => request("/api/settlements/ledger"),
    postFormal: (periodId) =>
      request("/api/settlements/post_formal", { method: "POST", body: { period_id: periodId } }),
    congestion: () => request("/api/congestion/status"),
    lockCongestion: (pid, remark) =>
      request(`/api/congestion/${pid}/lock`, { method: "POST", body: { remark } }),
    imbalance: () => request("/api/imbalance/list"),
    audits: (params) => request(withQuery("/api/audit/logs", params || {})),
    runs: () => request("/api/clearings/runs"),
  };
}
