const canvas = document.querySelector("#picture");
const sources = document.querySelector("#sources");
const toggle = document.querySelector("#toggle");
const status = document.querySelector("#status");
const context = canvas.getContext("2d", {alpha: false});
const utf8 = new TextDecoder();
const token = location.hash.slice(1);
history.replaceState(null, "", location.pathname);
let socket, decoder, sets, nalWidth, active, locked, waiting, reason;
let hasPicture = false;
let configuration, recoveryTimer;
const typeButton = document.querySelector("#type");
document.querySelector("#typing").onsubmit = event => {
    event.preventDefault();
    const input = document.querySelector("#text");
    if (!hasPicture || locked || !input.value) return;
    send(8, {text: {_0: input.value}});
    input.value = "";
    canvas.focus();
};
const held = new Map();
const buttons = new Set();

function send(kind, payload = null) {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify([kind, payload]));
}

function resetDecoder() {
    if (decoder && decoder.state !== "closed") decoder.close();
    decoder = null;
    waiting = true;
    hasPicture = false;
    typeButton.disabled = true;
}

// Translation is in CSS pixels relative to the centered, unscaled picture.
let zoom = 1, panX = 0, panY = 0;
function applyZoom() {
    const bounds = canvas.parentElement.getBoundingClientRect();
    const baseWidth = canvas.offsetWidth;
    const baseHeight = canvas.offsetHeight;
    const limitX = Math.max(0, (baseWidth * zoom - Math.min(baseWidth, bounds.width)) / 2);
    const limitY = Math.max(0, (baseHeight * zoom - Math.min(baseHeight, bounds.height)) / 2);
    panX = Math.max(-limitX, Math.min(limitX, panX));
    panY = Math.max(-limitY, Math.min(limitY, panY));
    canvas.style.transform = zoom === 1 ? "" : `translate(${panX}px, ${panY}px) scale(${zoom})`;
}

function clearPicture() {
    zoom = 1;
    panX = panY = 0;
    applyZoom();
    clearInterval(recoveryTimer);
    recoveryTimer = null;
    resetDecoder();
    context.clearRect(0, 0, canvas.width, canvas.height);
}

function viewport() {
    const area = canvas.parentElement;
    send(9, {width: Math.max(1, area.clientWidth), height: Math.max(1, area.clientHeight), fps: 60});
}
new ResizeObserver(viewport).observe(canvas.parentElement);
new ResizeObserver(applyZoom).observe(canvas);

function catalog(list) {
    const selected = JSON.stringify(list.active);
    if (selected !== active || locked !== !!list.locked) {
        release();
        clearPicture();
        send(44);
    }
    locked = !!list.locked;
    sources.replaceChildren(new Option("Desktop", "desktop"));
    for (const w of list.windows) sources.add(new Option(w.appName + " · " + w.title, String(w.id)));
    sources.value = list.active.window ? String(list.active.window._0) : "desktop";
    sources.disabled = locked;
    status.textContent = locked ? "Mac locked · unlock on the Mac to continue" : list.macName;
    if (!active && list.active.none && !locked) send(6, {desktop: {}});
    active = selected;
}

function parameters(data) {
    // Sill sends parameter sets with keyframes, including when the format is unchanged.
    if (configuration?.length === data.length && configuration.every((byte, i) => byte === data[i])) return;
    resetDecoder();
    configuration = data;
    nalWidth = data[0];
    sets = [];
    const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
    let offset = 2;
    for (let i = 0; i < data[1]; i++) {
        const size = view.getUint16(offset);
        offset += 2;
        if (offset + size > data.length) throw Error("Invalid HEVC configuration");
        sets.push(data.subarray(offset, offset + size));
        offset += size;
    }
    if (!sets.length || nalWidth < 1 || nalWidth > 4) throw Error("Invalid HEVC configuration");
}

function frame(data, key) {
    if (locked || !sets || (waiting && !key)) return;
    if (decoder && decoder.decodeQueueSize > 8) {
        release();
        resetDecoder();
        if (!key) {
            if (!recoveryTimer) {
                send(44);
                recoveryTimer = setInterval(() => send(44), 2000);
            }
            return;
        }
    }
    if (!decoder) {
        decoder = new VideoDecoder({
            output(frame) {
                if (canvas.width !== frame.displayWidth || canvas.height !== frame.displayHeight) {
                    canvas.width = frame.displayWidth;
                    canvas.height = frame.displayHeight;
                }
                context.drawImage(frame, 0, 0, canvas.width, canvas.height);
                frame.close();
                clearInterval(recoveryTimer);
                recoveryTimer = null;
                hasPicture = true;
                typeButton.disabled = locked;
            },
            error() { fail("HEVC decode failed. Check Chrome hardware acceleration."); }
        });
        decoder.configure({codec: "hev1.1.6.L153.B0", optimizeForLatency: true});
    }
    const units = key ? [...sets] : [];
    for (let offset = 0; offset < data.length;) {
        if (offset + nalWidth > data.length) throw Error("Invalid HEVC frame");
        let size = 0;
        for (let i = 0; i < nalWidth; i++) size = size * 256 + data[offset++];
        if (!size || offset + size > data.length) throw Error("Invalid HEVC frame");
        units.push(data.subarray(offset, offset + size));
        offset += size;
    }
    const annex = new Uint8Array(units.reduce((n, unit) => n + 4 + unit.length, 0));
    let offset = 0;
    for (const unit of units) {
        annex.set([0, 0, 0, 1], offset);
        annex.set(unit, offset + 4);
        offset += 4 + unit.length;
    }
    waiting = false;
    decoder.decode(new EncodedVideoChunk({type: key ? "key" : "delta",
        timestamp: Math.round(performance.now() * 1000), data: annex}));
}

