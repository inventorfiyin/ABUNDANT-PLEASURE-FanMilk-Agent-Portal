const state = {
  settings: {},
  categories: [],
  products: [],
  selectedCategoryId: "all",
  searchQuery: "",
  cart: JSON.parse(localStorage.getItem("fl_cart") || "[]"),
  sessionId:
    localStorage.getItem("fl_chat_session") ||
    (window.crypto?.randomUUID ? `sess-${crypto.randomUUID()}` : `sess-${Math.random().toString(36).slice(2, 12)}`),
  activeOrderCode: localStorage.getItem("fl_active_order") || "",
  activeTrackingToken: localStorage.getItem("fl_tracking_token") || "",
  latestConfirmedOrder: null,
  pollTimer: null,
};

localStorage.setItem("fl_chat_session", state.sessionId);

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function fmtMoney(amount) {
  const sym = state.settings.currency_symbol || "₦";
  return `${sym}${Number(amount || 0).toLocaleString()}`;
}

async function fetchStorefront() {
  try {
    const res = await fetch("/api/storefront");
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const data = await res.json();
    state.settings = data.settings || {};
    state.categories = data.categories || [];
    state.products = data.products || [];

    document.getElementById("brandName").textContent = state.settings.business_name || "ABUNDANT PLEASURE";
    document.getElementById("brandTagline").textContent = state.settings.tagline || "";
    document.getElementById("deliveryNote").textContent = state.settings.delivery_note || "";

    renderCategories();
    renderProducts();
    renderCart();
  } catch (err) {
    document.getElementById("productGrid").innerHTML =
      `<div class="panel-card" style="grid-column:1/-1;text-align:center;color:var(--berry);">Could not load product menu (${escapeHtml(err.message)}). Please refresh.</div>`;
  }
}

function renderCategories() {
  const container = document.getElementById("categoryPills");
  const pills = [
    `<button class="pill ${state.selectedCategoryId === "all" ? "active" : ""}" data-cat="all">All Categories</button>`,
    ...state.categories.map(
      (c) =>
        `<button class="pill ${state.selectedCategoryId === String(c.id) ? "active" : ""}" data-cat="${c.id}">${escapeHtml(c.name)}</button>`
    ),
  ];
  container.innerHTML = pills.join("");
  container.querySelectorAll(".pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.selectedCategoryId = btn.dataset.cat;
      renderCategories();
      renderProducts();
    });
  });
}

function renderProducts() {
  const grid = document.getElementById("productGrid");
  const q = state.searchQuery.toLowerCase();
  const filtered = state.products.filter((p) => {
    const matchCat = state.selectedCategoryId === "all" || String(p.category_id) === state.selectedCategoryId;
    const matchQ =
      !q ||
      p.name.toLowerCase().includes(q) ||
      p.sku.toLowerCase().includes(q) ||
      p.category_name.toLowerCase().includes(q) ||
      p.unit.toLowerCase().includes(q);
    return matchCat && matchQ;
  });

  if (!filtered.length) {
    grid.innerHTML = `<div class="panel-card" style="grid-column:1/-1;text-align:center;color:var(--muted);">No wholesale products match your filter.</div>`;
    return;
  }

  grid.innerHTML = filtered
    .map((p) => {
      const stockClass =
        p.quantity_available === 0 ? "stock-out" : p.quantity_available <= 10 ? "stock-low" : "stock-ok";
      const stockLabel =
        p.quantity_available === 0
          ? "Out of Stock"
          : `${p.quantity_available} pcs available`;
      const disabled = p.quantity_available < 1 ? "disabled" : "";
      const imgSrc = p.image_url || "/images/default-icecream.svg";
      const upb = p.units_per_bag || 1;
      const bagPrice = Number(p.price) * upb;
      return `
        <article class="product-card">
          <div>
            <img class="product-img" src="${escapeHtml(imgSrc)}" alt="${escapeHtml(p.name)}" />
            <div class="product-top">
              <span class="cat-tag">${escapeHtml(p.category_name)}</span>
              ${p.badge ? `<span class="badge-tag">${escapeHtml(p.badge)}</span>` : ""}
            </div>
            <h3 class="product-title">${escapeHtml(p.name)}</h3>
            <div class="product-sku">Code: ${escapeHtml(p.sku)} · ${upb} pcs / bag · Min: 1</div>
            <p class="product-desc">${escapeHtml(p.description)}</p>
          </div>
          <div>
            <div class="stock-row">
              <span>Available Stock</span>
              <span class="${stockClass}">${stockLabel}</span>
            </div>
            <div class="form-group" style="margin-top:8px;margin-bottom:6px;">
              <select id="mode-${p.id}" onchange="updateCardPrice(${p.id})" ${disabled}>
                <option value="piece">Pieces (1 ${escapeHtml(p.unit)}) — ${fmtMoney(p.price)}</option>
                ${upb > 1 ? `<option value="bag">Bag / Carton (${upb} pcs) — ${fmtMoney(bagPrice)}</option>` : ""}
              </select>
            </div>
            <div class="price-row">
              <span class="price" id="price-display-${p.id}">${fmtMoney(p.price)}</span>
              <span class="unit" id="unit-display-${p.id}">per piece (${escapeHtml(p.unit)})</span>
            </div>
            <div class="add-row" style="margin-top:10px;">
              <input id="qty-${p.id}" class="qty-input" type="number" min="1" max="${p.quantity_available}" value="1" ${disabled} />
              <button class="btn btn-primary" style="flex:1;" onclick="addToCart(${p.id})" ${disabled}>
                ${disabled ? "Unavailable" : "Add to Cart"}
              </button>
            </div>
          </div>
        </article>
      `;
    })
    .join("");
}

