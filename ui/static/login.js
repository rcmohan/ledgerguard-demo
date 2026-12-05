import { $, api, el, showError } from "/static/common.js";

const { accounts } = await api("/api/accounts");

function choose(account) {
  $("#username").value = account.username;
  $("#password").value = "";
  $("#hint").textContent = account.demo_password
    ? `Demo password for ${account.display_name}: ${account.demo_password}`
    : "";
  for (const button of $("#accounts").children) {
    button.classList.toggle("active", button.dataset.user === account.username);
  }
  $("#password").focus();
}

$("#accounts").append(...accounts.map((account) =>
  el("button", { type: "button", "data-user": account.username, onclick: () => choose(account) },
    el("strong", {}, `${account.display_name}'s login`),
    el("div", { class: "small muted" }, account.role))));

const wanted = new URLSearchParams(location.search).get("user");
choose(accounts.find((a) => a.username === wanted) || accounts[0]);

$("#form").addEventListener("submit", async (event) => {
  event.preventDefault();
  showError($("#error"), null);
  try {
    const result = await api("/api/login", {
      username: $("#username").value.trim().toLowerCase(),
      password: $("#password").value,
    });
    location.assign(result.redirect);
  } catch (error) {
    showError($("#error"), error);
  }
});
