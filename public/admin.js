const adminState = {
  token: localStorage.getItem("fl_admin_token") || "",
  data: null,
};

const PERMISSION_LABELS = {
  confirm_payments: "Confirm / Reject Payments",
  update_order_status: "Update Order Fulfillment",
  manage_products: "Add / Edit / Delete Products & Stock",
  manage_customers: "Manage Regular Customers",
  reply_chat: "Reply in Live Chat",
  manage_settings: "Edit Bank & Business Settings",
};

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function fmtMoney(amount) {
  const sym = adminState.data?.settings?.currency_symbol || "₦";
  return `${sym}${Number(amount || 0).toLocaleString()}`;
}

function hasPerm(perm) {
  const me = adminState.data?.current_admin;
  if (!me) return false;
  if (me.role === "owner") return true;
  return (me.permissions || []).includes(perm);
}

async function api(url, options = {}) {
  const res = await fetch(url, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      "X-Admin-Token": adminState.token,
      ...(options.headers || {}),
    },
  });
  if (res.status === 401) {
    localStorage.removeItem("fl_admin_token");
    adminState.token = "";
    showLogin();
    throw new Error("Unauthorized");
  }
  const data = await res.json();
  if (!res.ok) {
    alert(data.error || "Request failed");
    throw new Error(data.error || "Request failed");
  }
  return data;
}

function showLogin() {
  document.getElementById("loginCard").style.display = "block";
  document.getElementById("dashboard").style.display = "none";
  document.getElementById("logoutBtn").style.display = "none";
  document.getElementById("adminIdentity").textContent =
    "Private portal: inventory, product images, bank confirmations & audit trail";
}

function showDashboard() {
  document.getElementById("loginCard").style.display = "none";
  document.getElementById("dashboard").style.display = "block";
  document.getElementById("logoutBtn").style.display = "inline-flex";
}

async function loadOverview() {
  const data = await api("/api/admin/overview");
  adminState.data = data;
  const me = data.current_admin;
  document.getElementById("adminIdentity").textContent =
    `Signed in as ${me.name} (${me.email}) — ${me.role.toUpperCase()}`;

  // Apply permission visibility to tabs
  document.getElementById("tabBtnOrders").style.display =
    hasPerm("confirm_payments") || hasPerm("update_order_status") ? "inline-flex" : "none";
  document.getElementById("tabBtnProducts").style.display = hasPerm("manage_products") ? "inline-flex" : "none";
  document.getElementById("tabBtnCustomers").style.display = hasPerm("manage_customers") ? "inline-flex" : "none";
  document.getElementById("tabBtnChat").style.display = hasPerm("reply_chat") ? "inline-flex" : "none";
  document.getElementById("tabBtnSettings").style.display = hasPerm("manage_settings") ? "inline-flex" : "none";
  document.getElementById("tabBtnOwner").style.display = me.role === "owner" ? "inline-flex" : "none";

  const orders = adminState.data.orders || [];
  const pendingCount = orders.filter((o) => o.payment_status === "transfer_sent" || o.payment_status === "awaiting_transfer").length;
  document.getElementById("tabBtnOrders").textContent =
    pendingCount > 0 ? `Orders & Bank Confirmations (${pendingCount} pending)` : "Orders & Bank Confirmations";
  renderOrders();
  renderProducts();
  renderCustomers();
  renderChats();
  renderSettings();
  if (me.role === "owner") {
    renderOwnerPanel();
  }
}