window.updateCardPrice = function (productId) {
  const prod = state.products.find((p) => p.id === productId);
  if (!prod) return;
  const mode = document.getElementById(`mode-${productId}`)?.value || "piece";
  const upb = prod.units_per_bag || 1;
  const priceEl = document.getElementById(`price-display-${productId}`);
  const unitEl = document.getElementById(`unit-display-${productId}`);
  if (mode === "bag") {
    priceEl.textContent = fmtMoney(Number(prod.price) * upb);
    unitEl.textContent = `per bag (${upb} pcs)`;
  } else {
    priceEl.textContent = fmtMoney(prod.price);
    unitEl.textContent = `per piece (${prod.unit})`;
  }
};

function saveCart() {
  localStorage.setItem("fl_cart", JSON.stringify(state.cart));
}

function cartPiecesForProduct(productId) {
  return state.cart
    .filter((i) => i.product_id === productId)
    .reduce((sum, i) => sum + i.quantity * (i.units_per_pack || 1), 0);
}

window.addToCart = function (productId) {
  const prod = state.products.find((p) => p.id === productId);
  if (!prod) return;
  const mode = document.getElementById(`mode-${productId}`)?.value || "piece";
  const upb = prod.units_per_bag || 1;
  const unitsPerPack = mode === "bag" ? upb : 1;
  const input = document.getElementById(`qty-${productId}`);
  const qty = Math.max(1, parseInt(input?.value || "1", 10));
  const neededPieces = qty * unitsPerPack;
  const alreadyInCart = cartPiecesForProduct(productId);

  if (alreadyInCart + neededPieces > prod.quantity_available) {
    alert(`Only ${prod.quantity_available} pieces available for ${prod.name}.`);
    return;
  }

  const unitPrice = Number((Number(prod.price) * unitsPerPack).toFixed(2));
  const packLabel = mode === "bag" ? `Bag (${upb} pcs)` : `Piece (${prod.unit})`;

  const existing = state.cart.find((i) => i.product_id === productId && (i.pack_mode || "piece") === mode);
  if (existing) {
    existing.quantity += qty;
  } else {
    state.cart.push({
      product_id: prod.id,
      name: prod.name,
      unit: prod.unit,
      pack_mode: mode,
      pack_label: packLabel,
      units_per_pack: unitsPerPack,
      price: unitPrice,
      quantity: qty,
    });
  }
  saveCart();
  renderCart();
  openDrawer();
};

window.updateCartQty = function (productId, packMode, delta) {
  const item = state.cart.find((i) => i.product_id === productId && (i.pack_mode || "piece") === packMode);
  const prod = state.products.find((p) => p.id === productId);
  if (!item) return;
  const next = item.quantity + delta;
  if (next < 1) {
    state.cart = state.cart.filter((i) => !(i.product_id === productId && (i.pack_mode || "piece") === packMode));
  } else {
    const deltaPieces = delta * (item.units_per_pack || 1);
    if (prod && delta > 0 && cartPiecesForProduct(productId) + deltaPieces > prod.quantity_available) {
      alert(`Only ${prod.quantity_available} pieces available in stock.`);
      return;
    }
    item.quantity = next;
  }
  saveCart();
  renderCart();
};

