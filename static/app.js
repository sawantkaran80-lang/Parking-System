// Vanilla JS Dashboard Client for Society Gate ANPR

const TOKEN_KEY = "anpr_token";
const USER_KEY = "anpr_user";
const SOUND_KEY = "anpr_siren_enabled";
const REFRESH_INTERVAL_MS = 5000;

const state = {
    token: localStorage.getItem(TOKEN_KEY),
    user: JSON.parse(localStorage.getItem(USER_KEY) || "null"),
    activePage: "home",
    refreshTimer: null,
    alertsPage: 1,
    searchPage: 1,
    vehiclesCache: [],
    soundEnabled: localStorage.getItem(SOUND_KEY) !== "false",
    audioCtx: null,
    sirenStopTimer: null,
    activeOscillator: null,
    lastKnownTopLogId: null,
    alertedLogIds: new Set(),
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

function formatDateTime(isoString) {
    if (!isoString) return "-";
    const dt = new Date(isoString);
    if (Number.isNaN(dt.getTime())) return escapeHtml(isoString);
    return dt.toLocaleString("en-IN", {
        day: "2-digit",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
    });
}

function formatConfidence(conf) {
    if (conf === null || conf === undefined) return "-";
    return `${Math.round(Number(conf) * 100)}%`;
}

async function apiFetch(url, options = {}) {
    const headers = new Headers(options.headers || {});
    if (state.token) {
        headers.set("Authorization", `Bearer ${state.token}`);
    }
    if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
        headers.set("Content-Type", "application/json");
    }

    const response = await fetch(url, { ...options, headers });

    if (response.status === 401 && url !== "/login") {
        logout();
        throw new Error("Session expired. Please sign in again.");
    }

    if (response.status === 204) {
        return null;
    }

    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        const message = data.detail || `Request failed (${response.status})`;
        throw new Error(message);
    }
    return data;
}

// -------------------- Auth & Navigation --------------------
function setSession(token, user) {
    state.token = token;
    state.user = user;
    localStorage.setItem(TOKEN_KEY, token);
    localStorage.setItem(USER_KEY, JSON.stringify(user));
}

function clearSession() {
    state.token = null;
    state.user = null;
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
}

function stopAutoRefresh() {
    if (state.refreshTimer) {
        clearInterval(state.refreshTimer);
        state.refreshTimer = null;
    }
}

function startAutoRefresh() {
    stopAutoRefresh();
    state.refreshTimer = setInterval(() => {
        if (state.token && state.activePage === "home") {
            loadHomeData();
        }
    }, REFRESH_INTERVAL_MS);
}

function showLoginView() {
    stopAutoRefresh();
    document.getElementById("appShell").classList.add("hidden");
    document.getElementById("loginView").classList.remove("hidden");
    document.getElementById("loginError").classList.add("hidden");
}

function showAppShell() {
    document.getElementById("loginView").classList.add("hidden");
    document.getElementById("appShell").classList.remove("hidden");

    const isAdmin = state.user?.role === "admin";
    document.getElementById("userDisplayName").textContent = state.user?.name || state.user?.username || "";
    document.getElementById("userRoleBadge").textContent = state.user?.role || "";
    document.getElementById("navVehiclesBtn").classList.toggle("hidden", !isAdmin);

    switchPage("home");
    startAutoRefresh();
}

function logout() {
    stopSiren();
    state.lastKnownTopLogId = null;
    state.alertedLogIds.clear();
    clearSession();
    showLoginView();
}

// -------------------- Siren Sound (Web Audio API) --------------------
function updateSoundToggleUI() {
    const btn = document.getElementById("soundToggleBtn");
    if (!btn) return;
    btn.textContent = state.soundEnabled ? "Siren: ON" : "Siren: OFF";
    btn.classList.toggle("btn-danger", state.soundEnabled);
    btn.classList.toggle("btn-outline", !state.soundEnabled);
}

function unlockAudio() {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return null;
    if (!state.audioCtx) {
        state.audioCtx = new AudioCtx();
    }
    if (state.audioCtx.state === "suspended") {
        state.audioCtx.resume().catch(() => {});
    }
    return state.audioCtx;
}

