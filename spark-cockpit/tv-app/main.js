// Spark cockpit TV: resizable desktop windows, with an optional fullscreen kiosk.
const { app, BrowserWindow, screen, powerSaveBlocker, Menu, session } = require('electron');
const fs = require('fs');
const path = require('path');

function arg(name) {
  return process.argv.find(x => x.startsWith(`--${name}=`))?.slice(name.length + 3);
}

let cfg = {};
try { cfg = JSON.parse(fs.readFileSync(path.join(__dirname, 'config.json'), 'utf8')); } catch { /* optional */ }

const SHOT = arg('shot');
const KIOSK = process.argv.includes('--kiosk') && !SHOT;
const PRESENTATION = process.argv.includes('--presentation');
const WINDOW_OPTIONS = {
  style: arg('style') || cfg.style || 'terminal',
  canvas: arg('canvas') || cfg.canvas,
  display: arg('display') ?? cfg.display,
};
const TARGETS = {
  'dgx-spark': { name: 'DGX Spark', url: process.env.COCKPIT_URL || cfg.url || 'http://localhost:8765', side: 1 },
  'blue-zone': { name: 'Blue Zone', url: process.env.BLUE_ZONE_COCKPIT_URL || cfg.blueZoneUrl, side: 0 },
};

function launchOptions() {
  const target = arg('target');
  const url = arg('url');
  const keys = target || url || SHOT || KIOSK || !TARGETS['blue-zone'].url
    ? [target || 'dgx-spark'] : Object.keys(TARGETS);
  return keys.map(key => {
    const entry = Object.hasOwn(TARGETS, key) ? TARGETS[key] : null;
    if (!entry) throw new Error('Use --target=dgx-spark or --target=blue-zone.');
    if (!url && !entry.url) throw new Error('Set blueZoneUrl in config.json or pass --url for Blue Zone.');
    const base = new URL(url || entry.url);
    if (!['http:', 'https:'].includes(base.protocol)) throw new Error('Cockpit URLs must use HTTP or HTTPS.');
    const side = TARGETS['blue-zone'].url ? entry.side : 0;
    return { ...WINDOW_OPTIONS, name: entry.name, side, base: base.href.replace(/\/+$/, ''), kiosk: KIOSK, presentation: PRESENTATION };
  });
}

// Keep the Chromium footprint small: no background services, updates, sync or hardware-accelerated media.
for (const sw of ['disable-background-networking', 'disable-component-update', 'disable-sync', 'no-pings', 'disable-breakpad', 'disable-default-apps', 'disable-extensions',
  'disable-domain-reliability', 'no-default-browser-check', 'metrics-recording-only', 'mute-audio', 'disable-renderer-backgrounding']) app.commandLine.appendSwitch(sw);
app.commandLine.appendSwitch('disable-features', 'Translate,MediaRouter,OptimizationHints,AutofillServerCommunication,CalculateNativeWinOcclusion,HardwareMediaKeyHandling');
app.commandLine.appendSwitch('js-flags', '--max-old-space-size=192');
if (SHOT) app.commandLine.appendSwitch('disable-gpu-shader-disk-cache');
app.setAppUserModelId('spark-cockpit-tv');

const launches = launchOptions();
const primary = !!SHOT || app.requestSingleInstanceLock({ launches });
if (!primary) app.quit();

function pickDisplay(display) {
  const all = screen.getAllDisplays();
  if (display !== undefined && display !== 'largest' && all[+display]) return all[+display];
  return all.reduce((a, b) => (b.size.width * b.size.height > a.size.width * a.size.height ? b : a));
}

const windows = new Map();
const dashboardFiles = new Map();
let cockpitSession;
let blocker;

function dashboardSession(page) {
  dashboardFiles.set(page.origin + page.pathname, 'tv.html');
  dashboardFiles.set(new URL('common.js', page).href, 'common.js');
  if (cockpitSession) return cockpitSession;
  cockpitSession = session.fromPartition(SHOT ? 'spark-cockpit-shot' : 'persist:spark-cockpit-tv');
  for (const scheme of ['http', 'https']) {
    cockpitSession.protocol.handle(scheme, async request => {
      const url = new URL(request.url);
      const response = await cockpitSession.fetch(request, { bypassCustomProtocolHandlers: true });
      if (request.method !== 'GET' || !response.ok) return response;
      // Use the checked-out UI on the live cockpit origin. Its API requests still go to that cockpit.
      const file = dashboardFiles.get(url.origin + url.pathname);
      if (!file) return response;
      response.body?.cancel().catch(() => {});
      return new Response(fs.readFileSync(path.join(__dirname, '..', 'web', file)), {
        headers: {
          'Content-Type': file === 'tv.html' ? 'text/html; charset=utf-8' : 'application/javascript; charset=utf-8',
          'Cache-Control': 'no-store',
        },
      });
    });
  }
  return cockpitSession;
}