function renderOrders() {
  const tbody = document.getElementById("ordersBody");
  const orders = adminState.data.orders || [];
  if (!orders.length) {
    tbody.innerHTML = `<tr><td colspan="7" style="color:var(--muted);">No wholesale orders yet.</td></tr>`;
    return;
  }

  const canPay = hasPerm("confirm_payments");
  const canFulfill = hasPerm("update_order_status");

  tbody.innerHTML = orders
    .map((o) => {
      const itemsSummary = (o.items || [])
        .map((i) => `${i.quantity}x ${escapeHtml(i.name)} (${escapeHtml(i.pack_label || i.unit || "")})`)
        .join("<br>");
      const canConfirm = canPay && o.payment_status !== "confirmed" && o.payment_status !== "rejected";
      return `
        <tr>
          <td>
            <strong>${escapeHtml(o.order_code)}</strong>
            <div style="font-size:0.75rem;color:var(--muted);">${escapeHtml(o.created_at)}</div>
            ${o.payment_reference ? `<div style="font-size:0.76rem;color:var(--accent-dark);">Ref: ${escapeHtml(o.payment_reference)}</div>` : ""}
          </td>
          <td>
            <strong>${escapeHtml(o.business_name)}</strong>
            <div style="font-size:0.78rem;">${escapeHtml(o.email)}</div>
            <div style="font-size:0.78rem;">${escapeHtml(o.phone)}</div>
            <div style="font-size:0.76rem;color:var(--muted);">${escapeHtml(o.location)}</div>
          </td>
          <td style="font-size:0.82rem;">${itemsSummary}</td>
          <td><strong>${fmtMoney(o.total_amount)}</strong></td>
          <td><span class="status-pill status-${escapeHtml(o.payment_status)}">${escapeHtml(o.payment_status.replaceAll("_", " "))}</span></td>
          <td>
            <select ${canFulfill ? "" : "disabled"} onchange="updateOrderStatus(${o.id}, this.value)" style="width:130px;padding:6px;">
              ${["pending", "confirmed", "dispatched", "delivered"]
                .map((s) => `<option value="${s}" ${o.order_status === s ? "selected" : ""}>${s}</option>`)
                .join("")}
            </select>
          </td>
          <td>
            <div style="display:flex;flex-direction:column;gap:6px;">
              ${
                canConfirm
                  ? `<button class="btn btn-success btn-sm" onclick="confirmPayment(${o.id})">Confirm Payment</button>`
                  : o.payment_status === "confirmed"
                  ? `<span style="font-size:0.75rem;color:var(--mint);font-weight:700;">Confirmed ✓</span>`
                  : `<span style="font-size:0.75rem;color:var(--muted);">No permission</span>`
              }
              ${
                canPay && o.payment_status !== "rejected" && o.payment_status !== "confirmed"
                  ? `<button class="btn btn-danger btn-sm" onclick="rejectPayment(${o.id})">Reject</button>`
                  : ""
              }
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

window.confirmPayment = async function (orderId) {
  const res = await api(`/api/admin/orders/${orderId}/confirm-payment`, { method: "POST", body: "{}" });
  if (res.receipt_emailed) {
    alert(`Payment confirmed for ${res.order_code}. Stock reduced & receipt emailed to customer and Owner!`);
  } else {
    alert(`Payment confirmed for ${res.order_code} and stock reduced. (Email receipt not sent: ${res.email_info} — configure SMTP_* env vars in Vercel for automatic emails.)`);
  }
  await loadOverview();
};

window.rejectPayment = async function (orderId) {
  if (!confirm("Reject payment and restore reserved stock?")) return;
  await api(`/api/admin/orders/${orderId}/status`, {
    method: "POST",
    body: JSON.stringify({ payment_status: "rejected" }),
  });
  await loadOverview();
};

window.updateOrderStatus = async function (orderId, orderStatus) {
  await api(`/api/admin/orders/${orderId}/status`, {
    method: "POST",
    body: JSON.stringify({ order_status: orderStatus }),
  });
  await loadOverview();
};

function renderProducts() {
  const cats = adminState.data.categories || [];
  document.getElementById("pCat").innerHTML = cats
    .map((c) => `<option value="${c.id}">${escapeHtml(c.name)}</option>`)
    .join("");

  const tbody = document.getElementById("productsBody");
  const prods = adminState.data.products || [];
  tbody.innerHTML = prods
    .map(
      (p) => `
      <tr>
        <td>
          <img src="${escapeHtml(p.image_url || "/images/default-icecream.svg")}" alt="${escapeHtml(p.name)}" style="width:56px;height:40px;object-fit:cover;border-radius:6px;border:1px solid var(--border);display:block;margin-bottom:4px;" />
          <input id="edit-img-${p.id}" type="text" value="${escapeHtml(p.image_url || "")}" placeholder="/images/..." style="width:130px;padding:4px;font-size:0.75rem;" />
        </td>
        <td>
          <strong>${escapeHtml(p.name)}</strong>
          <div style="font-size:0.76rem;color:var(--muted);">${escapeHtml(p.sku)} · ${escapeHtml(p.unit)}</div>
        </td>
        <td>${escapeHtml(p.category_name)}</td>
        <td>
          <input id="edit-upb-${p.id}" type="number" min="1" value="${p.units_per_bag || 1}" style="width:70px;padding:6px;" />
        </td>
        <td>
          <input id="edit-price-${p.id}" type="number" step="0.01" value="${p.price}" style="width:110px;padding:6px;" />
        </td>
        <td>
          <input id="edit-qty-${p.id}" type="number" value="${p.quantity_available}" style="width:90px;padding:6px;" />
        </td>
        <td>
          <select id="edit-active-${p.id}" style="width:105px;padding:6px;">
            <option value="1" ${p.is_active ? "selected" : ""}>Active</option>
            <option value="0" ${!p.is_active ? "selected" : ""}>Hidden</option>
          </select>
        </td>
        <td style="display:flex;gap:6px;">
          <button class="btn btn-primary btn-sm" onclick="saveProductRow(${p.id})">Save</button>
          <button class="btn btn-danger btn-sm" onclick="deleteProduct(${p.id})">Delete</button>
        </td>
      </tr>
    `
    )
    .join("");
}

window.saveProductRow = async function (id) {
  const price = parseFloat(document.getElementById(`edit-price-${id}`).value);
  const units_per_bag = parseInt(document.getElementById(`edit-upb-${id}`).value, 10) || 1;
  const quantity_available = parseInt(document.getElementById(`edit-qty-${id}`).value, 10);
  const is_active = parseInt(document.getElementById(`edit-active-${id}`).value, 10);
  const image_url = document.getElementById(`edit-img-${id}`).value.trim();
  await api(`/api/admin/products/${id}`, {
    method: "PUT",
    body: JSON.stringify({ price, units_per_bag, quantity_available, is_active, image_url }),
  });
  await loadOverview();
};

window.deleteProduct = async function (id) {
  if (!confirm("Delete this product?")) return;
  await api(`/api/admin/products/${id}`, { method: "DELETE" });
  await loadOverview();
};

function renderCustomers() {
  const tbody = document.getElementById("customersBody");
  const custs = adminState.data.customers || [];
  tbody.innerHTML = custs
    .map(
      (c) => `
      <tr>
        <td><strong>${escapeHtml(c.business_name)}</strong><div style="font-size:0.75rem;color:var(--muted);">${escapeHtml(c.notes || "")}</div></td>
        <td>${escapeHtml(c.email)}</td>
        <td>${escapeHtml(c.phone)}</td>
        <td>${escapeHtml(c.location)}</td>
        <td><button class="btn btn-danger btn-sm" onclick="deleteCustomer(${c.id})">Remove</button></td>
      </tr>
    `
    )
    .join("");
}

window.deleteCustomer = async function (id) {
  await api(`/api/admin/customers/${id}`, { method: "DELETE" });
  await loadOverview();
};

function renderChats() {
  const container = document.getElementById("chatSessionsList");
  const sessions = adminState.data.chat_sessions || [];
  if (!sessions.length) {
    container.innerHTML = `<p style="color:var(--muted);">No customer chat sessions yet.</p>`;
    return;
  }

  container.innerHTML = sessions
    .map(
      (s) => `
      <div style="border:1px solid var(--border);border-radius:12px;padding:14px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
          <strong>Session: ${escapeHtml(s.session_id)} ${s.order_code ? `(${escapeHtml(s.order_code)})` : ""}</strong>
          <div style="display:flex;align-items:center;gap:8px;">
            <span style="font-size:0.78rem;color:var(--muted);">${escapeHtml(s.last_at)}</span>
            <button class="btn btn-danger btn-sm" onclick="deleteChatSession('${escapeHtml(s.session_id)}')">Delete</button>
          </div>
        </div>
        <div style="display:flex;flex-direction:column;gap:6px;max-height:200px;overflow-y:auto;background:#f8fafc;padding:10px;border-radius:8px;margin-bottom:10px;">
          ${s.messages
            .map(
              (m) => `
              <div class="msg msg-${escapeHtml(m.sender)}">
                <div class="msg-meta">${escapeHtml(m.sender_name)}</div>
                ${escapeHtml(m.message)}
              </div>`
            )
            .join("")}
        </div>
        <div style="display:flex;gap:8px;">
          <input id="reply-${escapeHtml(s.session_id)}" placeholder="Write live admin reply to customer..." />
          <button class="btn btn-navy btn-sm" onclick="sendAdminReply('${escapeHtml(s.session_id)}', '${escapeHtml(s.order_code || "")}')">Send Reply</button>
        </div>
      </div>
    `
    )
    .join("");
}

window.sendAdminReply = async function (sessionId, orderCode) {
  const input = document.getElementById(`reply-${sessionId}`);
  const message = input.value.trim();
  if (!message) return;
  await api("/api/admin/chat/reply", {
    method: "POST",
    body: JSON.stringify({ session_id: sessionId, order_code: orderCode, message }),
  });
  input.value = "";
  await loadOverview();
};

window.deleteChatSession = async function (sessionId) {
  if (!confirm(`Delete live chat session "${sessionId}"?`)) return;
  await api(`/api/admin/chat/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
  await loadOverview();
};

function renderSettings() {
  const s = adminState.data.settings || {};
  document.getElementById("sBiz").value = s.business_name || "";
  document.getElementById("sTagline").value = s.tagline || "";
  document.getElementById("sBank").value = s.bank_name || "";
  document.getElementById("sAccName").value = s.account_name || "";
  document.getElementById("sAccNum").value = s.account_number || "";
  document.getElementById("sCurr").value = s.currency_symbol || "₦";
  document.getElementById("sPhone").value = s.contact_phone || "";
  document.getElementById("sEmail").value = s.contact_email || "";
  document.getElementById("sDelivery").value = s.delivery_note || "";
}

function renderOwnerPanel() {
  const allPerms = adminState.data.all_permissions || [];
  const staffList = adminState.data.staff_users || [];
  const owner = staffList.find((u) => u.role === "owner");
  if (owner) {
    document.getElementById("ownerName").value = owner.name;
    document.getElementById("ownerEmail").value = owner.email;
    document.getElementById("ownerProfileForm").dataset.ownerId = owner.id;
  }

  document.getElementById("newStaffPerms").innerHTML = allPerms
    .map(
      (p) => `
      <label style="display:flex;align-items:center;gap:6px;cursor:pointer;">
        <input type="checkbox" name="newPerm" value="${p}" style="width:auto;" />
        ${escapeHtml(PERMISSION_LABELS[p] || p)}
      </label>`
    )
    .join("");

  const staffOnly = staffList.filter((u) => u.role !== "owner");
  const tbody = document.getElementById("staffBody");
  if (!staffOnly.length) {
    tbody.innerHTML = `<tr><td colspan="4" style="color:var(--muted);">No staff admins permitted yet. Only the Owner has access.</td></tr>`;
  } else {
    tbody.innerHTML = staffOnly
      .map(
        (u) => `
        <tr>
          <td>
            <strong>${escapeHtml(u.name)}</strong>
            <div style="font-size:0.78rem;">${escapeHtml(u.email)}</div>
          </td>
          <td>
            <div style="display:flex;flex-wrap:wrap;gap:8px;font-size:0.78rem;">
              ${allPerms
                .map(
                  (p) => `
                <label style="display:flex;align-items:center;gap:4px;cursor:pointer;">
                  <input type="checkbox" class="staff-perm-${u.id}" value="${p}" ${(u.permissions || []).includes(p) ? "checked" : ""} style="width:auto;" />
                  ${escapeHtml(PERMISSION_LABELS[p] || p)}
                </label>`
                )
                .join("")}
            </div>
          </td>
          <td>
            <select id="staff-active-${u.id}" style="width:105px;padding:6px;">
              <option value="1" ${u.is_active ? "selected" : ""}>Active</option>
              <option value="0" ${!u.is_active ? "selected" : ""}>Disabled</option>
            </select>
          </td>
          <td style="display:flex;gap:6px;">
            <button class="btn btn-primary btn-sm" onclick="saveStaff(${u.id})">Save</button>
            <button class="btn btn-danger btn-sm" onclick="removeStaff(${u.id})">Revoke</button>
          </td>
        </tr>`
      )
      .join("");
  }

  renderAuditLogs();
}

function renderAuditLogs() {
  const q = (document.getElementById("auditFilter")?.value || "").toLowerCase();
  const logs = (adminState.data.audit_logs || []).filter(
    (l) =>
      !q ||
      l.admin_email.toLowerCase().includes(q) ||
      l.action.toLowerCase().includes(q) ||
      l.target.toLowerCase().includes(q) ||
      l.details.toLowerCase().includes(q)
  );

  const tbody = document.getElementById("auditBody");
  if (!logs.length) {
    tbody.innerHTML = `<tr><td colspan="6" style="color:var(--muted);">No matching audit records.</td></tr>`;
    return;
  }
  tbody.innerHTML = logs
    .map(
      (l) => `
      <tr>
        <td style="white-space:nowrap;font-size:0.78rem;">${escapeHtml(l.created_at)}</td>
        <td><strong>${escapeHtml(l.admin_email)}</strong></td>
        <td><span class="cat-tag">${escapeHtml(l.admin_role)}</span></td>
        <td><strong>${escapeHtml(l.action)}</strong></td>
        <td>${escapeHtml(l.target)}</td>
        <td style="font-size:0.8rem;color:var(--muted);">${escapeHtml(l.details)}</td>
      </tr>`
    )
    .join("");
}

window.saveStaff = async function (staffId) {
  const perms = [...document.querySelectorAll(`.staff-perm-${staffId}:checked`)].map((c) => c.value);
  const is_active = parseInt(document.getElementById(`staff-active-${staffId}`).value, 10);
  await api(`/api/admin/staff/${staffId}`, {
    method: "PUT",
    body: JSON.stringify({ permissions: perms, is_active }),
  });
  await loadOverview();
};

window.removeStaff = async function (staffId) {
  if (!confirm("Revoke and delete this staff admin account?")) return;
  await api(`/api/admin/staff/${staffId}`, { method: "DELETE" });
  await loadOverview();
};

// Tabs
document.querySelectorAll(".admin-tabs .pill").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".admin-tabs .pill").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => (p.style.display = "none"));
    btn.classList.add("active");
    document.getElementById(btn.dataset.tab).style.display = "block";
  });
});