function stopSiren() {
    if (state.sirenStopTimer) {
        clearTimeout(state.sirenStopTimer);
        state.sirenStopTimer = null;
    }
    if (state.activeOscillator) {
        try {
            state.activeOscillator.stop();
            state.activeOscillator.disconnect();
        } catch {
            // Already stopped
        }
        state.activeOscillator = null;
    }
}

function playSiren() {
    if (!state.soundEnabled) return;
    const ctx = unlockAudio();
    if (!ctx) return;

    stopSiren();

    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sawtooth";

    const now = ctx.currentTime;
    const cycles = 3;
    const halfStep = 0.45; // seconds per high/low sweep
    const totalDuration = cycles * 2 * halfStep;

    // Alternating high-low security siren pitch (880 Hz <-> 620 Hz)
    osc.frequency.setValueAtTime(620, now);
    for (let i = 0; i < cycles; i += 1) {
        const tStart = now + i * 2 * halfStep;
        osc.frequency.linearRampToValueAtTime(920, tStart + halfStep);
        osc.frequency.linearRampToValueAtTime(620, tStart + 2 * halfStep);
    }

    gain.gain.setValueAtTime(0.001, now);
    gain.gain.exponentialRampToValueAtTime(0.18, now + 0.05);
    gain.gain.setValueAtTime(0.18, now + totalDuration - 0.1);
    gain.gain.exponentialRampToValueAtTime(0.001, now + totalDuration);

    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + totalDuration);

    state.activeOscillator = osc;
    state.sirenStopTimer = setTimeout(() => {
        stopSiren();
    }, totalDuration * 1000 + 50);
}

function showSirenBanner(plateNumber) {
    const banner = document.getElementById("sirenBanner");
    const textEl = document.getElementById("sirenBannerText");
    if (!banner || !textEl) return;
    textEl.textContent = `Unregistered vehicle ${plateNumber || "UNKNOWN"} entered at the gate!`;
    banner.classList.remove("hidden");
}

function hideSirenBanner() {
    const banner = document.getElementById("sirenBanner");
    if (banner) banner.classList.add("hidden");
}

function triggerUnregisteredEntryAlert(plateNumber, logId) {
    if (logId !== null && logId !== undefined) {
        if (state.alertedLogIds.has(logId)) return;
        state.alertedLogIds.add(logId);
    }
    showSirenBanner(plateNumber);
    playSiren();
}

function switchPage(pageName) {
    // Prevent guards from opening the admin-only vehicles page.
    if (pageName === "vehicles" && state.user?.role !== "admin") {
        pageName = "home";
    }
    state.activePage = pageName;

    document.querySelectorAll(".page-section").forEach((section) => {
        section.classList.toggle("hidden", section.id !== `page-${pageName}`);
    });
    document.querySelectorAll(".nav-btn").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.page === pageName);
    });

    if (pageName === "home") {
        loadHomeData();
    } else if (pageName === "alerts") {
        loadAlerts();
    } else if (pageName === "vehicles") {
        loadVehicles();
    } else if (pageName === "search") {
        loadSearchLogs();
    }
}

// -------------------- Render Helpers --------------------
function renderLogRows(tbodyId, items) {
    const tbody = document.getElementById(tbodyId);
    if (!items || items.length === 0) {
        tbody.innerHTML = '<tr><td colspan="6" class="empty-cell">No vehicle logs found.</td></tr>';
        return;
    }

    tbody.innerHTML = items
        .map((log) => {
            const unregistered = !log.is_registered;
            const rowClass = unregistered ? "row-unregistered" : "";
            const ownerText = unregistered
                ? '<span class="text-red">Unregistered Visitor</span>'
                : `${escapeHtml(log.owner_name || "-")} (${escapeHtml(log.flat_number || "-")})`;
            const moveBadge =
                log.type === "ENTRY"
                    ? '<span class="badge badge-blue">ENTRY</span>'
                    : '<span class="badge badge-neutral">EXIT</span>';
            const statusBadge = unregistered
                ? '<span class="badge badge-red">Unregistered</span>'
                : '<span class="badge badge-green">Registered</span>';

            return `
                <tr class="${rowClass}">
                    <td>${formatDateTime(log.timestamp)}</td>
                    <td class="plate-code">${escapeHtml(log.detected_number)}</td>
                    <td>${ownerText}</td>
                    <td>${moveBadge}</td>
                    <td>${formatConfidence(log.confidence)}</td>
                    <td>${statusBadge}</td>
                </tr>
            `;
        })
        .join("");
}

