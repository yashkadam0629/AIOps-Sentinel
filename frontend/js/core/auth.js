// Session handling. The JWT is kept in sessionStorage (cleared when the tab closes);
// no API keys or secrets ever reach the browser.

const KEY = "aiops.session";

export function session() {
  try {
    return JSON.parse(sessionStorage.getItem(KEY) || "null");
  } catch {
    return null;
  }
}

export function saveSession(data) {
  sessionStorage.setItem(KEY, JSON.stringify(data));
}

export function token() {
  return session()?.access_token || null;
}

export function logout() {
  sessionStorage.removeItem(KEY);
  window.location.href = "/login.html";
}

export function requireLogin() {
  if (!token()) {
    const next = encodeURIComponent(window.location.pathname + window.location.search);
    window.location.href = `/login.html?next=${next}`;
    return false;
  }
  return true;
}

const RANK = { viewer: 0, operator: 1, approver: 2, admin: 3 };
export function hasRole(min) {
  const role = session()?.role || "viewer";
  return RANK[role] >= RANK[min];
}