let pendingLoginEmail = "";

document.getElementById("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = document.getElementById("adminEmail").value.trim();
  const pin = document.getElementById("adminPin").value.trim();
  const res = await fetch("/api/admin/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, pin }),
  });
  const data = await res.json();
  if (!res.ok) {
    alert(data.error || "Invalid credentials");
    return;
  }

  pendingLoginEmail = data.email;
  document.getElementById("loginForm").style.display = "none";
  document.getElementById("verifyCodeForm").style.display = "block";
  const msgEl = document.getElementById("codePromptMsg");
  if (data.email_sent) {
    msgEl.textContent = `We sent a 6-digit login code to ${data.email}. Enter it below to continue.`;
  } else {
    msgEl.textContent = `SMTP email is not configured yet (${data.mail_info}). Temporary code: ${data.dev_code || ""}. Add SMTP_HOST, SMTP_USER, SMTP_PASS in Vercel so codes go strictly to your email.`;
  }
});

document.getElementById("backToLoginBtn").addEventListener("click", () => {
  document.getElementById("verifyCodeForm").style.display = "none";
  document.getElementById("loginForm").style.display = "block";
});

document.getElementById("verifyCodeForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const code = document.getElementById("adminCode").value.trim();
  const res = await fetch("/api/admin/verify-code", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email: pendingLoginEmail, code }),
  });
  const data = await res.json();
  if (!res.ok) {
    alert(data.error || "Invalid verification code");
    return;
  }
  adminState.token = data.token;
  localStorage.setItem("fl_admin_token", data.token);
  document.getElementById("verifyCodeForm").style.display = "none";
  document.getElementById("loginForm").style.display = "block";
  document.getElementById("adminCode").value = "";
  showDashboard();
  loadOverview();
});