function updateAlertBadge(openCount) {
    const badge = document.getElementById("openAlertsBadge");
    if (openCount > 0) {
        badge.textContent = String(openCount);
        badge.classList.remove("hidden");
    } else {
        badge.classList.add("hidden");
    }
}

// -------------------- Home Page --------------------
async function loadHomeData() {
    try {
        const [stats, logsData, lastPlate] = await Promise.all([
            apiFetch("/stats"),
            apiFetch("/logs?page=1&page_size=15"),
            apiFetch("/last-plate"),
        ]);

        document.getElementById("statEntries").textContent = stats.today_entries;
        document.getElementById("statExits").textContent = stats.today_exits;
        document.getElementById("statUnregistered").textContent = stats.unregistered_count;
        document.getElementById("statOpenAlerts").textContent = stats.open_alerts;
        updateAlertBadge(stats.open_alerts);

        renderLogRows("liveLogsBody", logsData.items);
        renderLastPlate(lastPlate);
        checkNewUnregisteredEntries(logsData.items);

        document.getElementById("homeLastUpdated").textContent =
            `Updated ${new Date().toLocaleTimeString("en-IN")}`;
    } catch (err) {
        console.error("Failed to refresh home data:", err);
    }
}

function checkNewUnregisteredEntries(items) {
    if (!items || items.length === 0) {
        if (state.lastKnownTopLogId === null) {
            state.lastKnownTopLogId = 0;
        }
        return;
    }

    const maxId = Math.max(...items.map((item) => item.id));

    // On initial dashboard load, record the current top log ID without blasting old alerts.
    if (state.lastKnownTopLogId === null) {
        state.lastKnownTopLogId = maxId;
        return;
    }

    const newUnregisteredEntry = items.find(
        (item) => item.id > state.lastKnownTopLogId && !item.is_registered && item.type === "ENTRY"
    );
    state.lastKnownTopLogId = Math.max(state.lastKnownTopLogId, maxId);

    if (newUnregisteredEntry) {
        triggerUnregisteredEntryAlert(newUnregisteredEntry.detected_number, newUnregisteredEntry.id);
    }
}

function renderLastPlate(info) {
    const img = document.getElementById("lastPlateImg");
    const placeholder = document.getElementById("lastPlatePlaceholder");
    const statusBadge = document.getElementById("lastPlateStatus");
    const details = document.getElementById("lastPlateDetails");

    if (!info || !info.available) {
        img.classList.add("hidden");
        placeholder.classList.remove("hidden");
        statusBadge.textContent = "Waiting";
        statusBadge.className = "badge badge-neutral";
        details.textContent = "Upload a vehicle frame or wait for gate detection.";
        return;
    }

    img.src = `${info.image_url}?t=${Date.now()}`;
    img.classList.remove("hidden");
    placeholder.classList.add("hidden");

    if (info.registered) {
        statusBadge.textContent = "Registered";
        statusBadge.className = "badge badge-green";
    } else {
        statusBadge.textContent = "Unregistered";
        statusBadge.className = "badge badge-red";
    }

    details.innerHTML = `
        <strong class="plate-code">${escapeHtml(info.plate_number || "UNKNOWN")}</strong>
        &middot; Confidence: ${formatConfidence(info.confidence)}
        &middot; ${formatDateTime(info.captured_at)}
    `;
}

