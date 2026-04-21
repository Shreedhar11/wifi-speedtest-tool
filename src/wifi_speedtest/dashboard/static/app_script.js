/**
 * Wi-Fi Speedtest Dashboard — Client-Side Logic
 *
 * Handles:
 *  - Auto-polling /api/results every 10 seconds for live updates
 *  - Table sorting (click column headers)
 *  - AP label filtering
 *  - AP status overview badges
 *  - "Last updated" timestamp
 */

(function () {
    "use strict";

    const POLL_INTERVAL = 10_000; // 10 seconds
    let currentSort = { key: null, asc: true };
    let allResults = [];
    let apNotes = {};

    // ===== DOM references =====
    const summaryIds = {
        totalAps: document.getElementById("totalAps"),
        totalTests: document.getElementById("totalTests"),
        passRate: document.getElementById("passRate"),
        avgDownload: document.getElementById("avgDownload"),
        avgUpload: document.getElementById("avgUpload"),
        avgPing: document.getElementById("avgPing"),
        avgRssi: document.getElementById("avgRssi"),
        failCount: document.getElementById("failCount"),
    };
    const resultsBody = document.getElementById("resultsBody");
    const apFilter = document.getElementById("apFilter");
    const apGrid = document.getElementById("apGrid");
    const emptyState = document.getElementById("emptyState");
    const lastUpdatedEl = document.getElementById("lastUpdated");
    const liveBadge = document.getElementById("liveBadge");
    const surveyFilter = document.getElementById("surveyFilter");
    const deleteSurveyBtn = document.getElementById("deleteSurveyBtn");

    // ===== Polling engine =====
    async function fetchData() {
        try {
            // Read current survey from query string
            const urlParams = new URLSearchParams(window.location.search);
            const survey = urlParams.get('survey');
            let apiURL = "/api/results";
            if (survey) {
                apiURL += `?survey=${encodeURIComponent(survey)}`;
            }

            const res = await fetch(apiURL);
            if (!res.ok) return;
            const data = await res.json();

            allResults = data.results || [];
            apNotes = data.ap_notes || {};
            const summary = data.summary || {};

            updateSummaryCards(summary);
            updateAPFilter();
            updateAPGrid();
            renderTable();
            updateTimestamp();

            liveBadge.textContent = "● Live";
            liveBadge.style.color = "var(--accent-green)";
        } catch (err) {
            console.warn("Poll failed:", err);
            liveBadge.textContent = "● Offline";
            liveBadge.style.color = "var(--accent-red)";
        }
    }

    // ===== Summary cards =====
    function updateSummaryCards(s) {
        summaryIds.totalAps.textContent = s.total_aps || 0;
        summaryIds.totalTests.textContent = s.total_tests || 0;
        summaryIds.passRate.textContent = (s.pass_rate || 0) + "%";
        summaryIds.avgDownload.textContent = s.avg_download || 0;
        summaryIds.avgUpload.textContent = s.avg_upload || 0;
        summaryIds.avgPing.textContent = s.avg_ping || 0;
        summaryIds.avgRssi.textContent = s.avg_rssi || 0;
        summaryIds.failCount.textContent = (s.fail_count || 0) + (s.error_count || 0);
    }

    // ===== AP filter dropdown =====
    function updateAPFilter() {
        const aps = [...new Set(allResults.map(r => r.ap_label))].sort();
        const current = apFilter.value;

        // Rebuild only if AP list changed
        const existingOptions = [...apFilter.options].map(o => o.value).slice(1);
        if (JSON.stringify(aps) === JSON.stringify(existingOptions)) return;

        apFilter.innerHTML = '<option value="all">All APs</option>';
        aps.forEach(ap => {
            const opt = document.createElement("option");
            opt.value = ap;
            opt.textContent = ap;
            apFilter.appendChild(opt);
        });
        apFilter.value = current;
    }

    // ===== AP status overview grid =====
    function updateAPGrid() {
        const apMap = {};
        allResults.forEach(r => {
            if (!apMap[r.ap_label]) apMap[r.ap_label] = { pass: 0, fail: 0, error: 0 };
            if (r.status === "PASS") apMap[r.ap_label].pass++;
            else if (r.status === "FAIL") apMap[r.ap_label].fail++;
            else apMap[r.ap_label].error++;
        });

        apGrid.innerHTML = "";
        Object.keys(apMap).sort().forEach(ap => {
            const counts = apMap[ap];
            let cls = "ap-badge--pass";
            let icon = "✅";

            if (counts.error > 0 && counts.pass === 0 && counts.fail === 0) {
                cls = "ap-badge--error";
                icon = "⚠️";
            } else if (counts.fail > 0 && counts.pass === 0) {
                cls = "ap-badge--fail";
                icon = "❌";
            } else if (counts.fail > 0 || counts.error > 0) {
                cls = "ap-badge--mixed";
                icon = "⚡";
            }

            const badge = document.createElement("span");
            badge.className = `ap-badge ${cls}`;
            badge.textContent = `${icon} ${ap}`;
            badge.title = `PASS: ${counts.pass} | FAIL: ${counts.fail} | ERROR: ${counts.error}`;
            badge.addEventListener("click", () => {
                apFilter.value = ap;
                renderTable();
            });
            badge.style.cursor = "pointer";
            apGrid.appendChild(badge);
        });
    }

    // ===== Table rendering =====
    function renderTable() {
        const filterAP = apFilter.value;
        let data = filterAP === "all"
            ? [...allResults]
            : allResults.filter(r => r.ap_label === filterAP);

        // Sort
        if (currentSort.key) {
            data.sort((a, b) => {
                let va = a[currentSort.key];
                let vb = b[currentSort.key];
                if (va == null) va = "";
                if (vb == null) vb = "";
                if (typeof va === "number" && typeof vb === "number") {
                    return currentSort.asc ? va - vb : vb - va;
                }
                return currentSort.asc
                    ? String(va).localeCompare(String(vb))
                    : String(vb).localeCompare(String(va));
            });
        }

        if (data.length === 0) {
            resultsBody.innerHTML = "";
            return;
        }

        resultsBody.innerHTML = "";
        data.forEach(r => {
            const rssiClass = r.rssi_dbm != null
                ? (r.rssi_dbm >= -65 ? "rssi-good" : (r.rssi_dbm >= -75 ? "rssi-ok" : "rssi-bad"))
                : "";
            const dlClass = r.download_mbps != null
                ? (r.download_mbps >= 50 ? "speed-good" : (r.download_mbps >= 25 ? "speed-ok" : "speed-bad"))
                : "";
            const note = apNotes[r.ap_label] || "";

            const tr = document.createElement("tr");
            tr.className = `status-${(r.status || '').toLowerCase()}`;
            tr.setAttribute("data-ap", r.ap_label || "");

            tr.innerHTML = `
                <td>${r.ap_label || '—'}</td>
                <td>${r.ssid || '—'}</td>
                <td>${r.iteration || '—'}</td>
                <td class="${rssiClass}">${r.rssi_dbm != null ? r.rssi_dbm : '—'}</td>
                <td>${r.channel != null ? r.channel : '—'}</td>
                <td>${r.band || '—'}</td>
                <td class="${dlClass}">${r.download_mbps != null ? r.download_mbps : '—'}</td>
                <td>${r.upload_mbps != null ? r.upload_mbps : '—'}</td>
                <td>${r.ping_ms != null ? r.ping_ms : '—'}</td>
                <td class="bssid-cell">${r.bssid || '—'}</td>
                <td><span class="badge badge--${(r.status || '').toLowerCase()}">${r.status || '—'}</span></td>
                <td class="note-cell">${note}</td>
            `;
            resultsBody.appendChild(tr);
        });
    }

    // ===== Column sorting =====
    document.querySelectorAll(".results-table th[data-sort]").forEach(th => {
        th.addEventListener("click", () => {
            const key = th.dataset.sort;
            if (currentSort.key === key) {
                currentSort.asc = !currentSort.asc;
            } else {
                currentSort.key = key;
                currentSort.asc = true;
            }
            // Update sort indicator classes
            document.querySelectorAll(".results-table th").forEach(h => {
                h.classList.remove("sort-asc", "sort-desc");
            });
            th.classList.add(currentSort.asc ? "sort-asc" : "sort-desc");
            renderTable();
        });
    });

    // ===== Filter listener =====
    apFilter.addEventListener("change", renderTable);

    if (surveyFilter) {
        surveyFilter.addEventListener("change", () => {
            const val = surveyFilter.value;
            if (val === "all") {
                window.location.href = "/";
            } else {
                window.location.href = `/?survey=${encodeURIComponent(val)}`;
            }
        });

        // Show delete button only if a specific survey is selected
        if (surveyFilter.value !== "all" && deleteSurveyBtn) {
            deleteSurveyBtn.style.display = "inline-flex";
            deleteSurveyBtn.addEventListener("click", async () => {
                const survey = surveyFilter.value;
                if (!confirm(`Are you sure you want to permanently delete all results and notes for the survey '${survey}'? This cannot be undone.`)) {
                    return;
                }
                try {
                    const res = await fetch(`/api/surveys/${encodeURIComponent(survey)}`, {
                        method: "DELETE"
                    });
                    if (res.ok) {
                        window.location.href = "/";
                    } else {
                        alert("Failed to delete survey.");
                    }
                } catch (err) {
                    console.error("Delete failed:", err);
                    alert("An error occurred while deleting the survey.");
                }
            });
        }
    }

    // ===== Timestamp =====
    function updateTimestamp() {
        const now = new Date();
        lastUpdatedEl.textContent = `Updated ${now.toLocaleTimeString()}`;
    }

    // ===== Initialise =====
    // First fetch immediately, then poll
    fetchData();
    setInterval(fetchData, POLL_INTERVAL);

})();