// Live auto-refresh every 6 seconds so new bank transfer orders appear immediately
setInterval(() => {
  if (!adminState.token) return;
  const activeTag = document.activeElement?.tagName;
  if (activeTag === "INPUT" || activeTag === "TEXTAREA" || activeTag === "SELECT") return;
  loadOverview().catch(() => {});
}, 6000);

document.getElementById("logoutBtn").addEventListener("click", () => {
  localStorage.removeItem("fl_admin_token");
  adminState.token = "";
  showLogin();
});

document.getElementById("refreshOrdersBtn").addEventListener("click", loadOverview);
document.getElementById("auditFilter").addEventListener("input", renderAuditLogs);

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("Failed to read file"));
    reader.readAsDataURL(file);
  });
}

document.getElementById("addProductForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  let imageUrl = document.getElementById("pImageUrl").value.trim();
  const fileInput = document.getElementById("pImageFile");
  if (fileInput.files && fileInput.files[0]) {
    const dataUrl = await readFileAsDataUrl(fileInput.files[0]);
    const up = await api("/api/admin/upload-image", {
      method: "POST",
      body: JSON.stringify({ filename: fileInput.files[0].name, data_base64: dataUrl }),
    });
    imageUrl = up.image_url;
  }

  await api("/api/admin/products", {
    method: "POST",
    body: JSON.stringify({
      category_id: document.getElementById("pCat").value,
      name: document.getElementById("pName").value,
      sku: document.getElementById("pSku").value,
      unit: document.getElementById("pUnit").value,
      units_per_bag: document.getElementById("pUnitsPerBag").value,
      price: document.getElementById("pPrice").value,
      quantity_available: document.getElementById("pQty").value,
      min_order_qty: document.getElementById("pMin").value,
      badge: document.getElementById("pBadge").value,
      image_url: imageUrl,
      description: document.getElementById("pDesc").value,
    }),
  });
  e.target.reset();
  await loadOverview();
});