async function handleDetectSubmit(event) {
    event.preventDefault();
    unlockAudio();
    const fileInput = document.getElementById("detectFileInput");
    const gateMode = document.getElementById("detectGateMode").value;
    const submitBtn = document.getElementById("detectSubmitBtn");
    const resultBox = document.getElementById("detectResultBox");

    if (!fileInput.files || fileInput.files.length === 0) return;

    const formData = new FormData();
    formData.append("file", fileInput.files[0]);

    submitBtn.disabled = true;
    submitBtn.textContent = "Scanning...";
    resultBox.classList.add("hidden");

    try {
        const res = await apiFetch(`/detect?gate_type=${encodeURIComponent(gateMode)}`, {
            method: "POST",
            body: formData,
        });

        resultBox.classList.remove("hidden", "registered", "unregistered");
        if (!res.detected) {
            resultBox.innerHTML = `<strong>No plate read:</strong> ${escapeHtml(res.message)}`;
        } else {
            resultBox.classList.add(res.registered ? "registered" : "unregistered");
            const ownerInfo = res.vehicle
                ? `${escapeHtml(res.vehicle.owner_name)} (Flat ${escapeHtml(res.vehicle.flat_number)})`
                : "UNREGISTERED — Alert triggered!";
            const logNote = res.cooldown_skipped
                ? "Cooldown active (logged within 45s)."
                : `Logged ${escapeHtml(res.log?.type || gateMode)}`;

            resultBox.innerHTML = `
                <div><strong class="plate-code">${escapeHtml(res.plate_number)}</strong>
                (${formatConfidence(res.confidence)}) &mdash; ${ownerInfo}</div>
                <div class="small-text">${logNote}</div>
            `;

            if (!res.registered && res.log && res.log.type === "ENTRY") {
                triggerUnregisteredEntryAlert(res.plate_number, res.log.id);
            }
        }

        await loadHomeData();
    } catch (err) {
        resultBox.classList.remove("hidden", "registered");
        resultBox.classList.add("unregistered");
        resultBox.textContent = err.message;
    } finally {
        submitBtn.disabled = false;
        submitBtn.textContent = "Run ANPR Detection";
    }
}

// -------------------- Alerts Page --------------------
async function loadAlerts(page = state.alertsPage) {
    state.alertsPage = page;
    const statusFilter = document.getElementById("alertsStatusFilter").value;
    const params = new URLSearchParams({ page: String(page), page_size: "15" });
    if (statusFilter) params.set("status", statusFilter);

    try {
        const data = await apiFetch(`/alerts?${params.toString()}`);
        renderAlertsTable(data.items);
        renderPagination("alertsPagination", data, loadAlerts);

        // Keep topbar alert badge accurate.
        const stats = await apiFetch("/stats");
        updateAlertBadge(stats.open_alerts);
    } catch (err) {
        document.getElementById("alertsTableBody").innerHTML =
            `<tr><td colspan="7" class="empty-cell">${escapeHtml(err.message)}</td></tr>`;
    }
}

function renderAlertsTable(items) {
    const tbody = document.getElementById("alertsTableBody");
    if (!items || items.length === 0) {
        tbody.innerHTML = '<tr><td colspan="7" class="empty-cell">No alerts found.</td></tr>';
        return;
    }

    tbody.innerHTML = items
        .map((alert) => {
            const isOpen = alert.status === "OPEN";
            const rowClass = isOpen ? "row-unregistered" : "";
            const statusClass = isOpen ? "badge-red" : "badge-green";
            const actionBtn = isOpen
                ? `<button type="button" class="btn btn-primary btn-sm" onclick="markAlertReviewed(${alert.id})">Mark Reviewed</button>`
                : '<span class="muted small-text">Reviewed</span>';

            return `
                <tr class="${rowClass}">
                    <td>${formatDateTime(alert.alert_time)}</td>
                    <td class="plate-code">${escapeHtml(alert.detected_number || "-")}</td>
                    <td><span class="badge badge-amber">${escapeHtml(alert.alert_type)}</span></td>
                    <td>${escapeHtml(alert.movement_type || "-")}</td>
                    <td>${formatConfidence(alert.confidence)}</td>
                    <td><span class="badge ${statusClass}">${escapeHtml(alert.status)}</span></td>
                    <td>${actionBtn}</td>
                </tr>
            `;
        })
        .join("");
}

window.markAlertReviewed = async function markAlertReviewed(alertId) {
    try {
        await apiFetch(`/alerts/${alertId}`, {
            method: "PATCH",
            body: JSON.stringify({ status: "REVIEWED" }),
        });
        await loadAlerts(state.alertsPage);
    } catch (err) {
        alert(err.message);
    }
};

// -------------------- Vehicles Page (Admin Only) --------------------
async function loadVehicles() {
    const search = document.getElementById("vehicleSearchInput").value.trim();
    const url = search ? `/vehicles?search=${encodeURIComponent(search)}` : "/vehicles";

    try {
        const items = await apiFetch(url);
        state.vehiclesCache = items;
        renderVehiclesTable(items);
    } catch (err) {
        document.getElementById("vehiclesTableBody").innerHTML =
            `<tr><td colspan="5" class="empty-cell">${escapeHtml(err.message)}</td></tr>`;
    }
}

