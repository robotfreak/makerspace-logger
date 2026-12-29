/** Makerspace Logger Dashboard - v2 */
const API_BASE = '/api/v1';
let currentRechargeCardId = null;
let currentRechargeUserId = null;

async function api(method, endpoint, body) {
    const opts = { method, headers: { 'Content-Type': 'application/json' } };
    if (body) opts.body = JSON.stringify(body);
    const res = await fetch(API_BASE + endpoint, opts);
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || err.message || `HTTP ${res.status}`);
    }
    if (res.status === 204) return null;
    return res.json();
}

function esc(str) {
    const d = document.createElement('div');
    d.textContent = String(str ?? '');
    return d.innerHTML;
}

function fmtDate(iso) {
    if (!iso) return '-';
    const d = new Date(iso);
    return d.toLocaleString('de-DE', { day:'2-digit', month:'2-digit', hour:'2-digit', minute:'2-digit' });
}

function setHtml(id, html) {
    const el = document.getElementById(id);
    if (el) el.innerHTML = html;
}

function querySel(sel) {
    return document.querySelector(sel);
}

function fmtTime(sec) {
    if (sec == null || sec === undefined) return '-';
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    if (h > 0) return `${h}h ${m}m`;
    return `${m}m ${s}s`;
}

// ── Active Jobs ──────────────────────────────────────────────
async function loadActiveJobs() {
    try {
        const jobs = await api('GET', '/jobs/active');
        if (!jobs.length) {
            setHtml('active-jobs', '<p style="color:#64748b">No active jobs</p>');
            return;
        }
        const html = jobs.map(j => {
            const stateClass = j.state === 'PRINTING' ? 'printing' : 'paused';
            return `
            <div class="job-card">
                <div class="job-header">
                    <span class="job-machine">${esc(j.machine_name)}</span>
                    <span class="job-state ${stateClass}">${esc(j.state)}</span>
                </div>
                <div class="job-user">👤 ${esc(j.user_name)}${j.guest_card_id ? ' <span style="color:#fbbf24">(Guest)</span>' : ''}</div>
                <div class="job-filename">${esc(j.filename || 'unknown file')}</div>
                <div class="job-detail-row">
                    <div class="job-detail-item"><div class="job-detail-label">Progress</div><div class="job-detail-val">${j.progress_percent}%</div></div>
                    <div class="job-detail-item"><div class="job-detail-label">Elapsed</div><div class="job-detail-val">${fmtTime(j.elapsed_seconds)}</div></div>
                    <div class="job-detail-item"><div class="job-detail-label">Remaining</div><div class="job-detail-val">${fmtTime(j.remaining_seconds)}</div></div>
                    <div class="job-detail-item"><div class="job-detail-label">Nozzle</div><div class="job-detail-val">${j.temp_nozzle}°C</div></div>
                    <div class="job-detail-item"><div class="job-detail-label">Bed</div><div class="job-detail-val">${j.temp_bed}°C</div></div>
                </div>
                <div class="job-progress-bg"><div class="job-progress-fill" style="width:${j.progress_percent}%"></div></div>
            </div>`;
        }).join('');
        setHtml('active-jobs', html);
    } catch(e) { console.error('active-jobs', e); }
}

// ── Stats ──────────────────────────────────────────────────
async function loadStats() {
    try {
        const s = await api('GET', '/stats?period=7');
        const jobs = s.total_jobs || 0;
        const hours = s.total_duration_seconds ? (s.total_duration_seconds/3600).toFixed(1)+'h' : '-';
        const unauth = s.unauthorized_attempts ?? 0;
        setHtml('stat-jobs', jobs);
        setHtml('stat-hours', hours);
        setHtml('stat-unauthorized', unauth);
    } catch(e) { console.error('stats', e); }
}

