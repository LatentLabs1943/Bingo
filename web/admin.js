"use strict";

(() => {
  const form = document.getElementById("room-settings-form");
  const status = document.getElementById("admin-status");
  const save = document.getElementById("save-room-settings");
  let version = null;
  let stakeVersion = null;
  const stakeForm = document.getElementById("stake-settings-form");
  const stakeRows = document.getElementById("stake-setting-rows");
  const stakeStatus = document.getElementById("stake-settings-status");
  function priceAccess(allowed) {
    stakeForm.hidden = !allowed;
    if (!allowed) { stakeRows.replaceChildren(); stakeVersion = null; stakeStatus.textContent = ""; }
  }
  function stakeButtons() {
    const rows = stakeRows.querySelectorAll(".stake-setting-row");
    for (const row of rows) row.querySelector("button").disabled = rows.length === 1;
    document.getElementById("add-stake").disabled = rows.length >= 12;
  }
  function addStakeRow(choice = {id:null,amount:""}) {
    const row = document.createElement("div"); row.className = "stake-setting-row"; row.dataset.optionId = choice.id || "";
    const label = document.createElement("label"), title = document.createElement("span"); title.textContent = t("stakeAmount");
    const input = document.createElement("input"); input.type = "number"; input.min = "1"; input.max = "100000"; input.step = "1"; input.required = true; input.value = choice.amount;
    label.append(title,input);
    const remove = document.createElement("button"); remove.type = "button"; remove.className = "text-button"; remove.textContent = t("removeStake");
    remove.addEventListener("click", () => { row.remove(); stakeButtons(); }); row.append(label,remove); stakeRows.append(row); stakeButtons();
  }
  document.getElementById("add-stake").addEventListener("click", () => { if (stakeRows.children.length < 12) { addStakeRow(); stakeRows.lastElementChild.querySelector("input").focus(); } });
  window.addEventListener("bingo:state", event => {
    document.getElementById("admin-button").hidden = !event.detail.user.is_admin;
    priceAccess(!!event.detail.user.is_owner);
    if (!event.detail.user.is_admin) {
      if (document.getElementById("admin-dialog").open) document.getElementById("admin-dialog").close();
      form.reset(); priceAccess(false); version = null; save.disabled = true; status.textContent = "";
    }
  });
  document.getElementById("admin-button").addEventListener("click", async () => {
    if (!snapshot?.user.is_admin) return;
    document.getElementById("admin-dialog").showModal();
    status.textContent = t("loading"); save.disabled = true; version = null;
    try {
      const data = await api("/api/admin/settings");
      if (!snapshot?.user.is_admin) return;
      version = data.version;
      for (const [key, value] of Object.entries(data.settings)) if (form.elements.namedItem(key)) form.elements.namedItem(key).value = value;
      priceAccess(data.can_edit_price === true);
      if (data.can_edit_price) {
        const stakes = await api("/api/admin/stakes");
        if (!snapshot?.user.is_owner) return;
        stakeVersion = stakes.version; stakeRows.replaceChildren();
        for (const choice of stakes.choices) addStakeRow(choice);
      }
      status.textContent = ""; save.disabled = false;
    } catch (error) { status.textContent = error.message; }
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (version === null || !snapshot?.user.is_admin) return;
    const values = Object.fromEntries(new FormData(form));
    for (const key of Object.keys(values)) if (key !== "draw_mode") values[key] = Number(values[key]);
    if (values.min_players > values.seat_limit) { status.textContent = t("invalidSettings"); return; }
    save.disabled = true;
    try {
      const data = await api("/api/admin/settings", {version, ...values}, "PUT");
      version = data.version;
      status.textContent = t(data.applies === "current_round" ? "settingsCurrent" : "settingsNext");
      await enqueue(async () => acceptState(await api("/api/state")));
    } catch (error) { status.textContent = error.message; }
    finally { save.disabled = false; }
  });
  stakeForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (stakeVersion === null || !snapshot?.user.is_owner) return;
    const button = document.getElementById("save-stakes"); button.disabled = true; stakeStatus.textContent = t("loading");
    const choices = [...stakeRows.children].map(row => ({id:row.dataset.optionId || null,amount:Number(row.querySelector("input").value)}));
    try {
      const result = await api("/api/admin/stakes", {version:stakeVersion,choices}, "PUT");
      stakeVersion = result.version; stakeRows.replaceChildren(); for (const choice of result.choices) addStakeRow(choice);
      stakeStatus.textContent = t("stakeSaved");
      await enqueue(async () => { await refreshStakes(); acceptState(await api("/api/state")); });
    } catch (error) { stakeStatus.textContent = error.message; }
    finally { button.disabled = false; }
  });
})();