function renderVehiclesTable(items) {
    const tbody = document.getElementById("vehiclesTableBody");
    if (!items || items.length === 0) {
        tbody.innerHTML = '<tr><td colspan="5" class="empty-cell">No registered vehicles found.</td></tr>';
        return;
    }

    tbody.innerHTML = items
        .map(
            (v) => `
            <tr>
                <td class="plate-code">${escapeHtml(v.reg_number)}</td>
                <td>${escapeHtml(v.owner_name)}</td>
                <td>${escapeHtml(v.flat_number)}</td>
                <td>${escapeHtml(v.contact)}</td>
                <td>
                    <button type="button" class="btn btn-outline btn-sm" onclick="openEditVehicle(${v.id})">Edit</button>
                    <button type="button" class="btn btn-danger btn-sm" onclick="deleteVehicle(${v.id}, '${escapeHtml(v.reg_number)}')">Delete</button>
                </td>
            </tr>
        `
        )
        .join("");
}

function openVehicleModal(vehicle = null) {
    document.getElementById("vehicleFormError").classList.add("hidden");
    document.getElementById("vehicleModalTitle").textContent = vehicle ? "Edit Vehicle" : "Add Vehicle";
    document.getElementById("vehicleEditId").value = vehicle ? String(vehicle.id) : "";
    document.getElementById("vehicleRegInput").value = vehicle ? vehicle.reg_number : "";
    document.getElementById("vehicleOwnerInput").value = vehicle ? vehicle.owner_name : "";
    document.getElementById("vehicleFlatInput").value = vehicle ? vehicle.flat_number : "";
    document.getElementById("vehicleContactInput").value = vehicle ? vehicle.contact : "";
    document.getElementById("vehicleModal").classList.remove("hidden");
}

function closeVehicleModal() {
    document.getElementById("vehicleModal").classList.add("hidden");
}

window.openEditVehicle = function openEditVehicle(vehicleId) {
    const vehicle = state.vehiclesCache.find((v) => v.id === vehicleId);
    if (vehicle) openVehicleModal(vehicle);
};

window.deleteVehicle = async function deleteVehicle(vehicleId, regNumber) {
    if (!confirm(`Delete registered vehicle ${regNumber}?`)) return;
    try {
        await apiFetch(`/vehicles/${vehicleId}`, { method: "DELETE" });
        await loadVehicles();
    } catch (err) {
        alert(err.message);
    }
};

async function handleVehicleSave(event) {
    event.preventDefault();
    const editId = document.getElementById("vehicleEditId").value;
    const errorEl = document.getElementById("vehicleFormError");
    errorEl.classList.add("hidden");

    const payload = {
        reg_number: document.getElementById("vehicleRegInput").value.trim().toUpperCase(),
        owner_name: document.getElementById("vehicleOwnerInput").value.trim(),
        flat_number: document.getElementById("vehicleFlatInput").value.trim(),
        contact: document.getElementById("vehicleContactInput").value.trim(),
    };

    try {
        if (editId) {
            await apiFetch(`/vehicles/${editId}`, {
                method: "PUT",
                body: JSON.stringify(payload),
            });
        } else {
            await apiFetch("/vehicles", {
                method: "POST",
                body: JSON.stringify(payload),
            });
        }
        closeVehicleModal();
        await loadVehicles();
    } catch (err) {
        errorEl.textContent = err.message;
        errorEl.classList.remove("hidden");
    }
}

// -------------------- Search Page --------------------
async function loadSearchLogs(page = state.searchPage) {
    state.searchPage = page;
    const number = document.getElementById("searchNumber").value.trim();
    const startDate = document.getElementById("searchStartDate").value;
    const endDate = document.getElementById("searchEndDate").value;
    const moveType = document.getElementById("searchType").value;

    const params = new URLSearchParams({ page: String(page), page_size: "15" });
    if (number) params.set("number", number);
    if (startDate) params.set("start_date", startDate);
    if (endDate) params.set("end_date", endDate);
    if (moveType) params.set("type", moveType);

    try {
        const data = await apiFetch(`/logs?${params.toString()}`);
        renderLogRows("searchLogsBody", data.items);
        renderPagination("searchPagination", data, loadSearchLogs);
    } catch (err) {
        document.getElementById("searchLogsBody").innerHTML =
            `<tr><td colspan="6" class="empty-cell">${escapeHtml(err.message)}</td></tr>`;
    }
}