function fail(message) {
    reason = message;
    status.textContent = message;
    socket?.close();
}

toggle.onclick = async () => {
    if (socket) { release(); socket.close(); return; }
    if (!token) { status.textContent = "Open the private link printed on the Mac mini."; return; }
    toggle.disabled = true;
    try {
        if (!window.VideoDecoder || !(await VideoDecoder.isConfigSupported({codec: "hev1.1.6.L153.B0"})).supported) {
            throw Error("This Chrome installation needs HEVC decoding and hardware acceleration.");
        }
        socket = new WebSocket("wss://" + location.host + "/session");
        socket.binaryType = "arraybuffer";
        active = undefined;
        locked = true;
        sets = null;
        configuration = null;
        reason = "";
        toggle.textContent = "Disconnect";
        status.textContent = "Connecting…";
        socket.onopen = () => { socket.send(token); viewport(); };
        socket.onmessage = ({data}) => {
            try {
                const bytes = new Uint8Array(data);
                const payload = bytes.subarray(2);
                switch (bytes[0]) {
                    case 0: parameters(payload); break;
                    case 1: frame(payload, !!bytes[1]); break;
                    case 2: catalog(JSON.parse(utf8.decode(payload))); break;
                    case 22: fail("Session ended by Sill"); break;
                }
            } catch (error) { fail(error.message); }
        };
        socket.onclose = event => {
            socket = null;
            release();
            clearPicture();
            sources.disabled = true;
            toggle.textContent = "Connect";
            status.textContent = reason || event.reason || "Disconnected";
        };
    } catch (error) { status.textContent = error.message; }
    finally { toggle.disabled = false; }
};

sources.onchange = () => {
    clearPicture();
    send(6, sources.value === "desktop" ? {desktop: {}} : {window: {_0: Number(sources.value)}});
};
let position = {x: 0.5, y: 0.5};
function locate(event) {
    const r = canvas.getBoundingClientRect();
    const fraction = n => Math.max(0, Math.min(1, n));
    position = {x: fraction((event.clientX - r.left) / r.width), y: fraction((event.clientY - r.top) / r.height)};
}
function pointer(action) { send(8, {pointer: {_0: action, ...position}}); }
canvas.oncontextmenu = e => e.preventDefault();
canvas.onpointerdown = e => {
    if (!hasPicture || ![0, 2].includes(e.button)) return;
    canvas.focus();
    canvas.setPointerCapture(e.pointerId);
    locate(e);
    const button = e.button === 2 ? "right" : "left";
    buttons.add(button);
    pointer(button + "Down");
};
canvas.onpointermove = e => { if (hasPicture) { locate(e); pointer("move"); } };
canvas.onpointerup = e => {
    locate(e);
    const button = e.button === 2 ? "right" : "left";
    if (buttons.delete(button)) pointer(button + "Up");
};
canvas.addEventListener("wheel", e => {
    if (!hasPicture) return;
    e.preventDefault();
    locate(e);
    const r = canvas.getBoundingClientRect();
    const scale = [1, 16, r.height][e.deltaMode] || 1;
    if (e.ctrlKey) {
        // Chrome on macOS delivers a trackpad pinch as a Control-wheel event.
        const next = Math.max(1, Math.min(5, zoom * Math.exp(-e.deltaY * scale / 100)));
        const ratio = next / zoom;
        panX += (1 - ratio) * (e.clientX - r.left - r.width / 2);
        panY += (1 - ratio) * (e.clientY - r.top - r.height / 2);
        zoom = next;
        applyZoom();
        return;
    }
    if (zoom > 1) {
        panX -= e.deltaX * scale;
        panY -= e.deltaY * scale;
        applyZoom();
        return;
    }
    send(8, {scroll: {...position, dx: -e.deltaX * scale / r.width, dy: -e.deltaY * scale / r.height}});
}, {passive: false});
const keys = {Enter:40, Escape:41, Backspace:42, Tab:43, Space:44, Minus:45, Equal:46,
    BracketLeft:47, BracketRight:48, Backslash:49, Semicolon:51, Quote:52, Backquote:53,
    Comma:54, Period:55, Slash:56, Home:74, PageUp:75, Delete:76, End:77, PageDown:78,
    ArrowRight:79, ArrowLeft:80, ArrowDown:81, ArrowUp:82};
for (let i = 0; i < 26; i++) keys["Key" + String.fromCharCode(65 + i)] = 4 + i;
for (let i = 1; i <= 10; i++) keys["Digit" + i % 10] = 29 + i;
for (let i = 1; i <= 12; i++) keys["F" + i] = 57 + i;
function key(usage, down, modifiers) { send(8, {key: {hidUsage: usage, down, modifiers}}); }
canvas.onkeydown = e => {
    const usage = keys[e.code];
    if (!hasPicture || !usage || e.isComposing) return;
    e.preventDefault();
    if (held.has(usage)) return;
    const modifiers = (e.shiftKey << 17) | (e.ctrlKey << 18) | (e.altKey << 19) | (e.metaKey << 20);
    held.set(usage, modifiers);
    key(usage, true, modifiers);
};
canvas.onkeyup = e => {
    const usage = keys[e.code];
    if (held.has(usage)) { key(usage, false, held.get(usage)); held.delete(usage); }
};
function release() {
    for (const [usage, modifiers] of held) key(usage, false, modifiers);
    for (const button of buttons) pointer(button + "Up");
    held.clear();
    buttons.clear();
}
canvas.onpointercancel = release;
canvas.onblur = release;
window.onblur = release;
