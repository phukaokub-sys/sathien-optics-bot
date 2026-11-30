/* เสถียรการแว่น - หลังร้าน */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const TH_M = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."];
  const thDate = (s) => { if (!s) return ""; const [y, m, d] = s.slice(0, 10).split("-").map(Number); return d ? `${d} ${TH_M[m]}` : s; };
  const isoPlus = (days) => { const d = new Date(); d.setDate(d.getDate() + days); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 10); };
  const daysUntil = (iso) => { if (!iso) return null; const a = new Date(iso + "T00:00:00"), b = new Date(isoPlus(0) + "T00:00:00"); return Math.round((a - b) / 864e5); };
  const timeAgo = (ts) => {
    const t = new Date((ts || "").replace(" ", "T") + "Z"); const mins = Math.max(0, Math.round((Date.now() - t) / 6e4));
    if (mins < 1) return "เมื่อสักครู่"; if (mins < 60) return `${mins} นาทีที่แล้ว`;
    const h = Math.round(mins / 60); if (h < 24) return `${h} ชม.ที่แล้ว`; return `${Math.round(h / 24)} วันที่แล้ว`;
  };

  const state = { orders: [], inbox: [], promotions: [], schedules: [], filter: "1", tab: "orders" };

  async function api(url, opts = {}) {
    const headers = { "X-Requested-With": "fetch", ...(opts.headers || {}) };
    let body = opts.body;
    if (body && !(body instanceof FormData)) { headers["Content-Type"] = "application/json"; body = JSON.stringify(body); }
    const res = await fetch(url, { method: opts.method || (body ? "POST" : "GET"), headers, body, credentials: "same-origin" });
    if (res.status === 401 || res.redirected) { location.href = "/admin/login?next=/admin"; throw new Error("login"); }
    let data = {};
    try { data = await res.json(); } catch (e) { /* login page html */ location.href = "/admin/login?next=/admin"; throw e; }
    if (!res.ok || data.ok === false) throw new Error(data.error || "บันทึกไม่สำเร็จ ลองใหม่อีกครั้ง");
    return data;
  }

  /* ---------------- toast ---------------- */
  let toastTimer;
  function toast(text, action) {
    const el = $("#toast"), btn = $("#toastAction");
    $("#toastText").textContent = text;
    btn.hidden = !action;
    if (action) { btn.textContent = action.label; btn.onclick = () => { hideToast(); action.run(); }; }
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(hideToast, action ? 6000 : 3200);
  }
  function hideToast() { $("#toast").classList.remove("show"); }

  /* ---------------- sheets ---------------- */
  let openSheetEl = null, lastFocus = null;
  function openSheet(id) {
    lastFocus = document.activeElement;
    openSheetEl = $(id);
    $("#scrim").classList.add("open");
    openSheetEl.classList.add("open");
    setTimeout(() => { const f = openSheetEl.querySelector("input:not([type=hidden]):not([type=radio]):not([type=checkbox]),textarea"); f && f.focus({ preventScroll: true }); }, 320);
  }
  function closeSheet() {
    if (!openSheetEl) return;
    openSheetEl.classList.remove("open");
    $("#scrim").classList.remove("open");
    $$(".form-error", openSheetEl).forEach((e) => e.classList.remove("show"));
    openSheetEl = null;
    lastFocus && lastFocus.focus && lastFocus.focus({ preventScroll: true });
  }
  $("#scrim").addEventListener("click", closeSheet);
  $$("[data-close]").forEach((b) => b.addEventListener("click", closeSheet));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeSheet(); $("#lightbox").classList.remove("open"); } });
  function sheetError(id, msg) { const e = $(id); e.textContent = msg; e.classList.add("show"); }
  function busy(btn, on, label) {
    if (on) { btn.dataset.label = btn.textContent; btn.disabled = true; btn.innerHTML = `<span class="spin"></span>${esc(label || "กำลังบันทึก")}`; }
    else { btn.disabled = false; btn.textContent = btn.dataset.label || btn.textContent; }
  }

  /* ---------------- tabs ---------------- */
  const FAB = { orders: "ออเดอร์ใหม่", promos: "โปรใหม่", booth: "เพิ่มบูท" };
  function showTab(tab) {
    state.tab = tab;
    $$(".tab").forEach((t) => { const on = t.dataset.tab === tab; t.classList.toggle("active", on); on ? t.setAttribute("aria-current", "page") : t.removeAttribute("aria-current"); });
    $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${tab}`));
    $("#fab").hidden = !FAB[tab];
    $("#fabLabel").textContent = FAB[tab] || "";
    history.replaceState(null, "", `#${tab}`);
    window.scrollTo({ top: 0 });
  }
  $$(".tab").forEach((t) => t.addEventListener("click", () => showTab(t.dataset.tab)));
  $("#fab").addEventListener("click", () => {
    if (state.tab === "orders") openOrderSheet();
    else if (state.tab === "promos") openPromoSheet();
    else if (state.tab === "booth") openBoothSheet();
  });

  /* ================= ORDERS ================= */
  const STEP_NAMES = { ship: ["กำลังทำ", "เสร็จแล้ว", "ส่งแล้ว"], pickup: ["กำลังทำ", "พร้อมรับ", "รับแล้ว"] };

  function dueChip(o) {
    if (o.stage !== 1 || !o.due_date) return "";
    const d = daysUntil(o.due_date);
    if (d < 0) return `<span class="chip due-late">เลยกำหนด ${-d} วัน</span>`;
    if (d <= 1) return `<span class="chip due-soon">${d === 0 ? "ครบกำหนดวันนี้" : "ครบกำหนดพรุ่งนี้"}</span>`;
    return `<span class="chip">เสร็จ ${thDate(o.due_date)}</span>`;
  }

  function orderCard(o, justStage) {
    const steps = STEP_NAMES[o.delivery] || STEP_NAMES.ship;
    const track = steps.map((s, i) => `<div class="step ${i + 1 <= o.stage ? "is-done" : ""} ${i + 1 === o.stage ? "now" : ""} ${justStage === i + 1 ? "just" : ""}">${esc(s)}</div>`).join("");
    let primary = "";
    if (o.stage === 1) primary = `<button class="btn btn-coat" data-act="ready">แว่นเสร็จแล้ว</button>`;
    else if (o.stage === 2) primary = o.delivery === "pickup"
      ? `<button class="btn btn-coat" data-act="done">ลูกค้ารับแล้ว</button>`
      : `<button class="btn btn-coat" data-act="ship">ส่งแล้ว ใส่เลขพัสดุ</button>`;
    const meta = [o.phone && esc(o.phone), o.delivery === "pickup" ? "รับที่ร้าน/บูท" : "ส่ง Flash"].filter(Boolean).join(" · ");
    return `
      <article class="card" data-id="${o.id}">
        <div class="card-top">
          <div style="flex:1;min-width:0">
            <h3 class="card-title">${esc(o.customer_name)}</h3>
            <p class="card-meta">${meta}</p>
          </div>
          ${dueChip(o)}
          ${o.linked ? `<span class="chip ok" title="ผูกกับ LINE ลูกค้าแล้ว">LINE</span>` : ""}
        </div>
        ${o.details ? `<p class="card-note">${esc(o.details)}</p>` : ""}
        ${o.stage === 3 && o.tracking_no ? `<p class="card-note">เลขพัสดุ <b>${esc(o.tracking_no)}</b></p>` : ""}
        <div class="track">${track}</div>
        <div class="card-actions">
          ${primary}
          <button class="icon-btn" data-act="edit" aria-label="แก้ไขออเดอร์"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20h4L19 9l-4-4L4 16z"/></svg></button>
          <a class="icon-btn" href="/admin/order/${o.id}/card" target="_blank" rel="noopener" aria-label="พิมพ์การ์ด QR ให้ลูกค้า"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="4" y="4" width="6" height="6"/><rect x="14" y="4" width="6" height="6"/><rect x="4" y="14" width="6" height="6"/><path d="M14 14h2v2h-2zM18 18h2v2h-2zM14 18h2M18 14h2"/></svg></a>
        </div>
      </article>`;
  }

  function renderOrders(highlightId, justStage) {
    const counts = { 1: 0, 2: 0, 3: 0 };
    state.orders.forEach((o) => counts[o.stage]++);
    $("#n1").textContent = counts[1] || ""; $("#n2").textContent = counts[2] || ""; $("#n3").textContent = counts[3] || "";
    let list = state.orders.filter((o) => String(o.stage) === state.filter);
    if (state.filter === "1") list.sort((a, b) => (a.due_date || "9999").localeCompare(b.due_date || "9999"));
    if (state.filter === "3") list = list.slice(0, 40);
    const el = $("#orderList");
    if (!list.length) {
      const msg = { "1": ["ไม่มีแว่นที่กำลังทำ", "กดปุ่ม \"ออเดอร์ใหม่\" หรือสร้างจากหน้าข้อความลูกค้า"],
                    "2": ["ไม่มีแว่นที่รอส่ง", "แว่นที่กด \"แว่นเสร็จแล้ว\" จะมาอยู่ที่นี่"],
                    "3": ["ยังไม่มีแว่นที่ส่งแล้ว", ""] }[state.filter];
      el.innerHTML = `<div class="empty"><b>${msg[0]}</b>${msg[1]}</div>`;
      return;
    }
    el.innerHTML = list.map((o) => orderCard(o, o.id === highlightId ? justStage : null)).join("");
    if (highlightId) { const c = el.querySelector(`[data-id="${highlightId}"]`); c && c.classList.add("flash"); }
  }

  $("#orderFilter").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-f]"); if (!b) return;
    $$("#orderFilter button").forEach((x) => x.classList.toggle("on", x === b));
    state.filter = b.dataset.f; renderOrders();
  });

  function replaceOrder(o) { const i = state.orders.findIndex((x) => x.id === o.id); if (i >= 0) state.orders[i] = o; else state.orders.unshift(o); }

  async function setStage(order, stage, extra = {}) {
    const prev = order.stage;
    const res = await api(`/admin/api/orders/${order.id}`, { body: { stage, ...extra } });
    replaceOrder(res.order);
    renderOrders(res.order.id, stage);
    const card = $(`#orderList [data-id="${res.order.id}"]`);
    if (!card) { // moved to another filter: let the counter show it
      const label = res.order.stage_name;
      toast(res.notified ? `${label} · ส่ง LINE แจ้งลูกค้าแล้ว` : label,
        res.notified ? null : { label: "เลิกทำ", run: async () => { const r = await api(`/admin/api/orders/${order.id}`, { body: { stage: prev } }); replaceOrder(r.order); renderOrders(r.order.id); } });
    }
  }

  $("#orderList").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-act]"); if (!btn) return;
    const id = Number(btn.closest("[data-id]").dataset.id);
    const o = state.orders.find((x) => x.id === id); if (!o) return;
    const act = btn.dataset.act;
    try {
      if (act === "ready") { busy(btn, true, "กำลังบันทึก"); await setStage(o, 2); }
      else if (act === "done") { busy(btn, true, "กำลังบันทึก"); await setStage(o, 3); }
      else if (act === "ship") openShipSheet(o);
      else if (act === "edit") openOrderSheet(o);
    } catch (err) { if (err.message !== "login") { toast(err.message); busy(btn, false); } }
  });

  // ---- ship sheet
  let shipping = null;
  function openShipSheet(o) {
    shipping = o;
    $("#shipWho").textContent = `${o.customer_name}${o.address ? " · " + o.address : ""}`;
    $("#s_track").value = o.tracking_no || "";
    $("#shipHint").textContent = o.notify && o.linked ? "ระบบจะส่ง LINE แจ้งเลขพัสดุให้ลูกค้า 1 ข้อความ" : (o.linked ? "ออเดอร์นี้ปิดการแจ้ง LINE ไว้" : "ออเดอร์นี้ยังไม่ผูก LINE ลูกค้า ลูกค้าเช็กได้ด้วยการ์ด QR หรือพิมพ์ \"สถานะ เบอร์โทร\"");
    openSheet("#shipSheet");
  }
  $("#shipForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("#shipSave"); busy(btn, true);
    try { const o = shipping; await setStage(o, 3, { tracking_no: $("#s_track").value.trim().toUpperCase() }); closeSheet(); }
    catch (err) { toast(err.message); }
    busy(btn, false);
  });

  // ---- order create/edit sheet
  let editingOrder = null, fromThread = null;
  function setDelivery(v) {
    $$('input[name="o_delivery"]').forEach((r) => (r.checked = r.value === v));
    $("#o_addr_wrap").hidden = v === "pickup";
    $("#o_notify_text").textContent = v === "pickup" ? "ส่ง LINE แจ้งลูกค้า 1 ครั้งเมื่อแว่นพร้อมรับ" : "ส่ง LINE แจ้งลูกค้า 1 ครั้งเมื่อส่งของ";
  }
  $$('input[name="o_delivery"]').forEach((r) => r.addEventListener("change", () => setDelivery(r.value)));
  $("#dueQuick").addEventListener("click", (e) => { const b = e.target.closest("button[data-d]"); if (b) $("#o_due").value = isoPlus(Number(b.dataset.d)); });

  function openOrderSheet(o, thread) {
    editingOrder = o || null; fromThread = thread || null;
    const s = thread ? thread.suggestion : {};
    $("#orderSheetTitle").textContent = o ? "แก้ไขออเดอร์" : (thread ? `ออเดอร์จาก ${thread.display_name}` : "ออเดอร์ใหม่");
    $("#o_name").value = o ? o.customer_name : (s.name || "");
    $("#o_phone").value = o ? o.phone : (s.phone || "");
    $("#o_address").value = o ? o.address : (s.address || "");
    $("#o_details").value = o ? o.details : "";
    $("#o_due").value = o ? (o.due_date || "") : isoPlus(7);
    $("#o_notify").checked = o ? o.notify : true;
    setDelivery(o ? o.delivery : "ship");
    $("#o_notify_wrap").hidden = !(o ? o.linked : !!thread);
    $("#orderSave").textContent = o ? "บันทึกการแก้ไข" : "บันทึกออเดอร์";
    openSheet("#orderSheet");
  }

  $("#orderForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = {
      customer_name: $("#o_name").value.trim(), phone: $("#o_phone").value.trim(),
      address: $("#o_address").value.trim(), details: $("#o_details").value.trim(),
      delivery: $('input[name="o_delivery"]:checked').value, due_date: $("#o_due").value, notify: $("#o_notify").checked,
    };
    if (!body.customer_name) return sheetError("#orderErr", "กรุณาใส่ชื่อลูกค้า");
    if (body.delivery === "ship" && body.address.length < 10) return sheetError("#orderErr", "กรุณาใส่ที่อยู่จัดส่ง หรือเลือก \"รับที่ร้าน/บูท\"");
    const btn = $("#orderSave"); busy(btn, true);
    try {
      let res;
      if (editingOrder) res = await api(`/admin/api/orders/${editingOrder.id}`, { body });
      else {
        if (fromThread) { body.line_user_id = fromThread.line_user_id; body.inbox_ids = fromThread.messages.map((m) => m.id); }
        res = await api("/admin/api/orders", { body });
        if (fromThread) { state.inbox = state.inbox.filter((t) => t.line_user_id !== fromThread.line_user_id); renderInbox(); }
      }
      replaceOrder(res.order);
      closeSheet();
      state.filter = String(res.order.stage);
      $$("#orderFilter button").forEach((x) => x.classList.toggle("on", x.dataset.f === state.filter));
      if (state.tab !== "orders") showTab("orders");
      renderOrders(res.order.id);
      toast(editingOrder ? "บันทึกแล้ว" : `สร้างออเดอร์ ${res.order.order_no} แล้ว`);
    } catch (err) { sheetError("#orderErr", err.message); }
    busy(btn, false);
  });

  /* ================= INBOX ================= */
  function askText(missing) {
    const map = { "ชื่อผู้รับ": "ชื่อผู้รับ", "เบอร์โทร": "เบอร์โทร", "รหัสไปรษณีย์": "รหัสไปรษณีย์", "ที่อยู่ (สั้นเกินไป)": "ที่อยู่ให้ครบ" };
    return `รบกวนขอ${missing.map((m) => map[m] || m).join(" และ")} สำหรับจัดส่งแว่นด้วยนะคะ 🙏`;
  }

  function threadCard(t) {
    const s = t.suggestion || {};
    const initials = esc((t.display_name || "?").trim().slice(0, 1));
    const msgs = t.messages.slice(-8).map((m) => m.type === "image"
      ? `<button class="bubble-img" data-img="${esc(m.line_message_id)}" aria-label="ดูรูปจากลูกค้า"></button>`
      : m.kind === "button"
        ? `<div class="bubble bubble-btn" title="ลูกค้ากดปุ่มในการ์ด">${esc(m.text)}</div>`
        : `<div class="bubble">${esc(m.text)}</div>`).join("");
    const hasText = !!t.has_typed_text;
    const interests = (t.interests || []).map((x) => `<span class="chip interest">สนใจ ${esc(x)}</span>`).join(" ");
    const parsed = hasText ? `
      <div class="parsed">
        <div class="row"><span class="k">ชื่อ</span><span class="v">${esc(s.name) || '<span class="missing">ไม่พบ</span>'}</span></div>
        <div class="row"><span class="k">เบอร์</span><span class="v">${esc(s.phone) || '<span class="missing">ไม่พบ</span>'}</span></div>
        <div class="row"><span class="k">ที่อยู่</span><span class="v">${esc(s.address) || '<span class="missing">ไม่พบ</span>'}</span></div>
      </div>` : "";
    const missing = (s.missing || []).filter((m) => hasText);
    return `
      <article class="card" data-user="${esc(t.line_user_id)}">
        <div class="who">
          <div class="avatar" ${t.picture_url ? `style="background-image:url('${esc(t.picture_url)}')"` : ""}>${t.picture_url ? "" : initials}</div>
          <div style="flex:1;min-width:0"><h3 class="card-title">${esc(t.display_name)}</h3><p class="card-meta">${timeAgo(t.messages[t.messages.length - 1].created_at)}</p></div>
          ${t.has_image ? '<span class="chip ok">มีรูป/สลิป</span>' : ""}
        </div>
        ${interests ? `<p class="card-note">${interests}</p>` : ""}
        <div class="bubbles">${msgs}</div>
        ${parsed}
        ${missing.length ? `<p class="card-note"><span class="chip warn">ขาด ${esc(missing.join(", "))}</span></p>` : ""}
        <div class="card-actions" style="flex-wrap:wrap">
          <button class="btn btn-coat" data-act="make" style="flex:1 1 180px">สร้างออเดอร์</button>
          ${missing.length ? `<button class="btn btn-ghost btn-sm" data-act="ask">คัดลอกข้อความขอข้อมูล</button>` : ""}
          <button class="btn btn-ghost btn-sm" data-act="dismiss">ไม่ใช่ออเดอร์</button>
        </div>
      </article>`;
  }

  function renderInbox() {
    const el = $("#inboxList");
    const badge = $("#inboxBadge");
    const n = state.inbox.length;
    if (String(n) !== badge.textContent) { badge.textContent = n; badge.classList.remove("pop"); void badge.offsetWidth; badge.classList.add("pop"); }
    badge.hidden = !n;
    if (!n) { el.innerHTML = `<div class="empty"><b>ไม่มีข้อความใหม่</b>ข้อความที่ลูกค้าพิมพ์ในแชท (เช่น ที่อยู่จัดส่ง) จะขึ้นที่นี่</div>`; return; }
    el.innerHTML = state.inbox.map(threadCard).join("");
    $$(".bubble-img", el).forEach((b) => {
      const img = new Image();
      img.onload = () => { b.style.backgroundImage = `url('${img.src}')`; b.classList.add("loaded"); };
      img.onerror = () => { b.classList.add("loaded"); b.textContent = "รูปหมดอายุ"; };
      img.src = `/admin/inbox_image/${encodeURIComponent(b.dataset.img)}`;
    });
  }

  $("#inboxList").addEventListener("click", async (e) => {
    const imgBtn = e.target.closest("[data-img]");
    if (imgBtn) { const lb = $("#lightbox"); lb.querySelector("img").src = `/admin/inbox_image/${encodeURIComponent(imgBtn.dataset.img)}`; lb.classList.add("open"); return; }
    const btn = e.target.closest("[data-act]"); if (!btn) return;
    const uid = btn.closest("[data-user]").dataset.user;
    const t = state.inbox.find((x) => x.line_user_id === uid); if (!t) return;
    if (btn.dataset.act === "make") openOrderSheet(null, t);
    if (btn.dataset.act === "ask") {
      const text = askText(t.suggestion.missing || []);
      try { await navigator.clipboard.writeText(text); toast("คัดลอกแล้ว วางในแชทลูกค้าได้เลย"); }
      catch { window.prompt("คัดลอกข้อความนี้", text); }
    }
    if (btn.dataset.act === "dismiss") {
      const idx = state.inbox.indexOf(t);
      state.inbox.splice(idx, 1); renderInbox();
      let undone = false;
      const timer = setTimeout(() => { if (!undone) api(`/admin/api/inbox/${encodeURIComponent(uid)}/dismiss`, { body: {} }).catch(() => {}); }, 6000);
      toast("ซ่อนข้อความแล้ว", { label: "เลิกทำ", run: () => { undone = true; clearTimeout(timer); state.inbox.splice(idx, 0, t); renderInbox(); } });
    }
  });
  $("#lightbox").addEventListener("click", () => $("#lightbox").classList.remove("open"));

  /* ================= PROMOTIONS ================= */
  const SWATCHES = ["#1E6B7A", "#1B2740", "#7A4E2D", "#B42318", "#2F7D4F", "#B45309"];

  function promoCard(p, i, n) {
    return `
      <article class="card promo ${p.is_active ? "" : "off"}" data-id="${p.id}">
        <div class="promo-thumb" ${p.image_url ? `style="background-image:url('${esc(p.image_url)}')"` : ""}>${p.image_url ? "" : "ไม่มีรูป"}</div>
        <div style="min-width:0">
          <h3 class="card-title">${esc(p.title)}</h3>
          <p class="card-meta">${p.price ? `<span class="promo-price">${esc(p.price)}</span>` : ""}${p.tag ? ` · ${esc(p.tag)}` : ""}${p.images && p.images.length ? ` · 🖼 ${p.images.length} รูป` : ""}</p>
          ${p.expires_on ? `<p class="card-meta">${daysUntil(p.expires_on) < 0 ? '<span class="chip due-late">หมดเขตแล้ว ลูกค้าไม่เห็น</span>' : `ถึง ${thDate(p.expires_on)}`}</p>` : ""}
          <div class="promo-row">
            <label class="switch"><input type="checkbox" data-act="active" ${p.is_active ? "checked" : ""}><span class="track-s"></span>${p.is_active ? "แสดงอยู่" : "ซ่อนอยู่"}</label>
            <span class="promo-tools">
            <button class="icon-btn" data-act="up" aria-label="เลื่อนขึ้น" ${i === 0 ? "disabled" : ""}><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 15l6-6 6 6"/></svg></button>
            <button class="icon-btn" data-act="down" aria-label="เลื่อนลง" ${i === n - 1 ? "disabled" : ""}><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 9l6 6 6-6"/></svg></button>
            <button class="icon-btn" data-act="edit" aria-label="แก้ไขโปรโมชั่น"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20h4L19 9l-4-4L4 16z"/></svg></button>
            </span>
          </div>
        </div>
      </article>`;
  }
  function renderPromos() {
    const el = $("#promoList"), list = state.promotions;
    el.innerHTML = list.length ? list.map((p, i) => promoCard(p, i, list.length)).join("")
      : `<div class="empty"><b>ยังไม่มีโปรโมชั่น</b>กดปุ่ม "โปรใหม่" ถ่ายรูปแล้วลงโปรได้เลย</div>`;
  }

  $("#promoList").addEventListener("click", async (e) => {
    const t = e.target.closest("[data-act]"); if (!t || t.dataset.act === "active") return;
    const id = Number(t.closest("[data-id]").dataset.id);
    const i = state.promotions.findIndex((p) => p.id === id);
    if (t.dataset.act === "edit") return openPromoSheet(state.promotions[i]);
    const j = t.dataset.act === "up" ? i - 1 : i + 1;
    if (j < 0 || j >= state.promotions.length) return;
    [state.promotions[i], state.promotions[j]] = [state.promotions[j], state.promotions[i]];
    renderPromos();
    try { await api("/admin/api/promotions/order", { body: { ids: state.promotions.map((p) => p.id) } }); }
    catch (err) { toast(err.message); }
  });
  $("#promoList").addEventListener("change", async (e) => {
    if (e.target.dataset.act !== "active") return;
    const id = Number(e.target.closest("[data-id]").dataset.id);
    const p = state.promotions.find((x) => x.id === id);
    p.is_active = e.target.checked;
    renderPromos();
    try { await api(`/admin/api/promotions/${id}/active`, { body: { active: p.is_active } }); toast(p.is_active ? "ลูกค้าเห็นโปรนี้แล้ว" : "ซ่อนโปรนี้แล้ว"); }
    catch (err) { toast(err.message); }
  });

  // ---- promo sheet
  let editingPromo = null, promoBlob = null, promoPreviewUrl = "", removeImage = false, promoColor = SWATCHES[0];
  let gallery = [];   // {id?, url, caption, file?, uploading?}
  const GAL_MAX = 8;

  function renderGallery() {
    const g = $("#galGrid");
    g.innerHTML = gallery.map((it, i) => `
      <div class="gal-item ${it.uploading ? "uploading" : ""}" data-i="${i}">
        <div class="gal-thumb" style="background-image:url('${esc(it.url)}')"></div>
        <button type="button" class="gal-del" data-del="${i}" aria-label="ลบรูปนี้">×</button>
        <input class="gal-cap" data-cap="${i}" maxlength="40" placeholder="คำบรรยาย" value="${esc(it.caption || "")}">
      </div>`).join("") + (gallery.length < GAL_MAX ? `
      <button type="button" class="gal-add" id="galAdd"><span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg><br>เพิ่มรูป</span></button>` : "");
    renderLinePreview();
  }

  async function uploadGalleryItem(promoId, it) {
    const fd = new FormData();
    fd.append("image", it.file, "item.jpg");
    fd.append("caption", it.caption || "");
    const res = await api(`/admin/api/promotions/${promoId}/images`, { body: fd });
    return res.promotion;
  }

  $("#galGrid").addEventListener("click", async (e) => {
    if (e.target.closest("#galAdd")) return $("#p_gallery").click();
    const del = e.target.closest("[data-del]");
    if (del) {
      const it = gallery[+del.dataset.del];
      gallery.splice(+del.dataset.del, 1); renderGallery();
      if (it.id) { try { await api(`/admin/api/promo_images/${it.id}/delete`, { body: {} }); syncPromo(editingPromo && editingPromo.id); } catch (err) { toast(err.message); } }
    }
  });
  $("#galGrid").addEventListener("change", async (e) => {
    const inp = e.target.closest("[data-cap]"); if (!inp) return;
    const it = gallery[+inp.dataset.cap]; it.caption = inp.value.trim(); renderLinePreview();
    if (it.id) { try { await api(`/admin/api/promo_images/${it.id}`, { body: { caption: it.caption } }); } catch (err) { toast(err.message); } }
  });
  $("#galGrid").addEventListener("input", (e) => { const inp = e.target.closest("[data-cap]"); if (inp) { gallery[+inp.dataset.cap].caption = inp.value; renderLinePreview(); } });

  $("#p_gallery").addEventListener("change", async (e) => {
    const files = [...e.target.files].slice(0, GAL_MAX - gallery.length);
    e.target.value = "";
    for (const f of files) {
      let file; try { file = await compressImage(f, 1080, 0.85); } catch { file = f; }
      if (file.size > 8 * 1024 * 1024) { toast("มีรูปใหญ่เกินไป ข้ามไป 1 รูป"); continue; }
      const it = { url: URL.createObjectURL(file), caption: "", file };
      gallery.push(it);
      if (editingPromo && editingPromo.id) {
        it.uploading = true; renderGallery();
        try {
          const p = await uploadGalleryItem(editingPromo.id, it);
          const saved = p.images[p.images.length - 1];
          Object.assign(it, { id: saved.id, uploading: false, file: null });
          syncPromo(editingPromo.id, p);
        } catch (err) { gallery.splice(gallery.indexOf(it), 1); toast(err.message); }
      }
      renderGallery();
    }
  });

  function syncPromo(id, fresh) {
    if (!id) return;
    const i = state.promotions.findIndex((p) => p.id === id);
    if (fresh && i >= 0) state.promotions[i] = fresh;
    renderPromos();
  }
  $("#swatches").innerHTML = SWATCHES.map((c) => `<button type="button" class="swatch" style="background:${c}" data-c="${c}" aria-label="สี ${c}" aria-pressed="false"></button>`).join("");
  $("#swatches").addEventListener("click", (e) => { const b = e.target.closest("[data-c]"); if (b) { promoColor = b.dataset.c; paintSwatches(); renderLinePreview(); } });
  function paintSwatches() { $$("#swatches .swatch").forEach((s) => s.setAttribute("aria-pressed", String(s.dataset.c === promoColor))); }

  function setPhoto(url) {
    const pick = $("#photoPick");
    pick.style.backgroundImage = url ? `url('${url}')` : "";
    pick.classList.toggle("has", !!url);
    $("#removePhoto").hidden = !url;
  }

  function openPromoSheet(p) {
    editingPromo = p || null; promoBlob = null; removeImage = false;
    $("#promoTitle").textContent = p ? "แก้ไขโปรโมชั่น" : "โปรโมชั่นใหม่";
    $("#p_title").value = p ? p.title || "" : "";
    $("#p_price").value = p ? p.price || "" : "";
    $("#p_tag").value = p ? p.tag || "" : "";
    $("#p_details").value = p ? p.details || "" : "";
    $("#p_exp").value = p ? p.expires_on || "" : "";
    $("#p_active").checked = p ? p.is_active : true;
    promoColor = (p && SWATCHES.includes(p.color)) ? p.color : SWATCHES[0];
    promoPreviewUrl = p && p.image_url ? p.image_url : "";
    gallery = (p && p.images ? p.images : []).map((im) => ({ id: im.id, url: im.image_url, caption: im.caption }));
    setPhoto(promoPreviewUrl); paintSwatches(); renderGallery();
    openSheet("#promoSheet");
  }

  $("#photoPick").addEventListener("click", () => $("#p_image").click());
  $("#removePhoto").addEventListener("click", () => { promoBlob = null; promoPreviewUrl = ""; removeImage = true; setPhoto(""); renderLinePreview(); });
  $("#p_image").addEventListener("change", async (e) => {
    const file = e.target.files[0]; if (!file) return;
    $("#photoPick").classList.add("has");
    try { promoBlob = await compressImage(file); }
    catch { promoBlob = file; }
    if (promoBlob.size > 8 * 1024 * 1024) { promoBlob = null; toast("รูปใหญ่เกินไป ลองเลือกรูปอื่น"); return; }
    removeImage = false;
    promoPreviewUrl = URL.createObjectURL(promoBlob);
    setPhoto(promoPreviewUrl); renderLinePreview();
    e.target.value = "";
  });

  async function compressImage(file, maxSide = 1280, quality = 0.85) {
    const bmp = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, maxSide / Math.max(bmp.width, bmp.height));
    const w = Math.round(bmp.width * scale), h = Math.round(bmp.height * scale);
    const canvas = document.createElement("canvas"); canvas.width = w; canvas.height = h;
    const ctx = canvas.getContext("2d"); ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, w, h); ctx.drawImage(bmp, 0, 0, w, h);
    const blob = await new Promise((r) => canvas.toBlob(r, "image/jpeg", quality));
    if (!blob) throw new Error("compress");
    return new File([blob], "promo.jpg", { type: "image/jpeg" });
  }

  const POP = { "#1E6B7A": "#5EEAD4", "#1B2740": "#93C5FD", "#7A4E2D": "#FDBA74", "#B42318": "#FCA5A5", "#2F7D4F": "#86EFAC", "#B45309": "#FDE68A" };
  function renderLinePreview() {
    const title = $("#p_title").value.trim() || "ชื่อโปรโมชั่น";
    let price = $("#p_price").value.trim();
    if (price && !/[฿บาท]/.test(price)) price = `฿${price.replace(/-$/, "")}`;
    const tag = $("#p_tag").value.trim() || "🔥 โปรเด็ด";
    const details = $("#p_details").value.split("\n").map((s) => s.trim()).filter(Boolean).slice(0, 6);
    const exp = $("#p_exp").value;
    const pop = POP[promoColor] || "#FDE68A";
    const pills = `<div class="lp2-pills"><span class="lp2-pill" style="background:${promoPreviewUrl ? promoColor : "rgba(255,255,255,.2)"}">${esc(tag)}</span>${exp ? `<span class="lp2-pill dark">⏳ ถึง ${thDate(exp)}</span>` : ""}</div>`;
    const head = `<div class="lp2-title">${esc(title)}</div>${price ? `<div class="lp2-price" style="color:${pop}">${esc(price)}</div>` : ""}`;
    const hero = promoPreviewUrl
      ? `<div class="lp2-hero" style="background-image:url('${esc(promoPreviewUrl)}')">${pills}<div class="lp2-shade">${head}</div></div>`
      : `<div class="lp2-plain" style="background:linear-gradient(135deg, ${promoColor}, #1B2740)">${pills}<div style="margin-top:28px">${head}</div></div>`;
    const strip = gallery.length ? `<div class="lp2-strip"><div class="lp2-strip-h"><span>ตัวอย่างสินค้า</span><span>ดูทั้งหมด ${gallery.length} รูป ›</span></div>
      <div class="lp2-thumbs">${gallery.slice(0, 3).map((it, i) => `<div class="lp2-thumb" style="background-image:url('${esc(it.url)}')">${i === 2 && gallery.length > 3 ? `<div class="lp2-more">+${gallery.length - 3}</div>` : ""}</div>`).join("")}</div></div>` : "";
    $("#lpCard").innerHTML = `${hero}${strip}
      ${details.length ? `<div class="lp2-details">${details.map((d) => `<div><b style="color:${promoColor}">✦</b> ${esc(d)}</div>`).join("")}</div>` : ""}
      <div class="lp-btn" style="background:${promoColor};margin-top:14px">💬 สนใจโปรนี้</div>
      <div class="lp-link">📞 โทรหาร้าน</div>`;
  }
  ["#p_title", "#p_price", "#p_tag", "#p_details", "#p_exp"].forEach((s) => $(s).addEventListener("input", renderLinePreview));

  $("#promoForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!$("#p_title").value.trim()) return sheetError("#promoErr", "กรุณาใส่ชื่อโปรโมชั่น");
    const fd = new FormData();
    if (editingPromo) fd.append("id", editingPromo.id);
    fd.append("title", $("#p_title").value.trim());
    fd.append("price", $("#p_price").value.trim());
    fd.append("tag", $("#p_tag").value.trim());
    fd.append("details", $("#p_details").value.trim());
    fd.append("expires_on", $("#p_exp").value);
    fd.append("color", promoColor);
    fd.append("is_active", $("#p_active").checked ? "1" : "0");
    if (removeImage) fd.append("remove_image", "1");
    if (promoBlob) fd.append("image", promoBlob, promoBlob.name || "promo.jpg");
    const btn = $("#promoSave"); busy(btn, true, promoBlob ? "กำลังอัปโหลดรูป" : "กำลังบันทึก");
    try {
      const res = await api("/admin/api/promotions", { body: fd });
      const queued = gallery.filter((it) => !it.id && it.file);
      for (let k = 0; k < queued.length; k++) {
        busy(btn, true, `กำลังอัปโหลดรูป ${k + 1}/${queued.length}`);
        try { res.promotion = await uploadGalleryItem(res.promotion.id, queued[k]); } catch (err) { toast(err.message); }
      }
      const i = state.promotions.findIndex((p) => p.id === res.promotion.id);
      if (i >= 0) state.promotions[i] = res.promotion; else state.promotions.unshift(res.promotion);
      renderPromos(); closeSheet();
      const card = $(`#promoList [data-id="${res.promotion.id}"]`); card && card.classList.add("flash");
      toast(res.promotion.is_active ? "บันทึกแล้ว ลูกค้าเห็นโปรนี้ในเมนูโปรโมชั่น" : "บันทึกแล้ว (ซ่อนไว้)");
    } catch (err) { sheetError("#promoErr", err.message); }
    busy(btn, false);
  });

  /* ================= BOOTH ================= */
  function renderBooth() {
    const el = $("#boothList");
    el.innerHTML = state.schedules.length ? state.schedules.map((s) => `
      <article class="card ${s.is_active ? "" : "promo off"}" data-id="${s.id}">
        <div class="card-top">
          <div style="flex:1;min-width:0">
            <h3 class="card-title">${esc(s.location)}</h3>
            <p class="card-meta">${esc(s.date_range)}${s.note ? " · " + esc(s.note) : ""}</p>
          </div>
          <button class="icon-btn" data-act="edit" aria-label="แก้ไข"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20h4L19 9l-4-4L4 16z"/></svg></button>
        </div>
        <div class="promo-row"><label class="switch"><input type="checkbox" data-act="active" ${s.is_active ? "checked" : ""}><span class="track-s"></span>${s.is_active ? "ลูกค้าเห็นอยู่" : "ปิดอยู่"}</label></div>
      </article>`).join("") : `<div class="empty"><b>ยังไม่มีตารางบูท</b>กด "เพิ่มบูท" เพื่อบอกลูกค้าว่าสัปดาห์นี้ไปออกบูทที่ไหน</div>`;
  }
  $("#boothList").addEventListener("change", async (e) => {
    if (e.target.dataset.act !== "active") return;
    const id = Number(e.target.closest("[data-id]").dataset.id);
    try { const r = await api("/admin/api/booth", { body: { id, is_active: e.target.checked } }); state.schedules = r.schedules; renderBooth(); }
    catch (err) { toast(err.message); }
  });
  $("#boothList").addEventListener("click", (e) => {
    const b = e.target.closest('[data-act="edit"]'); if (!b) return;
    openBoothSheet(state.schedules.find((s) => s.id === Number(b.closest("[data-id]").dataset.id)));
  });
  let editingBooth = null;
  function openBoothSheet(s) {
    editingBooth = s || null;
    $("#boothTitle").textContent = s ? "แก้ไขตารางบูท" : "เพิ่มตารางบูท";
    $("#b_range").value = s ? s.date_range : ""; $("#b_loc").value = s ? s.location : ""; $("#b_note").value = s ? (s.note || "") : "";
    openSheet("#boothSheet");
  }
  $("#boothForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = { id: editingBooth && editingBooth.id, date_range: $("#b_range").value.trim(), location: $("#b_loc").value.trim(), note: $("#b_note").value.trim(), is_active: editingBooth ? !!editingBooth.is_active : true };
    if (!body.date_range || !body.location) return sheetError("#boothErr", "กรุณาใส่ช่วงวันและสถานที่");
    const btn = $("#boothSave"); busy(btn, true);
    try { const r = await api("/admin/api/booth", { body }); state.schedules = r.schedules; renderBooth(); closeSheet(); toast("บันทึกตารางบูทแล้ว"); }
    catch (err) { sheetError("#boothErr", err.message); }
    busy(btn, false);
  });

  /* ================= boot ================= */
  async function load(quiet) {
    try {
      const d = await api("/admin/api/state");
      Object.assign(state, { orders: d.orders, inbox: d.inbox, promotions: d.promotions, schedules: d.schedules });
      const t = new Date(d.today + "T00:00:00");
      $("#todayLabel").textContent = `วัน${["อาทิตย์", "จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์"][t.getDay()]}ที่ ${thDate(d.today)}`;
      if (!openSheetEl) { renderOrders(); renderInbox(); renderPromos(); renderBooth(); }
    } catch (err) { if (!quiet && err.message !== "login") toast("โหลดข้อมูลไม่สำเร็จ ลองรีเฟรชหน้า"); }
  }
  /* ================= LINE quota ================= */
  async function loadQuota() {
    try {
      const q = await api("/admin/api/quota");
      const used = q.used != null ? q.used : q.logged_this_month, limit = q.limit;
      const pill = $("#quotaPill"), fill = $("#quotaFill");
      const ratio = limit ? used / limit : 0, cls = ratio >= 0.9 ? "full" : ratio >= 0.7 ? "warn" : "";
      pill.hidden = false;
      pill.className = "quota-pill " + cls;
      pill.textContent = limit ? `LINE ${used}/${limit}` : `LINE ใช้ไป ${used}`;
      fill.className = cls; fill.style.width = (limit ? Math.min(100, ratio * 100) : 0) + "%";
      $("#quotaText").textContent = limit
        ? `ใช้ไป ${used} จาก ${limit} ข้อความ เหลือ ${Math.max(0, limit - used)} (เริ่มนับใหม่วันที่ 1 ทุกเดือน)`
        : `ใช้ไป ${used} ข้อความเดือนนี้`;
      $("#quotaLog").innerHTML = q.log.length
        ? q.log.map((r) => `<li class="${r.ok ? "" : "fail"}"><span>${esc(r.reason)}${r.name ? " · " + esc(r.name) : ""}</span><small>${esc(timeAgo(r.at))}</small></li>`).join("")
        : `<li class="empty">ยังไม่มีข้อความที่ใช้โควต้า</li>`;
    } catch (e) { /* quota is optional */ }
  }
  $("#quotaPill").addEventListener("click", () => { loadQuota(); openSheet("#quotaSheet"); });
  loadQuota();

  const startTab = location.hash.slice(1);
  showTab(["orders", "inbox", "promos", "booth"].includes(startTab) ? startTab : "orders");
  load();
  // keep the inbox fresh while the page is open
  setInterval(() => { if (document.visibilityState === "visible" && !openSheetEl) load(true); }, 60000);
})();
