// Parking Map & Admin Layout Editor Client
// Uses the same JWT localStorage keys as /static/app.js so auth stays seamless across pages.

const TOKEN_KEY = "anpr_token";
const USER_KEY = "anpr_user";
const POLL_INTERVAL_MS = 5000;

const BIKE_SVG = `
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
    <circle cx="6" cy="17" r="3"></circle>
    <circle cx="18" cy="17" r="3"></circle>
    <path d="M6 17l4-7h5l3 7M9 10h3l2-3h3"></path>
</svg>`;

const CAR_SVG = `
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
    <path d="M5 17h14M6 17l1-6h10l1 6M8 11l1.5-4h5L16 11"></path>
    <circle cx="8" cy="17" r="1.5"></circle>
    <circle cx="16" cy="17" r="1.5"></circle>
</svg>`;

const state = {
    token: localStorage.getItem(TOKEN_KEY),
    user: JSON.parse(localStorage.getItem(USER_KEY) || "null"),
    mode: "VIEW", // "VIEW" | "EDIT"
    layout: { grid_rows: 4, grid_cols: 8 },
    slots: [], // Live slots fetched from GET /api/parking/slots
    editorGrid: new Map(), // key "r:c" -> { label, row, col, slot_type, is_active }
    brush: "CYCLE", // "CYCLE" | "TWO_WHEELER" | "FOUR_WHEELER" | "EMPTY"
    isPainting: false,
    pollTimer: null,
    selectedSlot: null,
};

// -------------------- Helpers --------------------
function escapeHtml(value) {
    if (value === null || value === undefined) return "";
    return String(value)
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#39;");
}

function rowToLetters(rowIndex) {
    // 0 -> A, 25 -> Z, 26 -> AA, etc.
    let n = rowIndex;
    let letters = "";
    while (n >= 0) {
        letters = String.fromCharCode((n % 26) + 65) + letters;
        n = Math.floor(n / 26) - 1;
    }
    return letters;
}

function coordKey(row, col) {
    return `${row}:${col}`;
}

function formatDuration(minutes) {
    const total = Math.max(0, Number(minutes) || 0);
    const hrs = Math.floor(total / 60);
    const mins = total % 60;
    if (hrs === 0) return `${mins} min`;
    return `${hrs} hr ${mins} min`;
}

function formatDateTime(isoString) {
    if (!isoString) return "-";
    const dt = new Date(isoString);
    if (Number.isNaN(dt.getTime())) return escapeHtml(isoString);
    return dt.toLocaleString("en-IN", {
        day: "2-digit",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
    });
}

function showToast(message, variant = "info") {
    const container = document.getElementById("mapToastContainer");
    if (!container) return;
    const toast = document.createElement("div");
    toast.className = `toast ${variant === "success" ? "toast-success" : variant === "danger" ? "toast-danger" : ""}`;
    toast.textContent = message;
    container.appendChild(toast);
    setTimeout(() => toast.remove(), 3600);
}

async function apiFetch(url, options = {}) {
    const headers = new Headers(options.headers || {});
    if (state.token) {
        headers.set("Authorization", `Bearer ${state.token}`);
    }
    if (options.body && !headers.has("Content-Type")) {
        headers.set("Content-Type", "application/json");
    }

    const response = await fetch(url, { ...options, headers });
    if (response.status === 401) {
        localStorage.removeItem(TOKEN_KEY);
        localStorage.removeItem(USER_KEY);
        window.location.href = "/";
        throw new Error("Session expired. Please sign in again.");
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        const err = new Error(
            typeof data.detail === "string"
                ? data.detail
                : data.detail?.message || `Request failed (${response.status})`
        );
        err.status = response.status;
        err.detail = data.detail;
        throw err;
    }
    return data;
}

// -------------------- Data Fetching & Polling --------------------
async function loadMapData() {
    try {
        const [layout, slots, summary] = await Promise.all([
            apiFetch("/api/parking/layout"),
            apiFetch("/api/parking/slots"),
            apiFetch("/api/parking/summary"),
        ]);

        state.layout = layout;
        state.slots = slots;

        renderSummary(summary);
        if (state.mode === "VIEW") {
            renderLiveGrid();
        }
        document.getElementById("mapLastUpdated").textContent =
            `Updated ${new Date().toLocaleTimeString("en-IN")}`;
    } catch (err) {
        showToast(err.message, "danger");
    }
}