function renderCart() {
  const totalCount = state.cart.reduce((s, i) => s + i.quantity, 0);
  document.getElementById("cartCount").textContent = String(totalCount);

  const container = document.getElementById("cartItems");
  if (!state.cart.length) {
    container.innerHTML = `<p style="color:var(--muted);font-size:0.9rem;">Your agent cart is empty.</p>`;
    document.getElementById("cartTotal").textContent = fmtMoney(0);
    return;
  }

  let total = 0;
  container.innerHTML = state.cart
    .map((item) => {
      const mode = item.pack_mode || "piece";
      const label = item.pack_label || item.unit;
      const sub = item.price * item.quantity;
      total += sub;
      return `
        <div class="cart-item">
          <div>
            <strong style="font-size:0.92rem;">${escapeHtml(item.name)}</strong>
            <div style="font-size:0.78rem;color:var(--muted);">${fmtMoney(item.price)} / ${escapeHtml(label)}</div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;">
            <button class="btn btn-light btn-sm" onclick="updateCartQty(${item.product_id}, '${escapeHtml(mode)}', -1)">-</button>
            <strong>${item.quantity}</strong>
            <button class="btn btn-light btn-sm" onclick="updateCartQty(${item.product_id}, '${escapeHtml(mode)}', 1)">+</button>
          </div>
        </div>
      `;
    })
    .join("");
  document.getElementById("cartTotal").textContent = fmtMoney(total);
}

function openDrawer() {
  document.getElementById("cartDrawerBackdrop").classList.add("open");
}

function closeDrawer() {
  document.getElementById("cartDrawerBackdrop").classList.remove("open");
}

function showPaymentView(orderCode, totalAmount, bank) {
  state.activeOrderCode = orderCode;
  localStorage.setItem("fl_active_order", orderCode);
  document.getElementById("cartView").style.display = "none";
  document.getElementById("paymentView").style.display = "block";
  document.getElementById("drawerTitle").textContent = "Direct Bank Transfer";

  document.getElementById("payOrderCode").textContent = orderCode;
  document.getElementById("payBankName").textContent = bank.bank_name || "Not set — ask Admin in Live Chat";
  document.getElementById("payAccountName").textContent = bank.account_name || "—";
  document.getElementById("payAccountNumber").textContent = bank.account_number || "—";
  document.getElementById("payAmount").textContent = fmtMoney(totalAmount);
  document.getElementById("confirmedBanner").style.display = "none";
  document.getElementById("transferConfirmBox").style.display = "block";
  startOrderPolling(orderCode);
}

function downloadReceiptPdf(order) {
  if (!order) return;
  const meta = order.receipt_meta || {};
  const sym = meta.currency_symbol || state.settings.currency_symbol || "₦";
  const biz = meta.business_name || state.settings.business_name || "ABUNDANT PLEASURE";
  const rowsHtml = (order.items || [])
    .map(
      (i) => `
      <tr>
        <td>${escapeHtml(i.name)}</td>
        <td>${escapeHtml(i.pack_label || i.unit || "")}</td>
        <td>${i.quantity}</td>
        <td>${sym}${Number(i.price || 0).toLocaleString()}</td>
        <td><strong>${sym}${Number(i.line_total || 0).toLocaleString()}</strong></td>
      </tr>`
    )
    .join("");

  const w = window.open("", "_blank");
  if (!w) {
    alert("Please allow pop-ups to download your PDF receipt.");
    return;
  }
  w.document.write(`<!DOCTYPE html><html><head><title>Receipt ${escapeHtml(order.order_code)}</title>
    <style>
      body{font-family:Segoe UI,Arial,sans-serif;padding:32px;color:#0f2544;max-width:760px;margin:0 auto;}
      .hdr{display:flex;justify-content:space-between;align-items:center;border-bottom:2px solid #0f2544;padding-bottom:14px;margin-bottom:18px;}
      .badge{background:#d1fae5;color:#065f46;padding:5px 12px;border-radius:999px;font-weight:700;font-size:12px;}
      .meta{display:grid;grid-template-columns:1fr 1fr;gap:8px;font-size:13px;margin-bottom:18px;background:#f8fafc;padding:14px;border-radius:10px;}
      table{width:100%;border-collapse:collapse;font-size:13px;margin-bottom:16px;}
      th,td{border:1px solid #cbd5e1;padding:8px 10px;text-align:left;}
      th{background:#f1f5f9;}
      .total{font-size:18px;font-weight:800;text-align:right;margin-top:8px;}
      .foot{margin-top:24px;font-size:11px;color:#64748b;border-top:1px solid #e2e8f0;padding-top:10px;}
    </style></head><body>
    <div class="hdr">
      <div>
        <h1 style="margin:0;font-size:20px;">${escapeHtml(biz)}</h1>
        <div style="font-size:12px;color:#64748b;">Official Wholesale Payment Receipt</div>
      </div>
      <span class="badge">PAYMENT CONFIRMED</span>
    </div>
    <div class="meta">
      <div><strong>Order Code:</strong> ${escapeHtml(order.order_code)}</div>
      <div><strong>Confirmed At:</strong> ${escapeHtml(order.confirmed_at || order.created_at || "")}</div>
      <div><strong>Agent / Business:</strong> ${escapeHtml(order.business_name)}</div>
      <div><strong>Transfer Ref:</strong> ${escapeHtml(order.payment_reference || "Bank Transfer")}</div>
      <div><strong>Bank:</strong> ${escapeHtml(meta.bank_name || "")} (${escapeHtml(meta.account_name || "")})</div>
      <div><strong>Fulfillment:</strong> ${escapeHtml((order.order_status || "").toUpperCase())}</div>
    </div>
    <table>
      <thead><tr><th>Product</th><th>Pack</th><th>Qty</th><th>Unit Price</th><th>Line Total</th></tr></thead>
      <tbody>${rowsHtml}</tbody>
    </table>
    <div class="total">TOTAL PAID: ${sym}${Number(order.total_amount || 0).toLocaleString()}</div>
    <div class="foot">
      Independent Registered Distributor Portal — Contact: ${escapeHtml(meta.contact_phone || "")}. Keep this receipt for your records.
    </div>
    <script>window.onload=function(){window.print();};</script>
    </body></html>`);
  w.document.close();
}