function renderPagination(containerId, data, onPageChange) {
    const container = document.getElementById(containerId);
    const total = data.total || 0;
    const page = data.page || 1;
    const totalPages = data.total_pages || 1;

    container.innerHTML = `
        <span>Showing page ${page} of ${totalPages} (${total} total)</span>
        <div class="toolbar">
            <button type="button" class="btn btn-outline btn-sm" ${page <= 1 ? "disabled" : ""} id="${containerId}-prev">
                Previous
            </button>
            <button type="button" class="btn btn-outline btn-sm" ${page >= totalPages ? "disabled" : ""} id="${containerId}-next">
                Next
            </button>
        </div>
    `;

    const prevBtn = document.getElementById(`${containerId}-prev`);
    const nextBtn = document.getElementById(`${containerId}-next`);
    if (prevBtn) prevBtn.addEventListener("click", () => onPageChange(page - 1));
    if (nextBtn) nextBtn.addEventListener("click", () => onPageChange(page + 1));
}

// -------------------- Bootstrap & Events --------------------
async function handleLoginSubmit(event) {
    event.preventDefault();
    const username = document.getElementById("loginUsername").value.trim();
    const password = document.getElementById("loginPassword").value;
    const errorEl = document.getElementById("loginError");
    const submitBtn = document.getElementById("loginSubmitBtn");

    errorEl.classList.add("hidden");
    submitBtn.disabled = true;
    submitBtn.textContent = "Signing in...";

    try {
        const data = await apiFetch("/login", {
            method: "POST",
            body: JSON.stringify({ username, password }),
        });
        setSession(data.access_token, data.user);
        document.getElementById("loginPassword").value = "";
        showAppShell();
    } catch (err) {
        errorEl.textContent = err.message;
        errorEl.classList.remove("hidden");
    } finally {
        submitBtn.disabled = false;
        submitBtn.textContent = "Sign In";
    }
}

async function initApp() {
    updateSoundToggleUI();
    document.getElementById("soundToggleBtn").addEventListener("click", () => {
        state.soundEnabled = !state.soundEnabled;
        localStorage.setItem(SOUND_KEY, String(state.soundEnabled));
        updateSoundToggleUI();
        if (state.soundEnabled) {
            unlockAudio();
        } else {
            stopSiren();
        }
    });
    document.getElementById("dismissSirenBtn").addEventListener("click", () => {
        stopSiren();
        hideSirenBanner();
    });

    document.getElementById("loginForm").addEventListener("submit", (e) => {
        unlockAudio();
        handleLoginSubmit(e);
    });
    document.getElementById("logoutBtn").addEventListener("click", logout);

    document.querySelectorAll(".nav-btn").forEach((btn) => {
        btn.addEventListener("click", () => switchPage(btn.dataset.page));
    });

    document.getElementById("refreshHomeBtn").addEventListener("click", loadHomeData);
    document.getElementById("detectForm").addEventListener("submit", handleDetectSubmit);

    document.getElementById("alertsStatusFilter").addEventListener("change", () => loadAlerts(1));
    document.getElementById("refreshAlertsBtn").addEventListener("click", () => loadAlerts(state.alertsPage));

    document.getElementById("vehicleSearchInput").addEventListener("input", () => loadVehicles());
    document.getElementById("addVehicleBtn").addEventListener("click", () => openVehicleModal(null));
    document.getElementById("closeVehicleModalBtn").addEventListener("click", closeVehicleModal);
    document.getElementById("cancelVehicleModalBtn").addEventListener("click", closeVehicleModal);
    document.getElementById("vehicleForm").addEventListener("submit", handleVehicleSave);

    document.getElementById("searchForm").addEventListener("submit", (e) => {
        e.preventDefault();
        loadSearchLogs(1);
    });
    document.getElementById("searchResetBtn").addEventListener("click", () => {
        document.getElementById("searchForm").reset();
        loadSearchLogs(1);
    });

    if (state.token && state.user) {
        try {
            const me = await apiFetch("/me");
            setSession(state.token, me);
            showAppShell();
        } catch {
            showLoginView();
        }
    } else {
        showLoginView();
    }
}

document.addEventListener("DOMContentLoaded", initApp);