function startPolling() {
    stopPolling();
    state.pollTimer = setInterval(() => {
        if (state.mode === "VIEW" && state.token) {
            loadMapData();
        }
    }, POLL_INTERVAL_MS);
}

function stopPolling() {
    if (state.pollTimer) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
    }
}

// -------------------- Rendering --------------------
function renderSummary(summary) {
    document.getElementById("twTotal").textContent = summary.two_wheeler.total;
    document.getElementById("twAvailable").textContent = summary.two_wheeler.available;
    document.getElementById("twOccupied").textContent = summary.two_wheeler.occupied;

    document.getElementById("fwTotal").textContent = summary.four_wheeler.total;
    document.getElementById("fwAvailable").textContent = summary.four_wheeler.available;
    document.getElementById("fwOccupied").textContent = summary.four_wheeler.occupied;

    document.getElementById("allTotal").textContent = summary.total_active;
    document.getElementById("allAvailable").textContent = summary.total_available;
    document.getElementById("allOccupied").textContent = summary.total_occupied;

    document.getElementById("gridDimBadge").textContent =
        `${summary.grid_rows} × ${summary.grid_cols}`;
}

function renderLiveGrid() {
    const gridEl = document.getElementById("parkingGrid");
    const emptyNotice = document.getElementById("emptyMapNotice");
    const rows = state.layout.grid_rows || 4;
    const cols = state.layout.grid_cols || 8;

    gridEl.style.gridTemplateColumns = `repeat(${cols}, minmax(96px, 1fr))`;

    const slotByCoord = new Map();
    for (const slot of state.slots) {
        if (slot.is_active) {
            slotByCoord.set(coordKey(slot.row, slot.col), slot);
        }
    }

    emptyNotice.classList.toggle("hidden", slotByCoord.size > 0);

    const cellsHtml = [];
    for (let r = 0; r < rows; r += 1) {
        for (let c = 0; c < cols; c += 1) {
            const slot = slotByCoord.get(coordKey(r, c));
            if (!slot) {
                cellsHtml.push(`<div class="slot-cell slot-empty">${rowToLetters(r)}${c + 1}</div>`);
                continue;
            }
            const isOccupied = slot.status === "OCCUPIED";
            const statusClass = isOccupied ? "slot-occupied" : "slot-available";
            const typeClass = slot.slot_type === "TWO_WHEELER" ? "slot-type-2w" : "slot-type-4w";
            const iconSvg = slot.slot_type === "TWO_WHEELER" ? BIKE_SVG : CAR_SVG;
            const subText = isOccupied && slot.occupant
                ? escapeHtml(slot.occupant.plate_number)
                : "FREE";

            cellsHtml.push(`
                <div class="slot-cell slot-active ${statusClass} ${typeClass}"
                     data-slot-id="${slot.id}"
                     role="button"
                     tabindex="0"
                     title="${escapeHtml(slot.label)} — ${slot.slot_type} — ${slot.status}">
                    <span class="slot-icon">${iconSvg}</span>
                    <span class="slot-label">${escapeHtml(slot.label)}</span>
                    <span class="slot-sub">${subText}</span>
                </div>
            `);
        }
    }

    gridEl.innerHTML = cellsHtml.join("");
    gridEl.querySelectorAll("[data-slot-id]").forEach((el) => {
        el.addEventListener("click", () => {
            const id = Number(el.dataset.slotId);
            const slot = state.slots.find((s) => s.id === id);
            if (slot) handleSlotClick(slot);
        });
    });
}

// -------------------- Map Editor (Admin Only) --------------------
function enterEditMode() {
    state.mode = "EDIT";
    document.getElementById("modeViewBtn").classList.replace("btn-primary", "btn-outline");
    document.getElementById("modeEditBtn").classList.replace("btn-outline", "btn-primary");
    document.getElementById("editorToolbar").classList.remove("hidden");
    document.getElementById("mapPollingIndicator").classList.add("hidden");
    document.getElementById("editorMessage").classList.add("hidden");

    // Copy current active slots into editorGrid draft map.
    state.editorGrid = new Map();
    for (const slot of state.slots) {
        if (slot.is_active) {
            state.editorGrid.set(coordKey(slot.row, slot.col), {
                label: slot.label,
                row: slot.row,
                col: slot.col,
                slot_type: slot.slot_type,
                is_active: true,
                status: slot.status,
            });
        }
    }

    document.getElementById("gridRowsInput").value = state.layout.grid_rows;
    document.getElementById("gridColsInput").value = state.layout.grid_cols;
    renderEditorGrid();
}