function startOrderPolling(orderCode) {
  if (state.pollTimer) clearInterval(state.pollTimer);
  const check = async () => {
    if (!orderCode || document.hidden) return;
    try {
      const res = await fetch(
        `/api/orders/status?order_code=${encodeURIComponent(orderCode)}&tracking_token=${encodeURIComponent(state.activeTrackingToken)}`
      );
      if (!res.ok) return;
      const { order } = await res.json();
      const pill = document.getElementById("payStatusPill");
      pill.className = `status-pill status-${order.payment_status}`;
      pill.textContent = order.payment_status.replaceAll("_", " ");
      if (order.payment_status === "confirmed") {
        state.latestConfirmedOrder = order;
        document.getElementById("confirmedBanner").style.display = "block";
        document.getElementById("transferConfirmBox").style.display = "none";
        loadChat();
        clearInterval(state.pollTimer);
      }
    } catch {
      // ignore transient errors
    }
  };
  check();
  state.pollTimer = setInterval(check, 8000);
}

// Chat Logic
async function loadChat() {
  const res = await fetch(`/api/chat?session_id=${encodeURIComponent(state.sessionId)}`);
  const data = await res.json();
  const box = document.getElementById("chatMessages");
  const msgs = data.messages || [];

  if (!msgs.length) {
    box.innerHTML = `
      <div class="msg msg-ai">
        <div class="msg-meta">Abundant Pleasure AI</div>
        Welcome to ABUNDANT PLEASURE! Ask about FanMilk wholesale stock, direct bank transfer details, or your order confirmation status.
      </div>`;
    return;
  }

  box.innerHTML = msgs
    .map(
      (m) => `
      <div class="msg msg-${escapeHtml(m.sender)}">
        <div class="msg-meta">${escapeHtml(m.sender_name)}</div>
        ${escapeHtml(m.message)}
      </div>`
    )
    .join("");
  box.scrollTop = box.scrollHeight;
}

// Event Listeners
document.getElementById("openCartBtn").addEventListener("click", openDrawer);
document.getElementById("closeCartBtn").addEventListener("click", closeDrawer);

document.getElementById("searchInput").addEventListener("input", (e) => {
  state.searchQuery = e.target.value;
  renderProducts();
});

document.getElementById("checkoutForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.cart.length) {
    alert("Please add at least one product to your cart.");
    return;
  }

  const payload = {
    business_name: document.getElementById("businessName").value.trim(),
    email: document.getElementById("customerEmail").value.trim(),
    phone: document.getElementById("customerPhone").value.trim(),
    location: document.getElementById("customerLocation").value.trim(),
    save_as_regular: document.getElementById("saveRegular").checked,
    session_id: state.sessionId,
    idempotency_key: `ord-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`,
    items: state.cart.map((i) => ({
      product_id: i.product_id,
      quantity: i.quantity,
      pack_mode: i.pack_mode || "piece",
    })),
  };

  const res = await fetch("/api/orders", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    alert(data.error || "Could not place order.");
    return;
  }

  state.activeTrackingToken = data.tracking_token || "";
  localStorage.setItem("fl_tracking_token", state.activeTrackingToken);
  showPaymentView(data.order_code, data.total_amount, data.bank_details);
  loadChat();
});