function create(options, retile = false) {
  const { base, canvas, display, kiosk, name, side, style, presentation } = options;
  const key = JSON.stringify([name, base, kiosk]);
  const [sw, sh] = (arg('size') || '1920x1080').split('x').map(Number);
  const d = pickDisplay(display);
  const area = d.workArea;
  const half = Math.floor(area.width / 2);
  const bounds = SHOT ? { width: sw, height: sh, useContentSize: true }
    : kiosk ? { ...d.bounds, frame: false, kiosk: true, fullscreen: true }
    : { x: area.x + half * side, y: area.y, width: side ? area.width - half : half,
      height: area.height, minWidth: Math.min(420, half), minHeight: Math.min(300, area.height) };
  const { x, y, width, height } = bounds;
  const existing = windows.get(key);
  if (existing) {
    const { win: open, setPresentation } = existing;
    if (open.isMinimized()) open.restore();
    if (retile && !kiosk) {
      const snap = () => open.setBounds({ x, y, width, height });
      if (open.isFullScreen()) {
        open.once('leave-full-screen', snap);
        open.setFullScreen(false);
      } else {
        if (open.isMaximized()) open.unmaximize();
        snap();
      }
    }
    setPresentation(presentation);
    open.focus();
    return;
  }

  const page = new URL(base + '/tv');
  page.searchParams.set('style', style);
  page.searchParams.set('name', name);
  if (canvas) page.searchParams.set('canvas', canvas);
  if (presentation) page.searchParams.set('presentation', '1');
  const title = `${name} | Spark Cockpit TV`;
  const win = new BrowserWindow({
    ...bounds, show: false, backgroundColor: '#0b0e10', autoHideMenuBar: true, title,
    webPreferences: { session: dashboardSession(page), sandbox: true, contextIsolation: true, nodeIntegration: false,
      devTools: !!SHOT, spellcheck: false, backgroundThrottling: false, webSecurity: true },
  });
  // On Windows the initial size can use the primary monitor's DPI. Apply the half-screen bounds after placement.
  if (!SHOT && !kiosk) win.setBounds({ x, y, width, height });
  win.show();
  windows.set(key, { win, setPresentation });
  win.on('page-title-updated', e => e.preventDefault());
  if (!SHOT && blocker === undefined) blocker = powerSaveBlocker.start('prevent-display-sleep');

  let waiting = false;
  function waitingPage() {
    if (win.isDestroyed() || waiting) return;
    waiting = true;
    win.loadFile(path.join(__dirname, 'waiting.html'), { query: { url: page.href, base, name } }).catch(() => { waiting = false; });
  }
  function load() {
    win.loadURL(page.href).catch(error => {
      if (error.code !== 'ERR_ABORTED') waitingPage();
    });
  }
  function setPresentation(enabled) {
    if (page.searchParams.has('presentation') === enabled) return;
    if (enabled) page.searchParams.set('presentation', '1'); else page.searchParams.delete('presentation');
    waiting = false;
    load();
  }

  win.webContents.on('did-fail-load', (_e, code, _desc, url, isMain) => {
    if (isMain && code !== -3 && !url.startsWith('file:')) waitingPage();
  });
  win.webContents.on('did-navigate', (_e, url, status) => {
    waiting = url.startsWith('file:');
    if (status >= 400 && !waiting) waitingPage();
  });
  win.webContents.on('did-navigate-in-page', (_e, url, isMain) => {
    if (!isMain) return;
    const current = new URL(url);
    if (current.origin !== page.origin || current.pathname !== page.pathname) return;
    if (current.searchParams.get('presentation') === '1') page.searchParams.set('presentation', '1');
    else page.searchParams.delete('presentation');
  });
  win.webContents.on('render-process-gone', () => { waiting = false; waitingPage(); });
  win.on('unresponsive', waitingPage);
  win.webContents.on('before-input-event', (e, i) => {
    if (i.type !== 'keyDown') return;
    if (i.key === 'F5') {
      e.preventDefault();
      if (waiting) {
        waiting = false;
        load();
      } else {
        win.webContents.reloadIgnoringCache();
      }
    } else if (i.key === 'F11') {
      e.preventDefault();
      if (win.isKiosk()) {
        win.setKiosk(false);
        win.setFullScreen(false);
      } else {
        win.setFullScreen(!win.isFullScreen());
      }
    } else if (i.key.toLowerCase() === 'q' && (i.control || i.meta)) {
      e.preventDefault();
      app.quit();
    }
  });
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.webContents.on('will-navigate', (e, url) => {
    if (new URL(url).origin !== page.origin) e.preventDefault();
  });

  if (SHOT) {
    async function captureWhenReady() {
      try {
        if (!win.webContents.isLoadingMainFrame() && await win.webContents.executeJavaScript('window.__ready && window.__ready()')) {
          const img = await win.webContents.capturePage();
          fs.writeFileSync(SHOT, img.toPNG());
          console.log(`wrote ${SHOT} ${img.getSize().width}x${img.getSize().height}`);
          app.quit();
          return;
        }
      } catch { /* page not ready yet */ }
      setTimeout(captureWhenReady, 500);
    }
    setTimeout(() => { console.error('timed out waiting for the page'); app.exit(2); }, 60000);
    load();
    setTimeout(captureWhenReady, 500);
    return;
  }

  const watchdog = setInterval(async () => {
    if (waiting || win.isDestroyed()) return;
    try {
      const last = await win.webContents.executeJavaScript('window.__lastUpdate || 0');
      if (last && Date.now() - last > 90000) waitingPage();
    } catch { waitingPage(); }
  }, 30000);
  win.on('closed', () => {
    clearInterval(watchdog);
    windows.delete(key);
  });
  load();
}

if (primary) {
  app.whenReady().then(() => {
    Menu.setApplicationMenu(null);
    launches.forEach(options => create(options));
  });
  app.on('second-instance', (_e, _argv, _cwd, data) => {
    data.launches?.forEach(options => create(options, data.launches.length > 1));
  });
  app.on('window-all-closed', () => {
    if (blocker !== undefined) powerSaveBlocker.stop(blocker);
    app.quit();
  });
}