function exitEditMode() {
    state.mode = "VIEW";
    document.getElementById("modeViewBtn").classList.replace("btn-outline", "btn-primary");
    document.getElementById("modeEditBtn").classList.replace("btn-primary", "btn-outline");
    document.getElementById("editorToolbar").classList.add("hidden");
    document.getElementById("mapPollingIndicator").classList.remove("hidden");
    loadMapData();
}

function renderEditorGrid() {
    const gridEl = document.getElementById("parkingGrid");
    document.getElementById("emptyMapNotice").classList.add("hidden");
    const rows = state.layout.grid_rows;
    const cols = state.layout.grid_cols;
    gridEl.style.gridTemplateColumns = `repeat(${cols}, minmax(96px, 1fr))`;

    const cellsHtml = [];
    for (let r = 0; r < rows; r += 1) {
        for (let c = 0; c < cols; c += 1) {
            const draft = state.editorGrid.get(coordKey(r, c));
            if (!draft) {
                cellsHtml.push(`
                    <div class="slot-cell slot-empty editing" data-row="${r}" data-col="${c}">
                        <span>Empty</span>
                        <span class="small-text">${rowToLetters(r)}${c + 1}</span>
                    </div>
                `);
                continue;
            }
            const isOccupied = draft.status === "OCCUPIED";
            const statusClass = isOccupied ? "slot-occupied" : "slot-available";
            const typeClass = draft.slot_type === "TWO_WHEELER" ? "slot-type-2w" : "slot-type-4w";
            const iconSvg = draft.slot_type === "TWO_WHEELER" ? BIKE_SVG : CAR_SVG;
            cellsHtml.push(`
                <div class="slot-cell slot-active editing ${statusClass} ${typeClass}" data-row="${r}" data-col="${c}">
                    <span class="slot-icon">${iconSvg}</span>
                    <span class="slot-label">${escapeHtml(draft.label)}</span>
                    <span class="slot-sub">${draft.slot_type === "TWO_WHEELER" ? "2W" : "4W"}${isOccupied ? " • OCC" : ""}</span>
                </div>
            `);
        }
    }
    gridEl.innerHTML = cellsHtml.join("");

    // Support click-to-cycle and click-and-drag painting.
    gridEl.querySelectorAll(".editing").forEach((cell) => {
        cell.addEventListener("mousedown", (e) => {
            e.preventDefault();
            state.isPainting = true;
            applyBrushToCell(Number(cell.dataset.row), Number(cell.dataset.col));
        });
        cell.addEventListener("mouseenter", () => {
            if (state.isPainting && state.brush !== "CYCLE") {
                applyBrushToCell(Number(cell.dataset.row), Number(cell.dataset.col));
            }
        });
    });
}

function applyBrushToCell(row, col) {
    const key = coordKey(row, col);
    const current = state.editorGrid.get(key);
    const defaultLabel = `${rowToLetters(row)}${col + 1}`;

    if (state.brush === "CYCLE") {
        if (!current) {
            state.editorGrid.set(key, {
                label: defaultLabel,
                row,
                col,
                slot_type: "TWO_WHEELER",
                is_active: true,
                status: "AVAILABLE",
            });
        } else if (current.slot_type === "TWO_WHEELER") {
            current.slot_type = "FOUR_WHEELER";
        } else {
            state.editorGrid.delete(key);
        }
    } else if (state.brush === "TWO_WHEELER" || state.brush === "FOUR_WHEELER") {
        if (current) {
            current.slot_type = state.brush;
            current.is_active = true;
        } else {
            state.editorGrid.set(key, {
                label: defaultLabel,
                row,
                col,
                slot_type: state.brush,
                is_active: true,
                status: "AVAILABLE",
            });
        }
    } else if (state.brush === "EMPTY") {
        state.editorGrid.delete(key);
    }

    renderEditorGrid();
}