document.getElementById("markTransferredBtn").addEventListener("click", async () => {
  const ref = document.getElementById("transferRef").value.trim();
  const res = await fetch("/api/orders/mark-transferred", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      order_code: state.activeOrderCode,
      tracking_token: state.activeTrackingToken,
      payment_reference: ref,
      session_id: state.sessionId,
    }),
  });
  if (res.ok) {
    // Once money is sent, reduce/clear the cart and refresh available stock
    state.cart = [];
    saveCart();
    renderCart();
    fetchStorefront();

    const pill = document.getElementById("payStatusPill");
    pill.className = "status-pill status-transfer_sent";
    pill.textContent = "transfer sent";
    loadChat();
    document.getElementById("chatPanel").classList.add("open");
  } else {
    const err = await res.json();
    alert(err.error || "Could not submit transfer notice.");
  }
});

document.getElementById("newOrderBtn").addEventListener("click", () => {
  document.getElementById("paymentView").style.display = "none";
  document.getElementById("cartView").style.display = "block";
  document.getElementById("drawerTitle").textContent = "Wholesale Order Cart";
});

document.getElementById("trackOrderBtn").addEventListener("click", async () => {
  const code = document.getElementById("trackOrderInput").value.trim().toUpperCase();
  const email = document.getElementById("trackEmailInput").value.trim().toLowerCase();
  const out = document.getElementById("trackOrderResult");
  if (!code || !email) {
    out.style.display = "block";
    out.innerHTML = `<span style="color:var(--berry);font-size:0.88rem;">Please enter both your Order Code and registered Agent Email.</span>`;
    return;
  }
  const res = await fetch(`/api/orders/status?order_code=${encodeURIComponent(code)}&email=${encodeURIComponent(email)}`);
  if (!res.ok) {
    out.style.display = "block";
    out.innerHTML = `<span style="color:var(--berry);font-size:0.88rem;">Order ${escapeHtml(code)} not found or email does not match.</span>`;
    return;
  }
  const { order } = await res.json();
  state.latestConfirmedOrder = order.payment_status === "confirmed" ? order : state.latestConfirmedOrder;
  out.style.display = "block";
  out.innerHTML = `
    <div style="background:#f8fafc;padding:12px;border-radius:10px;display:flex;flex-wrap:wrap;gap:12px;justify-content:space-between;align-items:center;">
      <div>
        <strong>${escapeHtml(order.order_code)}</strong> — ${escapeHtml(order.business_name)} (${fmtMoney(order.total_amount)})
      </div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
        <span class="status-pill status-${escapeHtml(order.payment_status)}">Payment: ${escapeHtml(order.payment_status.replaceAll("_", " "))}</span>
        <span class="status-pill status-${escapeHtml(order.order_status)}">Order: ${escapeHtml(order.order_status)}</span>
        ${
          order.payment_status === "confirmed"
            ? `<button id="trackDownloadReceiptBtn" type="button" class="btn btn-navy btn-sm">Download Receipt (PDF)</button>`
            : ""
        }
      </div>
    </div>
  `;
  if (order.payment_status === "confirmed") {
    document.getElementById("trackDownloadReceiptBtn")?.addEventListener("click", () => downloadReceiptPdf(order));
  }
});

document.getElementById("downloadReceiptBtn")?.addEventListener("click", () => {
  if (state.latestConfirmedOrder) {
    downloadReceiptPdf(state.latestConfirmedOrder);
  }
});

document.getElementById("chatFab").addEventListener("click", () => {
  document.getElementById("chatPanel").classList.toggle("open");
  loadChat();
});
document.getElementById("navSupportBtn")?.addEventListener("click", () => {
  document.getElementById("chatPanel").classList.add("open");
  loadChat();
});
document.getElementById("closeChatBtn").addEventListener("click", () => {
  document.getElementById("chatPanel").classList.remove("open");
});

document.getElementById("chatForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = document.getElementById("chatInput");
  const msg = input.value.trim();
  if (!msg) return;
  input.value = "";
  const senderName = document.getElementById("businessName").value.trim() || "Mall / Supermarket Buyer";
  await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      session_id: state.sessionId,
      order_code: state.activeOrderCode,
      sender_name: senderName,
      message: msg,
    }),
  });
  await loadChat();
});

// Poll chat periodically so admin replies appear live
setInterval(() => {
  if (document.getElementById("chatPanel").classList.contains("open")) {
    loadChat();
  }
}, 4000);

fetchStorefront();
loadChat();