document.getElementById("addCategoryForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/admin/categories", {
    method: "POST",
    body: JSON.stringify({
      name: document.getElementById("cName").value,
      description: document.getElementById("cDesc").value,
    }),
  });
  e.target.reset();
  await loadOverview();
});

document.getElementById("addCustomerForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/admin/customers", {
    method: "POST",
    body: JSON.stringify({
      business_name: document.getElementById("custBiz").value,
      email: document.getElementById("custEmail").value,
      phone: document.getElementById("custPhone").value,
      location: document.getElementById("custLoc").value,
      notes: document.getElementById("custNotes").value,
    }),
  });
  e.target.reset();
  await loadOverview();
});

document.getElementById("settingsForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/admin/settings", {
    method: "PUT",
    body: JSON.stringify({
      business_name: document.getElementById("sBiz").value,
      tagline: document.getElementById("sTagline").value,
      bank_name: document.getElementById("sBank").value,
      account_name: document.getElementById("sAccName").value,
      account_number: document.getElementById("sAccNum").value,
      currency_symbol: document.getElementById("sCurr").value,
      contact_phone: document.getElementById("sPhone").value,
      contact_email: document.getElementById("sEmail").value,
      delivery_note: document.getElementById("sDelivery").value,
    }),
  });
  alert("Settings saved!");
  await loadOverview();
});