function applyGridSize() {
    const rows = Number(document.getElementById("gridRowsInput").value);
    const cols = Number(document.getElementById("gridColsInput").value);
    const msgEl = document.getElementById("editorMessage");
    msgEl.classList.add("hidden");

    if (!Number.isInteger(rows) || rows < 1 || rows > 30 || !Number.isInteger(cols) || cols < 1 || cols > 30) {
        msgEl.textContent = "Grid dimensions must be whole numbers between 1 and 30.";
        msgEl.classList.remove("hidden");
        return;
    }

    // Warn if resizing cuts off any currently occupied slot.
    const occupiedOutside = [];
    for (const slot of state.editorGrid.values()) {
        if ((slot.row >= rows || slot.col >= cols) && slot.status === "OCCUPIED") {
            occupiedOutside.push(slot.label);
        }
    }
    if (occupiedOutside.length > 0) {
        msgEl.textContent =
            `Warning: occupied slot(s) ${occupiedOutside.join(", ")} fall outside ${rows}×${cols}. ` +
            "They will only be removed when you confirm on Save Layout.";
        msgEl.classList.remove("hidden");
    }

    state.layout.grid_rows = rows;
    state.layout.grid_cols = cols;
    // Remove only slots outside the new dimensions (keep all existing slots inside!).
    for (const [key, slot] of state.editorGrid.entries()) {
        if (slot.row >= rows || slot.col >= cols) {
            state.editorGrid.delete(key);
        }
    }
    renderEditorGrid();
}

function autoLabelSlots() {
    const rows = state.layout.grid_rows;
    const cols = state.layout.grid_cols;
    for (let r = 0; r < rows; r += 1) {
        let countInRow = 0;
        for (let c = 0; c < cols; c += 1) {
            const slot = state.editorGrid.get(coordKey(r, c));
            if (slot) {
                countInRow += 1;
                slot.label = `${rowToLetters(r)}${countInRow}`;
            }
        }
    }
    renderEditorGrid();
    showToast("Auto-labeled all active slots (A1, A2, B1...).", "success");
}

async function saveLayout(confirmRemoveOccupied = false) {
    const msgEl = document.getElementById("editorMessage");
    msgEl.classList.add("hidden");
    const slotsPayload = [...state.editorGrid.values()].map((s) => ({
        label: s.label,
        row: s.row,
        col: s.col,
        slot_type: s.slot_type,
        is_active: true,
    }));

    try {
        await apiFetch("/api/parking/layout", {
            method: "PUT",
            body: JSON.stringify({
                grid_rows: state.layout.grid_rows,
                grid_cols: state.layout.grid_cols,
                slots: slotsPayload,
                confirm_remove_occupied: confirmRemoveOccupied,
            }),
        });
        showToast("Parking layout saved successfully!", "success");
        exitEditMode();
    } catch (err) {
        if (err.status === 409 && !confirmRemoveOccupied) {
            const confirmed = window.confirm(`${err.message}\n\nProceed and remove those occupied slot(s)?`);
            if (confirmed) {
                await saveLayout(true);
                return;
            }
        }
        msgEl.textContent = err.message;
        msgEl.classList.remove("hidden");
    }
}

// -------------------- Live View Modals (Occupied Info & Manual Assign) --------------------
function handleSlotClick(slot) {
    state.selectedSlot = slot;
    if (slot.status === "OCCUPIED") {
        openDetailModal(slot);
    } else {
        openAssignModal(slot);
    }
}

function openDetailModal(slot) {
    const occ = slot.occupant;
    document.getElementById("detailSlotTitle").textContent =
        `Slot ${slot.label} (${slot.slot_type === "TWO_WHEELER" ? "Two-Wheeler" : "Four-Wheeler"})`;
    document.getElementById("detailSlotError").classList.add("hidden");

    const ownerText = occ && occ.is_registered
        ? `${escapeHtml(occ.owner_name || "-")} (Flat ${escapeHtml(occ.flat_number || "-")})`
        : "Unregistered Visitor";

    document.getElementById("detailSlotBody").innerHTML = occ
        ? `
            <div class="detail-kv"><span class="muted">Plate Number</span><strong class="plate-code">${escapeHtml(occ.plate_number)}</strong></div>
            <div class="detail-kv"><span class="muted">Owner / Flat</span><strong>${ownerText}</strong></div>
            <div class="detail-kv"><span class="muted">Entry Time</span><strong>${formatDateTime(occ.entry_time)}</strong></div>
            <div class="detail-kv"><span class="muted">Duration</span><strong>${formatDuration(occ.duration_minutes)}</strong></div>
        `
        : `<p class="muted">Marked occupied (no linked log record).</p>`;

    document.getElementById("slotDetailModal").classList.remove("hidden");
}

function closeDetailModal() {
    document.getElementById("slotDetailModal").classList.add("hidden");
}