// ── Machines ───────────────────────────────────────────────
async function loadMachines() {
    try {
        const machines = await api('GET', '/machines');
        const html = machines.map(m => `
            <tr>
                <td>${esc(m.name)}</td>
                <td>${esc(m.type)}</td>
                <td>${esc(m.location||'-')}</td>
                <td><span class="badge ${m.is_active?'ok':'err'}">${m.is_active?'Active':'Inactive'}</span></td>
                <td>-</td>
            </tr>`).join('');
        setHtml('machines-body', html);

        // Pricing dropdown
        const sel = document.getElementById('p-machine');
        if (sel) sel.innerHTML = machines.map(m => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join('');
    } catch(e) { console.error('machines', e); }
}

// ── Users ──────────────────────────────────────────────────
async function loadUsers() {
    try {
        const users = await api('GET', '/users');
        const html = users.map(u => {
            const balClass = u.balance_euro > 0 ? 'bal-pos' : u.balance_euro > -u.credit_limit_euro ? 'bal-low' : 'bal-zero';
            return `
            <tr>
                <td>${esc(u.name)}</td>
                <td><code>${esc(u.rfid_uid)}</code></td>
                <td><span class="badge ${u.billing_mode==='credit'?'ok':'warn'}"">${esc(u.billing_mode)} ${u.discount_percent}%</span></td>
                <td class="${balClass}">${u.balance_euro.toFixed(2)} € <span style="color:#64748b">/ ${u.credit_limit_euro.toFixed(0)}€</span></td>
                <td><span class="badge ${u.is_active?'ok':'err'}">${u.is_active?'Active':'Inactive'}</span></td>
                <td>
                    <button class="btn btn-small" onclick="showUserRecharge(${u.id},'${esc(u.name)}',${u.balance_euro})">Recharge</button>
                    <button class="btn btn-small ${u.is_active?'danger':'ok'}" onclick="toggleUser(${u.id},${!u.is_active})">${u.is_active?'Deactivate':'Activate'}</button>
                </td>
            </tr>`}).join('');
        setHtml('users-body', html);
    } catch(e) { console.error('users', e); }
}

// ── Guest Cards ──────────────────────────────────────────
async function loadGuestCards() {
    try {
        const cards = await api('GET', '/guest-cards');
        const html = cards.map(c => {
            let balClass = c.balance_euro > 5 ? 'bal-pos' : c.balance_euro > 0 ? 'bal-low' : 'bal-zero';
            return `<tr>
                <td>${esc(c.name||'-')}</td>
                <td><code>${esc(c.rfid_uid)}</code></td>
                <td class="${balClass}">${c.balance_euro.toFixed(2)} €</td>
                <td><span class="badge ${c.is_active?'ok':'err'}">${c.is_active?'Active':'Inactive'}</span></td>
                <td>
                    <button class="btn btn-small" onclick="showRecharge(${c.id},'${esc(c.name||c.rfid_uid)}',${c.balance_euro})">Recharge</button>
                    <button class="btn btn-small danger" onclick="toggleGuestCard(${c.id},${!c.is_active})">${c.is_active?'Disable':'Enable'}</button>
                </td>
            </tr>`;
        }).join('');
        setHtml('guestcards-body', html);
    } catch(e) { console.error('guestcards', e); }
}

// ── Pricing ────────────────────────────────────────────────
async function loadPricing() {
    try {
        const pricing = await api('GET', '/pricing');
        const html = pricing.map(p => `<tr>
            <td>${esc(p.machine_id)}</td>
            <td>${esc(p.pricing_mode)}</td>
            <td>${p.hourly_rate_euro.toFixed(2)}</td>
            <td>${p.material_rate_per_gram_euro.toFixed(2)}</td>
            <td>${p.sheet_rate_euro.toFixed(2)}</td>
            <td>${p.minimum_balance_euro.toFixed(2)}</td>
        </tr>`).join('');
        setHtml('pricing-body', html);
    } catch(e) { console.error('pricing', e); }
}

// ── Logs ───────────────────────────────────────────────────

// ── Filaments ──────────────────────────────────────────
async function loadFilaments() {
    try {
        const items = await api('GET', '/filaments');
        if (!items.length) { setHtml('filaments-body','<tr><td colspan="7" style="color:#64748b">No filaments</td></tr>'); return; }
        const html = items.map(f => {
            const hex = f.color_hex || '#94a3b8';
            const isLow = f.remaining_g != null && f.remaining_g < 50;
            const restLabel = f.remaining_g != null
                ? `${f.remaining_g.toFixed(0)}g <span style="color:#64748b">≈ ${f.remaining_m != null ? f.remaining_m.toFixed(0)+'m' : '?'}</span>`
                : '-';
            const badgeClass = f.is_active ? (isLow ? 'warn' : 'ok') : 'err';
            const badgeText = f.is_active ? (isLow ? 'LOW' : 'OK') : 'INACTIVE';
            return `<tr>
                <td><span style="display:inline-block;width:14px;height:14px;border-radius:50%;background:${esc(hex)};margin-right:6px;border:1px solid #475569;vertical-align:middle;"></span>${esc(f.color_name)}</td>
                <td>${esc(f.brand||'-')}</td>
                <td>${esc(f.material)}</td>
                <td>${restLabel}</td>
                <td>${f.nozzle_temp_c||'-'}° / ${f.bed_temp_c||'-'}°</td>
                <td><code style="font-size:.75rem">${esc(f.tag_uid)}</code></td>
                <td>
                    <span class="badge ${badgeClass}">${badgeText}</span>
                    <a class="btn btn-small" style="margin-left:4px;text-decoration:none" target="_blank" rel="noopener" href="/labelwerk/filament/${Number(f.id)}" title="Label in Labelwerk öffnen">🏷 Label</a>
                    <button class="btn btn-small" style="margin-left:4px" onclick="showEditFilament(${f.id},'${esc(f.tag_uid)}','${esc(f.brand||'')}','${esc(f.material)}','${esc(f.color_name||'')}','${esc(f.color_hex||'')}','${f.remaining_g||0}','${f.spool_weight_g||0}','${f.diameter_mm||1.75}','${f.nozzle_temp_c||210}','${f.bed_temp_c||60}','${esc(f.notes||'')}')">Edit</button>
                    <button class="btn btn-small danger" onclick="deleteFilament(${f.id})">Del</button>
                </td>
            </tr>`;
        }).join('');
        setHtml('filaments-body', html);
    } catch(e) { console.error('filaments', e); }
}

function showAddFilament() {
    document.getElementById('f-modal-title').textContent = 'Add Filament';
    document.getElementById('f-edit-id').value = '';
    document.getElementById('f-tag-uid').value = '';
    document.getElementById('f-brand').value = 'Prusament';
    document.getElementById('f-material').value = 'PLA';
    document.getElementById('f-color-name').value = '';
    document.getElementById('f-color-hex').value = '';
    document.getElementById('f-remaining').value = 1000;
    document.getElementById('f-spool-weight').value = 1000;
    document.getElementById('f-diameter').value = 1.75;
    document.getElementById('f-nozzle').value = 210;
    document.getElementById('f-bed').value = 60;
    document.getElementById('f-notes').value = '';
    showModal('modal-filament');
}

function showEditFilament(id, tag_uid, brand, material, color_name, color_hex, remaining, spool_weight, diameter, nozzle, bed, notes) {
    document.getElementById('f-modal-title').textContent = 'Edit Filament';
    document.getElementById('f-edit-id').value = id;
    document.getElementById('f-tag-uid').value = tag_uid;
    document.getElementById('f-brand').value = brand || '';
    document.getElementById('f-material').value = material || 'PLA';
    document.getElementById('f-color-name').value = color_name || '';
    document.getElementById('f-color-hex').value = color_hex || '';
    document.getElementById('f-remaining').value = remaining;
    document.getElementById('f-spool-weight').value = spool_weight;
    document.getElementById('f-diameter').value = diameter;
    document.getElementById('f-nozzle').value = nozzle;
    document.getElementById('f-bed').value = bed;
    document.getElementById('f-notes').value = notes || '';
    showModal('modal-filament');
}

async function saveFilament() {
    const editId = document.getElementById('f-edit-id').value;
    const data = {
        tag_uid: document.getElementById('f-tag-uid').value.trim().toUpperCase(),
        brand: document.getElementById('f-brand').value.trim() || null,
        material: document.getElementById('f-material').value,
        color_name: document.getElementById('f-color-name').value.trim() || null,
        color_hex: document.getElementById('f-color-hex').value.trim() || null,
        remaining_g: parseFloat(document.getElementById('f-remaining').value) || null,
        spool_weight_g: parseInt(document.getElementById('f-spool-weight').value) || 1000,
        diameter_mm: parseFloat(document.getElementById('f-diameter').value) || 1.75,
        nozzle_temp_c: parseInt(document.getElementById('f-nozzle').value) || 210,
        bed_temp_c: parseInt(document.getElementById('f-bed').value) || 60,
        notes: document.getElementById('f-notes').value.trim() || null
    };
    try {
        if (editId) {
            await api('PATCH', `/filaments/${editId}`, data);
        } else {
            await api('POST', '/filaments', data);
        }
        closeModal('modal-filament');
        loadFilaments();
    } catch(e) { alert(e.message); }
}

async function deleteFilament(id) {
    if (!confirm('Deactivate this filament spool?')) return;
    try {
        await api('DELETE', `/filaments/${id}`);
        loadFilaments();
    } catch(e) { alert(e.message); }
}

// ── Filament Discovery (NFC Scan) ──────────────────────────
let currentDiscTerminalId = null;
let discPollInterval = null;

async function showFilamentDiscovery() {
    const terminals = await api('GET','/terminals');
    const sel = document.getElementById('disc-terminal');
    sel.innerHTML = terminals.map(t => `<option value="${esc(t.id)}">${esc(t.id)} (${esc(t.status)})</option>`).join('');
    document.getElementById('filament-scan-step-1').style.display = 'block';
    document.getElementById('filament-scan-step-2').style.display = 'none';
    document.getElementById('filament-scan-found').style.display = 'none';
    document.getElementById('filament-scan-status').textContent = 'Spule am Terminal auflegen...';
    currentDiscTerminalId = null;
    if (discPollInterval) clearInterval(discPollInterval);
    showModal('modal-filament-scan');
}

async function startFilamentDiscovery() {
    const terminalId = document.getElementById('disc-terminal').value;
    try {
        await api('POST','/discovery/start', {terminal_id: terminalId});
        currentDiscTerminalId = terminalId;
        document.getElementById('filament-scan-step-1').style.display = 'none';
        document.getElementById('filament-scan-step-2').style.display = 'block';
        document.getElementById('filament-scan-status').textContent = 'Spule auflegen... (30s)';
        discPollInterval = setInterval(pollFilamentDiscovery, 1500);
        setTimeout(() => { if (discPollInterval) cancelFilamentDiscovery(); }, 35000);
    } catch(e) { alert(e.message); }
}

async function pollFilamentDiscovery() {
    if (!currentDiscTerminalId) return;
    try {
        const d = await api('GET', `/discovery/${currentDiscTerminalId}`);
        if (d.found && d.uid) {
            document.getElementById('filament-scan-found').style.display = 'block';
            document.getElementById('filament-scan-uid').textContent = d.uid;
            document.getElementById('filament-scan-status').textContent = 'Tag erkannt!';
            document.getElementById('filament-scan-status').style.color = '#38bdf8';
            clearInterval(discPollInterval);
            discPollInterval = null;
            // Auto-close after 2s and open add modal with pre-filled UID
            setTimeout(() => {
                closeModal('modal-filament-scan');
                showAddFilament();
                document.getElementById('f-tag-uid').value = d.uid;
            }, 2000);
        }
    } catch(e) { /* ignore poll errors */ }
}

async function cancelFilamentDiscovery() {
    if (discPollInterval) { clearInterval(discPollInterval); discPollInterval = null; }
    if (currentDiscTerminalId) {
        try { await api('DELETE', `/discovery/${currentDiscTerminalId}`); } catch(e){}
    }
    currentDiscTerminalId = null;
    closeModal('modal-filament-scan');
}

// ── Logs ───────────────────────────────────────────────────
async function loadLogs() {
    try {
        const logs = await api('GET', '/logs?limit=20');
        if (!logs.length) { setHtml('activity-feed','<p style="color:#64748b">No activity yet</p>'); return; }
        const html = logs.map(l => `
            <div class="log-row">
                <span class="log-time">${fmtDate(l.started_at)}</span>
                <span class="log-user">${esc(l.user_name||l.rfid_uid||'-')}</span>
                <span class="log-detail">${esc(l.machine_id)} — ${esc(l.status)}${l.duration_seconds ? ' ('+(l.duration_seconds/60).toFixed(0)+'min)' : ''}</span>
            </div>`).join('');
        setHtml('activity-feed', html);
    } catch(e) { console.error('logs', e); }
}

// ── Terminals ──────────────────────────────────────────────
async function loadTerminals() {
    try {
        const terminals = await api('GET', '/terminals');
        terminalList = terminals;
        showTerminalReadings();
        const html = terminals.map((t, i) => `<tr>
            <td><code>${esc(t.id.slice(0,20))}</code></td>
            <td>${esc(t.machine_id||'-')}</td>
            <td><span class="badge ${t.status==='active'?'ok':t.status==='blocked'?'err':'warn'}">${esc(t.status)}</span></td>
            <td>${t.pending_code ? '<span class="badge warn">wartet auf Freigabe</span>'
                : t.own_token ? '<span class="badge ok">eigener</span>' : '<span class="badge warn">alte Firmware</span>'}</td>
            <td>${fmtDate(t.last_seen)}</td>
            <td>${esc(t.ip_address||'-')}</td>
            <td><button class="btn btn-small" onclick="showTerminal(${i})">Einrichten</button></td>
        </tr>`).join('');
        setHtml('terminals-body', html);
    } catch(e) { console.error('terminals', e); }
}

const TERMINAL_NUMBERS = ['scale_tare', 'scale_factor', 'current_offset_mv', 'current_threshold_mv', 'end_delay_s'];
const TERMINAL_FLAGS = ['has_scale', 'has_relay'];
let terminalList = [];
let terminalMachines = [];
let terminalDefaults = {};
let currentTerminalId = null;

const tField = name => document.getElementById('t-' + name);
const currentTerminal = () => terminalList.find(t => t.id === currentTerminalId);

function terminalDefaultsForMachine() {
    const machine = terminalMachines.find(m => m.id === tField('machine').value);
    return terminalDefaults[machine ? machine.type : ''] || terminalDefaults[''];
}

async function showTerminal(index) {
    const t = terminalList[index];
    try {
        [terminalMachines, terminalDefaults] = await Promise.all([api('GET', '/machines'), api('GET', '/terminal-defaults')]);
    } catch(e) { alert(e.message); return; }
    currentTerminalId = t.id;
    tField('id').textContent = t.id;
    tField('pending').style.display = t.pending_code ? 'block' : 'none';
    tField('code').textContent = t.pending_code || '';
    tField('block').textContent = t.status === 'blocked' ? 'Entsperren' : 'Sperren';
    const select = tField('machine');
    select.replaceChildren(new Option('– nicht zugewiesen –', ''), ...terminalMachines.map(m => new Option(m.name, m.id)));
    select.value = t.machine_id || '';
    select.options[0].disabled = !!t.machine_id;
    fillTerminalSettings(t.settings);
    showTerminalReadings();
    showModal('modal-terminal');
}

function fillTerminalSettings(settings) {
    const values = { ...terminalDefaultsForMachine(), ...settings };
    TERMINAL_FLAGS.forEach(k => tField(k).checked = values[k]);
    TERMINAL_NUMBERS.forEach(k => tField(k).value = values[k]);
    showTerminalGroups();
}

// Another machine type has other defaults. Calibration that was entered stays.
function onTerminalMachineChange() {
    const { has_scale, has_relay, end_delay_s, ...calibration } = currentTerminal()?.settings || {};
    fillTerminalSettings(calibration);
}

function showTerminalGroups() {
    tField('group-scale').style.display = tField('has_scale').checked ? 'block' : 'none';
    tField('group-relay').style.display = tField('has_relay').checked ? 'block' : 'none';
}

function showTerminalReadings() {
    const r = currentTerminal()?.readings || {};
    const at = r.at ? ` (${new Date(r.at).toLocaleTimeString('de-DE')})` : '';
    tField('read-scale').textContent = r.scale_raw == null ? 'noch keiner, kommt alle 30 s nach dem Speichern' : r.scale_raw + at;
    tField('read-current').textContent = r.current_mv == null ? 'noch keiner, kommt alle 30 s nach dem Speichern' : r.current_mv + ' mV' + at;
}

function terminalReading(name) {
    const value = currentTerminal()?.readings?.[name];
    if (value == null) alert('Das Terminal hat noch keinen Messwert geschickt.');
    return value;
}

function useScaleTare() {
    const raw = terminalReading('scale_raw');
    if (raw != null) tField('scale_tare').value = raw;
}

function useScaleWeight() {
    const raw = terminalReading('scale_raw');
    if (raw == null) return;
    const grams = parseFloat((prompt('Wie viel Gramm liegen auf der Waage? Der angezeigte Rohwert muss schon mit Gewicht gemessen sein.') || '').replace(',', '.'));
    const factor = (raw - Number(tField('scale_tare').value)) / grams;
    if (!(grams > 0)) return;
    if (!factor) { alert('Der Rohwert ist derselbe wie bei leerer Waage.'); return; }
    tField('scale_factor').value = factor.toFixed(4);
}

function useCurrentOffset() {
    const mv = terminalReading('current_mv');
    if (mv != null) tField('current_offset_mv').value = mv;
}

async function terminalAction(method, path, body) {
    try {
        await api(method, `/terminals/${encodeURIComponent(currentTerminalId)}${path}`, body);
        await loadTerminals();
        return true;
    } catch(e) { alert(e.message); return false; }
}

async function approveTerminal() {
    if (await terminalAction('POST', '/approve', { code: tField('code').textContent })) tField('pending').style.display = 'none';
}

async function saveTerminal() {
    const defaults = terminalDefaultsForMachine();
    const settings = {};
    TERMINAL_FLAGS.forEach(k => { if (tField(k).checked !== defaults[k]) settings[k] = tField(k).checked; });
    for (const k of TERMINAL_NUMBERS) {
        const text = tField(k).value.trim();
        if (text !== '' && Number(text) !== defaults[k]) settings[k] = Number(text);
    }
    const machine = tField('machine').value;
    if (!await terminalAction('PUT', '/settings', settings)) return;
    if (machine && machine !== currentTerminal()?.machine_id
        && !await terminalAction('POST', '/provision', { machine_id: machine })) return;
    closeModal('modal-terminal');
}

async function toggleTerminalBlock() {
    const blocked = currentTerminal()?.status !== 'blocked';
    if (await terminalAction('POST', '/block', { blocked })) closeModal('modal-terminal');
}

async function deleteTerminal() {
    if (!confirm('Terminal löschen? Läuft es noch, meldet es sich neu an und wartet auf Freigabe.')) return;
    if (await terminalAction('DELETE', '')) closeModal('modal-terminal');
}

// ── Modal handling ──────────────────────────────────────────
function showModal(id) { document.getElementById(id).style.display='flex'; }
function closeModal(id) { document.getElementById(id).style.display='none'; }

async function addMachine() {
    const data = {
        id:      document.getElementById('m-id').value.trim(),
        name:    document.getElementById('m-name').value.trim(),
        type:    document.getElementById('m-type').value,
        location: document.getElementById('m-location').value.trim() || null,
        is_active: true
    };
    try { await api('POST','/machines',data); closeModal('modal-machine'); loadMachines(); } catch(e){ alert(e.message); }
}

async function addUser() {
    const data = {
        name:     document.getElementById('u-name').value.trim(),
        email:    document.getElementById('u-email').value.trim() || null,
        rfid_uid: (document.getElementById('u-rfid').value.trim() || '').toUpperCase()
    };
    try { await api('POST','/users',data); closeModal('modal-user'); loadUsers(); } catch(e){ alert(e.message); }
}

async function addGuestCard() {
    const data = {
        rfid_uid:     (document.getElementById('gc-rfid').value.trim() || '').toUpperCase(),
        name:         document.getElementById('gc-name').value.trim() || null,
        balance_euro: parseFloat(document.getElementById('gc-balance').value) || 0
    };
    try { await api('POST','/guest-cards',data); closeModal('modal-guestcard'); loadGuestCards(); } catch(e){ alert(e.message); }
}

async function toggleUser(id, newActive) {
    try { await api('PATCH', `/users/${id}/${newActive?'activate':'deactivate'}`); loadUsers(); } catch(e){ alert(e.message); }
}

async function toggleGuestCard(id, newActive) {
    const ep = newActive ? `/guest-cards/${id}/activate` : `/guest-cards/${id}`; // PATCH deactivates
    try {
        if (newActive) await api('PATCH', `/guest-cards/${id}`, {is_active:true});
        else await api('DELETE', `/guest-cards/${id}`); // soft delete
        loadGuestCards();
    } catch(e){ alert(e.message); }
}

function showRecharge(id, name, balance) {
    currentRechargeCardId = id;
    document.getElementById('recharge-card-info').textContent = `${name} — Current: €${balance.toFixed(2)}`;
    document.getElementById('recharge-amount').value = 5.00;
    showModal('modal-recharge');
}

async function doRecharge() {
    const amount = parseFloat(document.getElementById('recharge-amount').value);
    try {
        await api('POST', `/guest-cards/${currentRechargeCardId}/recharge`, {amount_euro: amount});
        closeModal('modal-recharge');
        loadGuestCards();
    } catch(e){ alert(e.message); }
}

function showUserRecharge(id, name, balance) {
    currentRechargeUserId = id;
    document.getElementById('recharge-user-info').textContent = `${name} — Current: €${balance.toFixed(2)}`;
    document.getElementById('recharge-user-amount').value = 10.00;
    showModal('modal-user-recharge');
}

async function doUserRecharge() {
    const amount = parseFloat(document.getElementById('recharge-user-amount').value);
    try {
        await api('POST', `/users/${currentRechargeUserId}/recharge`, {amount_euro: amount});
        closeModal('modal-user-recharge');
        loadUsers();
    } catch(e){ alert(e.message); }
}

async function setPricing() {
    const mode = document.getElementById('p-mode').value;
    const data = {
        machine_id: document.getElementById('p-machine').value,
        pricing_mode: mode,
        hourly_rate_euro: parseFloat(document.getElementById('p-hourly').value) || 0,
        material_rate_per_gram_euro: parseFloat(document.getElementById('p-material').value) || 0,
        sheet_rate_euro: parseFloat(document.getElementById('p-sheet').value) || 0,
        minimum_balance_euro: parseFloat(document.getElementById('p-minimum').value)
    };
    try { await api('POST','/pricing',data); closeModal('modal-pricing'); loadPricing(); } catch(e){ alert(e.message); }
}

function onPricingModeChange() {
    const mode = document.getElementById('p-mode').value;
    document.getElementById('p-group-hourly').style.display = (mode === 'flat_hourly' || mode === 'time_and_material') ? 'block' : 'none';
    document.getElementById('p-group-material').style.display = (mode === 'time_and_material') ? 'block' : 'none';
    document.getElementById('p-group-sheet').style.display = (mode === 'flat_per_sheet') ? 'block' : 'none';
}

// ── Card Pairing ─────────────────────────────────────────────────
let currentPairingId = null;
let pairingPollInterval = null;

async function showPairing() {
    // Populate terminal dropdown
    const terminals = await api('GET','/terminals');
    const sel = document.getElementById('pair-terminal');
    sel.innerHTML = terminals.map(t => `<option value="${esc(t.id)}">${esc(t.id)} (${esc(t.status)})</option>`).join('');
    // Reset modal
    document.getElementById('pairing-step-1').style.display = 'block';
    document.getElementById('pairing-step-2').style.display = 'none';
    document.getElementById('pairing-detected').style.display = 'none';
    document.getElementById('pairing-status').textContent = 'Waiting for card scan...';
    document.getElementById('pairing-status').style.color = '#94a3b8';
    document.getElementById('pair-assign-btn').disabled = true;
    document.getElementById('pair-assign-btn').style.opacity = '0.5';
    currentPairingId = null;
    if (pairingPollInterval) clearInterval(pairingPollInterval);
    showModal('modal-pairing');
}

async function startPairing() {
    const terminalId = document.getElementById('pair-terminal').value;
    try {
        const resp = await api('POST','/pairings/start', {terminal_id: terminalId});
        currentPairingId = resp.pairing_id;
        document.getElementById('pairing-step-1').style.display = 'none';
        document.getElementById('pairing-step-2').style.display = 'block';
        document.getElementById('pairing-status').textContent = 'Hold card to terminal... (30s)';
        // Start polling
        pairingPollInterval = setInterval(pollPairing, 1500);
        // Auto-cancel after 35s
        setTimeout(() => {
            if (pairingPollInterval) {
                cancelPairing();
            }
        }, 35000);
    } catch(e) { alert(e.message); }
}

async function pollPairing() {
    if (!currentPairingId) return;
    try {
        const p = await api('GET', `/pairings/${currentPairingId}`);
        if (p.status === 'detected' && p.detected_uid) {
            document.getElementById('pairing-detected').style.display = 'block';
            document.getElementById('pairing-uid').textContent = p.detected_uid;
            document.getElementById('pairing-status').textContent = 'Card detected!';
            document.getElementById('pairing-status').style.color = '#38bdf8';
            document.getElementById('pair-assign-btn').disabled = false;
            document.getElementById('pair-assign-btn').style.opacity = '1';
            // Populate user dropdown
            const users = await api('GET','/users');
            const userSel = document.getElementById('pair-user');
            userSel.innerHTML = users.map(u => `<option value="${u.id}">${esc(u.name)}</option>`).join('');
            clearInterval(pairingPollInterval);
            pairingPollInterval = null;
        } else if (p.status === 'cancelled' || p.status === 'expired') {
            document.getElementById('pairing-status').textContent = 'Pairing cancelled/expired.';
            clearInterval(pairingPollInterval);
            pairingPollInterval = null;
        }
    } catch(e) { /* ignore poll errors */ }
}

function onPairTypeChange() {
    const type = document.getElementById('pair-type').value;
    document.getElementById('pair-user-select').style.display = type === 'user' ? 'block' : 'none';
    document.getElementById('pair-guest-form').style.display = type === 'guest' ? 'block' : 'none';
}

async function doAssignPairing() {
    const type = document.getElementById('pair-type').value;
    let payload = { type };
    if (type === 'user') {
        payload.user_id = parseInt(document.getElementById('pair-user').value);
    } else {
        payload.name = document.getElementById('pair-guest-name').value || 'Guest';
        payload.balance_euro = parseFloat(document.getElementById('pair-guest-balance').value) || 0;
    }
    try {
        await api('POST', `/pairings/${currentPairingId}/assign`, payload);
        closeModal('modal-pairing');
        loadUsers();
        loadGuestCards();
        alert('Card registered successfully!');
    } catch(e) { alert(e.message); }
}

async function cancelPairing() {
    if (pairingPollInterval) {
        clearInterval(pairingPollInterval);
        pairingPollInterval = null;
    }
    if (currentPairingId) {
        try { await api('POST', `/pairings/${currentPairingId}/cancel`); } catch(e){}
    }
    closeModal('modal-pairing');
}

// ── Active Sessions (Manual) ───────────────────────────────────
let currentEndLogId = null;
let currentEndMachineType = null;

async function loadActiveSessions() {
    try {
        const sessions = await api('GET', '/usage/active');
        if (!sessions.length) {
            setHtml('active-sessions', '<p style="color:#64748b">No active sessions</p>');
            return;
        }
        const html = sessions.map(s => {
            const elapsed = s.duration_seconds || 0;
            const h = Math.floor(elapsed / 3600);
            const m = Math.floor((elapsed % 3600) / 60);
            const timeStr = h > 0 ? `${h}h ${m}m` : `${m}m`;
            const userLabel = s.user_name || s.guest_card_name || s.rfid_uid || 'Unknown';
            const isPlotter = s.machine_type === 'plotter';
            const extraInfo = isPlotter ? '<span style="color:#fbbf24">(plotter — sheets required)</span>' : '';
            return `
            <div class="job-card">
                <div class="job-header">
                    <span class="job-machine">${esc(s.machine_name)}</span>
                    <span class="job-state printing">RUNNING</span>
                </div>
                <div class="job-user">👤 ${esc(userLabel)} ${extraInfo}</div>
                <div class="job-detail-row">
                    <div class="job-detail-item"><div class="job-detail-label">Elapsed</div><div class="job-detail-val">${timeStr}</div></div>
                    <div class="job-detail-item"><div class="job-detail-label">Started</div><div class="job-detail-val">${fmtDate(s.started_at)}</div></div>
                </div>
                <button class="btn btn-danger" style="margin-top:8px" onclick="showEndSession(${s.log_id},'${esc(s.machine_name)}','${esc(s.machine_type)}')">End Session</button>
            </div>`;
        }).join('');
        setHtml('active-sessions', html);
    } catch(e) { console.error('active-sessions', e); }
}

function showEndSession(logId, machineName, machineType) {
    currentEndLogId = logId;
    currentEndMachineType = machineType;
    document.getElementById('end-session-info').textContent = `End session on ${machineName}?`;
    document.getElementById('end-sheet-group').style.display = (machineType === 'plotter') ? 'block' : 'none';
    document.getElementById('end-sheets').value = 1;
    showModal('modal-end-session');
}

async function doEndSession() {
    const sheets = (currentEndMachineType === 'plotter') ? parseInt(document.getElementById('end-sheets').value) || 0 : null;
    const body = { log_id: currentEndLogId, status: 'completed' };
    if (sheets !== null) body.sheets_count = sheets;
    try {
        await api('POST', '/usage/end', body);
        closeModal('modal-end-session');
        loadActiveSessions();
        loadLogs();
        loadStats();
    } catch(e) { alert(e.message); }
}

// ── SpoolMan ───────────────────────────────────────────────
async function loadSpoolManStatus() {
    try {
        const s = await api('GET', '/spoolman/status');
        const badge = document.getElementById('spoolman-badge');
        const actions = document.getElementById('spoolman-actions');
        const toggleBtn = document.getElementById('spoolman-toggle-btn');
        if (!badge) return;
        if (s.healthy) {
            badge.className = s.enabled ? 'badge ok' : 'badge warn';
            badge.textContent = s.enabled ? 'SpoolMan: synced' : 'SpoolMan: paused';
        } else {
            badge.className = 'badge err';
            badge.textContent = 'SpoolMan: offline';
        }
        if (actions) actions.style.display = 'inline-block';
        if (toggleBtn) toggleBtn.textContent = s.enabled ? 'Pause' : 'Enable';
    } catch(e) {
        const badge = document.getElementById('spoolman-badge');
        if (badge) { badge.className = 'badge err'; badge.textContent = 'SpoolMan: error'; }
    }
}

async function toggleSpoolMan() {
    try {
        await api('POST', '/spoolman/toggle', {});
        loadSpoolManStatus();
    } catch(e) { alert(e.message); }
}

async function syncAllToSpoolMan() {
    try {
        const r = await api('POST', '/spoolman/sync', {});
        alert(`Synced ${r.synced || 0} filaments to SpoolMan.`);
        loadSpoolManStatus();
    } catch(e) { alert(e.message); }
}

// ── Init ───────────────────────────────────────────────────
function init() {
    console.log('[DASHBOARD] init starting');
    loadStats();
    loadActiveSessions();
    loadActiveJobs();
    loadMachines();
    loadUsers();
    loadGuestCards();
    loadFilaments();
    loadPricing();
    loadLogs();
    loadTerminals();
    loadSpoolManStatus();
    setInterval(() => { loadStats(); loadActiveSessions(); loadLogs(); loadTerminals(); loadGuestCards(); loadActiveJobs(); loadFilaments(); loadSpoolManStatus(); }, 5000);
    console.log('[DASHBOARD] init complete');
}

window.addEventListener('DOMContentLoaded', init);
// Allow inline onclick handlers
window.showModal = showModal;
window.closeModal = closeModal;
window.addMachine = addMachine;
window.addUser = addUser;
Object.assign(window, { showTerminal, onTerminalMachineChange, showTerminalGroups, useScaleTare, useScaleWeight,
    useCurrentOffset, approveTerminal, saveTerminal, toggleTerminalBlock, deleteTerminal });
window.addGuestCard = addGuestCard;
window.toggleUser = toggleUser;
window.toggleGuestCard = toggleGuestCard;
window.showRecharge = showRecharge;
window.showUserRecharge = showUserRecharge;
window.doRecharge = doRecharge;
window.doUserRecharge = doUserRecharge;
window.setPricing = setPricing;
window.showEndSession = showEndSession;
window.doEndSession = doEndSession;
// Pricing modal helpers
window.showSetPricing = () => showModal('modal-pricing');
window.showAddMachine = () => showModal('modal-machine');
window.showAddUser = () => showModal('modal-user');
window.showAddGuestCard = () => showModal('modal-guestcard');
window.showAddFilament = showAddFilament;
window.showEditFilament = showEditFilament;
window.saveFilament = saveFilament;
window.deleteFilament = deleteFilament;
window.showFilamentDiscovery = showFilamentDiscovery;
window.startFilamentDiscovery = startFilamentDiscovery;
window.cancelFilamentDiscovery = cancelFilamentDiscovery;
window.showPairing = showPairing;
window.startPairing = startPairing;
window.onPairTypeChange = onPairTypeChange;
window.doAssignPairing = doAssignPairing;
window.cancelPairing = cancelPairing;
// SpoolMan dashboard handlers
window.toggleSpoolMan = toggleSpoolMan;
window.syncAllToSpoolMan = syncAllToSpoolMan;
// Close modals on background click
document.addEventListener('click', (e) => {
    if (e.target.classList.contains('modal-bg')) e.target.style.display = 'none';
});
