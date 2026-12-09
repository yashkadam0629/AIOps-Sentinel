// Fetch wrapper: adds the bearer token, parses the shared error shape and
// sends the user to the login page when the session has expired.

import { logout, token } from "./auth.js";

export class ApiError extends Error {
  constructor(status, code, message, details) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

async function request(method, path, { body, query, form, raw } = {}) {
  const url = new URL(path, window.location.origin);
  for (const [k, v] of Object.entries(query || {})) {
    if (v === undefined || v === null || v === "") continue;
    if (Array.isArray(v)) v.forEach((item) => url.searchParams.append(k, item));
    else url.searchParams.set(k, v);
  }
  const headers = {};
  const t = token();
  if (t) headers.Authorization = `Bearer ${t}`;
  let payload;
  if (form) payload = form;
  else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  const response = await fetch(url, { method, headers, body: payload });
  if (response.status === 401 && !path.startsWith("/api/auth/login")) {
    logout();
    throw new ApiError(401, "unauthenticated", "Session expired");
  }
  if (raw) return response;
  const text = await response.text();
  const data = text ? JSON.parse(text) : null;
  if (!response.ok) {
    const err = data?.error || {};
    throw new ApiError(response.status, err.code || `http_${response.status}`, err.message || response.statusText,
      err.details);
  }
  return data;
}

export const api = {
  get: (path, query) => request("GET", path, { query }),
  post: (path, body) => request("POST", path, { body }),
  patch: (path, body) => request("PATCH", path, { body }),
  del: (path) => request("DELETE", path),
  upload: (path, form) => request("POST", path, { form }),
  raw: (path) => request("GET", path, { raw: true }),
};

// Download a protected file (PDF/JSON) with the auth header, then save it.
export async function download(path, filename) {
  const response = await api.raw(path);
  if (!response.ok) throw new ApiError(response.status, "download_failed", "Download failed");
  const blob = await response.blob();
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 2000);
}

// Open a protected HTML report in a new tab.
export async function openHtml(path) {
  const response = await api.raw(path);
  const blob = new Blob([await response.text()], { type: "text/html" });
  window.open(URL.createObjectURL(blob), "_blank", "noopener");
}