async function handleFreeSlot() {
    if (!state.selectedSlot) return;
    const errEl = document.getElementById("detailSlotError");
    errEl.classList.add("hidden");
    try {
        await apiFetch(`/api/parking/slots/${state.selectedSlot.id}`, {
            method: "PATCH",
            body: JSON.stringify({ action: "FREE" }),
        });
        showToast(`Slot ${state.selectedSlot.label} is now AVAILABLE.`, "success");
        closeDetailModal();
        await loadMapData();
    } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
    }
}

function openAssignModal(slot) {
    document.getElementById("assignSlotTitle").textContent = `Assign Vehicle — Slot ${slot.label}`;
    document.getElementById("assignSlotMeta").textContent =
        `Slot type: ${slot.slot_type === "TWO_WHEELER" ? "Two-Wheeler (Bike)" : "Four-Wheeler (Car)"} · Available`;
    document.getElementById("assignPlateInput").value = "";
    document.getElementById("assignSlotError").classList.add("hidden");
    document.getElementById("assignSlotModal").classList.remove("hidden");
}

function closeAssignModal() {
    document.getElementById("assignSlotModal").classList.add("hidden");
}

async function handleAssignSubmit(event) {
    event.preventDefault();
    if (!state.selectedSlot) return;
    const plate = document.getElementById("assignPlateInput").value.trim().toUpperCase();
    const errEl = document.getElementById("assignSlotError");
    errEl.classList.add("hidden");

    try {
        await apiFetch(`/api/parking/slots/${state.selectedSlot.id}`, {
            method: "PATCH",
            body: JSON.stringify({ action: "ASSIGN", plate_number: plate }),
        });
        showToast(`Assigned ${plate} to slot ${state.selectedSlot.label}.`, "success");
        closeAssignModal();
        await loadMapData();
    } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
    }
}

// -------------------- Bootstrap --------------------
async function initMapPage() {
    window.addEventListener("mouseup", () => {
        state.isPainting = false;
    });

    if (!state.token || !state.user) {
        document.getElementById("authRequiredView").classList.remove("hidden");
        return;
    }

    try {
        const me = await apiFetch("/me");
        state.user = me;
        localStorage.setItem(USER_KEY, JSON.stringify(me));
    } catch {
        document.getElementById("authRequiredView").classList.remove("hidden");
        return;
    }

    const isAdmin = state.user.role === "admin";
    document.getElementById("mapAppShell").classList.remove("hidden");
    document.getElementById("mapUserDisplayName").textContent = state.user.name || state.user.username;
    document.getElementById("mapUserRoleBadge").textContent = state.user.role;
    document.getElementById("navVehiclesLink").classList.toggle("hidden", !isAdmin);
    document.getElementById("navUsersLink").classList.toggle("hidden", !isAdmin);
    document.getElementById("adminModeSwitch").classList.toggle("hidden", !isAdmin);

    document.getElementById("mapLogoutBtn").addEventListener("click", () => {
        localStorage.removeItem(TOKEN_KEY);
        localStorage.removeItem(USER_KEY);
        window.location.href = "/";
    });
    document.getElementById("refreshMapBtn").addEventListener("click", loadMapData);
    document.getElementById("modeViewBtn").addEventListener("click", exitEditMode);
    document.getElementById("modeEditBtn").addEventListener("click", enterEditMode);
    document.getElementById("applyGridSizeBtn").addEventListener("click", applyGridSize);
    document.getElementById("autoLabelBtn").addEventListener("click", autoLabelSlots);
    document.getElementById("saveLayoutBtn").addEventListener("click", () => saveLayout(false));

    document.querySelectorAll(".brush-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
            state.brush = btn.dataset.brush;
            document.querySelectorAll(".brush-btn").forEach((b) => b.classList.remove("active"));
            btn.classList.add("active");
        });
    });

    document.getElementById("closeDetailModalBtn").addEventListener("click", closeDetailModal);
    document.getElementById("cancelDetailModalBtn").addEventListener("click", closeDetailModal);
    document.getElementById("freeSlotBtn").addEventListener("click", handleFreeSlot);

    document.getElementById("closeAssignModalBtn").addEventListener("click", closeAssignModal);
    document.getElementById("cancelAssignModalBtn").addEventListener("click", closeAssignModal);
    document.getElementById("assignSlotForm").addEventListener("submit", handleAssignSubmit);

    await loadMapData();
    startPolling();
}

document.addEventListener("DOMContentLoaded", initMapPage);
