import { saveSession } from "../core/auth.js";
import { $ } from "../core/dom.js";

const form = $("#login-form");
const error = $("#login-error");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  error.classList.add("hidden");
  const button = $("#login-btn");
  button.disabled = true;
  button.textContent = "Signing in...";
  try {
    const body = new URLSearchParams({ username: $("#email").value.trim(), password: $("#password").value });
    const response = await fetch("/api/auth/login", { method: "POST", body });
    const data = await response.json();
    if (!response.ok) throw new Error(data?.error?.message || "Sign-in failed");
    saveSession(data);
    const next = new URLSearchParams(window.location.search).get("next");
    window.location.href = next && next.startsWith("/") && !next.startsWith("//") ? next : "/";
  } catch (err) {
    error.textContent = err.message;
    error.classList.remove("hidden");
  } finally {
    button.disabled = false;
    button.textContent = "Sign in";
  }
});