document.getElementById("ownerProfileForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const ownerId = e.target.dataset.ownerId;
  if (!ownerId) return;
  const payload = {
    name: document.getElementById("ownerName").value.trim(),
    email: document.getElementById("ownerEmail").value.trim(),
  };
  const newPin = document.getElementById("ownerPin").value.trim();
  if (newPin) payload.pin = newPin;
  await api(`/api/admin/staff/${ownerId}`, { method: "PUT", body: JSON.stringify(payload) });
  document.getElementById("ownerPin").value = "";
  alert("Owner account updated!");
  await loadOverview();
});

document.getElementById("addStaffForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const perms = [...document.querySelectorAll('input[name="newPerm"]:checked')].map((c) => c.value);
  await api("/api/admin/staff", {
    method: "POST",
    body: JSON.stringify({
      name: document.getElementById("staffName").value.trim(),
      email: document.getElementById("staffEmail").value.trim(),
      pin: document.getElementById("staffPin").value.trim(),
      permissions: perms,
    }),
  });
  e.target.reset();
  await loadOverview();
});

document.getElementById("deleteBankBtn").addEventListener("click", async () => {
  if (!confirm("Delete/clear all saved bank account details?")) return;
  await api("/api/admin/settings/bank", { method: "DELETE" });
  alert("Bank details deleted.");
  await loadOverview();
});

function exportCsv(filename, headers, rows) {
  const csvEscape = (v) => `"${String(v ?? "").replaceAll('"', '""')}"`;
  const lines = [headers.map(csvEscape).join(","), ...rows.map((r) => r.map(csvEscape).join(","))];
  const blob = new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

function exportPdf(title, headers, rows) {
  const w = window.open("", "_blank");
  if (!w) {
    alert("Please allow pop-ups to export PDF.");
    return;
  }
  const thead = `<tr>${headers.map((h) => `<th>${escapeHtml(h)}</th>`).join("")}</tr>`;
  const tbody = rows
    .map((r) => `<tr>${r.map((c) => `<td>${escapeHtml(c)}</td>`).join("")}</tr>`)
    .join("");
  w.document.write(`<!DOCTYPE html><html><head><title>${escapeHtml(title)}</title>
    <style>
      body{font-family:Segoe UI,Arial,sans-serif;padding:24px;color:#0f2544;}
      h1{font-size:18px;margin-bottom:4px;}
      p{font-size:12px;color:#64748b;margin-bottom:16px;}
      table{width:100%;border-collapse:collapse;font-size:11px;}
      th,td{border:1px solid #cbd5e1;padding:6px 8px;text-align:left;vertical-align:top;}
      th{background:#f1f5f9;}
    </style></head><body>
    <h1>ABUNDANT PLEASURE — ${escapeHtml(title)}</h1>
    <p>Generated: ${new Date().toLocaleString()}</p>
    <table><thead>${thead}</thead><tbody>${tbody}</tbody></table>
    <script>window.onload=function(){window.print();};</script>
    </body></html>`);
  w.document.close();
}

function getOrdersExportData() {
  const orders = adminState.data?.orders || [];
  const headers = ["Order Code", "Date", "Agent / Business", "Email", "Phone", "Location", "Items", "Total", "Payment Status", "Order Status", "Transfer Ref"];
  const rows = orders.map((o) => [
    o.order_code,
    o.created_at,
    o.business_name,
    o.email,
    o.phone,
    o.location,
    (o.items || []).map((i) => `${i.quantity}x ${i.name} (${i.pack_label || i.unit || ""})`).join("; "),
    o.total_amount,
    o.payment_status,
    o.order_status,
    o.payment_reference || "",
  ]);
  return { headers, rows };
}

function getProductsExportData() {
  const prods = adminState.data?.products || [];
  const headers = ["Code", "Product Name", "Category", "Pack Type", "Units/Bag", "Agent Price (Pc)", "Bag Price", "Available (Pcs)", "Active"];
  const rows = prods.map((p) => [
    p.sku,
    p.name,
    p.category_name,
    p.unit,
    p.units_per_bag || 1,
    p.price,
    Number((Number(p.price) * (p.units_per_bag || 1)).toFixed(2)),
    p.quantity_available,
    p.is_active ? "Active" : "Hidden",
  ]);
  return { headers, rows };
}

function getAuditExportData() {
  const logs = adminState.data?.audit_logs || [];
  const headers = ["Time", "Admin Email", "Role", "Action", "Target", "Details"];
  const rows = logs.map((l) => [l.created_at, l.admin_email, l.admin_role, l.action, l.target, l.details]);
  return { headers, rows };
}

document.getElementById("exportOrdersCsvBtn").addEventListener("click", () => {
  const { headers, rows } = getOrdersExportData();
  exportCsv("abundant-pleasure-orders.csv", headers, rows);
});
document.getElementById("exportOrdersPdfBtn").addEventListener("click", () => {
  const { headers, rows } = getOrdersExportData();
  exportPdf("Wholesale Orders Report", headers, rows);
});

document.getElementById("exportProductsCsvBtn").addEventListener("click", () => {
  const { headers, rows } = getProductsExportData();
  exportCsv("abundant-pleasure-inventory.csv", headers, rows);
});
document.getElementById("exportProductsPdfBtn").addEventListener("click", () => {
  const { headers, rows } = getProductsExportData();
  exportPdf("Inventory & Price List Report", headers, rows);
});

document.getElementById("exportAuditCsvBtn").addEventListener("click", () => {
  const { headers, rows } = getAuditExportData();
  exportCsv("abundant-pleasure-audit-log.csv", headers, rows);
});
document.getElementById("exportAuditPdfBtn").addEventListener("click", () => {
  const { headers, rows } = getAuditExportData();
  exportPdf("Admin Audit Log Report", headers, rows);
});

if (adminState.token) {
  showDashboard();
  loadOverview().catch(() => showLogin());
} else {
  showLogin();
}
