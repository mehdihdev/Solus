// Must stay the first import: refuses a packaged launch with debugging switches
// before anything else in main runs (ADR-041 amendment 2026-10-28).
import './packagedGuardBoot'
import {
  app,
  shell,
  dialog,
  BrowserWindow,
  globalShortcut,
  ipcMain,
  Menu,
  nativeImage,
  powerMonitor,
  protocol,
  screen,
  session,
  systemPreferences,
  Tray,
  type NativeImage
} from 'electron'
import { join } from 'path'
import { electronApp, optimizer, is } from '@electron-toolkit/utils'
import icon from '../../resources/icon.png?asset'
import dockIcon from '../../build/icon.png?asset'
import {
  WINDOW_CAPTION_COLOR_CHANNEL,
  WINDOW_CHROME_CHANNEL,
  applyCaptionColor,
  applyWindowChrome,
  titleBarOptions
} from './windowChrome'
import {
  FULL_MIN,
  WINDOW_SIZE_CHANNEL,
  WindowSizer,
  createRevealGate,
  createWindowSizeHandler
} from './windowSize'
import {
  awaitGithubCallback,
  awaitOAuthCallback,
  cancelActiveOAuth,
  INSTALL_OAUTH_TIMEOUT_MS,
  getConnectorRedirectUrl,
  getRedirectUrl
} from './oauthLoopback'
import {
  notifyProjectFolderChanged,
  startCompanion,
  stopCompanion,
  sendAccessToken,
  setCompanionProject,
  setCompanionUpListener,
  writeCredential
} from './companion'
import { createQuitTeardown } from './quitTeardown'
import { cloneRepo, cloneDeps, vscodeFolderUrl, type CloneInput } from './projectFolder'
import {
  folderLinkInput,
  linkProjectFolder,
  readRegistry,
  realLocalStateDeps,
  unlinkProjectFolder
} from './localState'
import { machineIdentity, realMachineIdentityDeps } from './machineIdentity'
import { isAllowedAppStoreUrl } from './appStoreUrl'
import { isAllowedCheckoutEntryUrl } from './billingUrl'
import { realSolChatCacheDeps, solChatCacheIpc } from './solChatCache'
import { preferencesIpc, realPreferencesStoreDeps } from './preferencesStore'
import { startMachineReporter, type MachineReporter, type SharedPreferences } from './machineReport'
import { HardwareLocalStore } from './hardwareLocalState'
import { HardwareSources, authorizeHardwareScope, readHardwareSource } from './hardwareSources'
import { resolveApiBaseUrl } from '../renderer/src/lib/cspConnect'
import { openCheckoutWindow, isCheckoutWindow } from './checkoutWindow'
import { isFromWindow } from './senderGate'
import { openContactSales } from './contactSales'
import { externalOpenHandler } from './externalUrl'
import {
  createSolBrowserWindow,
  createSolWindowManager,
  registerSolIpcHandlers,
  type SolState,
  type SolWindowManager
} from './sol-window/solWindow'
import { createSolSettings } from './solSettings'
import { startDrive, type DriveHandle } from './drive/driveWiring'
import { createScreenCapture, realScreenCaptureDeps, type Rect } from './capture/screenCapture'
import { createSummonShot, summonShotMaxLatencyMs } from './capture/summonShot'
import { createTray, paintDot, type SolTray } from './tray'
import {
  detectPlatformBasics,
  isSystemSettingsUrl,
  staticCapabilities
} from './platform/capabilities'
import { enableShortcutPortal } from './hotkeys/globalHotkeys'
import { installBenchMedia } from './media/benchMedia'
import { applyFakeCapture, isRegularFile } from './media/fakeCapture'
import { startHotkeys, type HotkeysHandle, type HotkeyStatus, type KeyHookLoad } from './hotkeys'
import { createKeyHookThread, loadKeyHook } from './hotkeys/keyHook'
import createKeyHookWorker from './hotkeys/keyHook.worker?nodeWorker'
import { watchHotkeyRecovery } from './hotkeys/recovery'
import { realExtensionFs } from './extensions/extensionFs'
import {
  createExtProtocolHandler,
  EXT_SCHEME,
  EXT_SCHEME_PRIVILEGES
} from './extensions/extProtocol'
import {
  closeExtensionWindowsOnSignOut,
  createExtensionBrowserWindow,
  createExtensionWindowManager,
  type ExtensionWindowManager
} from './extensions/extensionWindow'
import { createExtensionsIpc, registerExtensionsIpc } from './extensions/extensionsIpc'
import { realNetProxyDeps } from './extensions/netProxy'
import { mkdirSync } from 'node:fs'
import { writeFile } from 'node:fs/promises'
import { arch, homedir, hostname, platform } from 'node:os'
import { pathToFileURL } from 'node:url'
import { guardStdio } from './stdioGuard'
import { bootDiagnostics, resolveSentryConfig } from './diagnostics/boot'
import { isAppRendererUrl } from './diagnostics/diagnosticsIpc'
import { loadSentrySink } from './diagnostics/sentrySink'
import { registerMcpRuntime } from './mcpRuntime/wiring'
import { registerFreecadAddon } from './freecadAddon/wiring'
import { PdfFiles } from './documents/pdfFiles'
import { DOCUMENT_CHANNELS } from './documents/pdfFiles.types'
import { removeOldPrints } from './documents/oldPrints'
import { printPdf } from './documents/printPdf'

// SOLUSDEV-326: a closed stdout/stderr (launching terminal gone) must not turn
// console output into an uncaught EPIPE.
guardStdio([process.stdout, process.stderr])
// SOLUSDEV-311: error reporting first — crash handlers are live before
// anything below can throw (docs/architecture/desktop-error-handling.md).
const diagnostics = bootDiagnostics({
  app,
  proc: process,
  ipcMain,
  showErrorBox: (title, body) => dialog.showErrorBox(title, body),
  homeDir: homedir(),
  isDev: is.dev,
  ensureDir: (path) => mkdirSync(path, { recursive: true }),
  loadSentry: loadSentrySink,
  sentry: resolveSentryConfig(process.env, import.meta.env, is.dev)
})

enableShortcutPortal(
  app.commandLine,
  detectPlatformBasics(process.env, process.platform, process.arch)
)
applyFakeCapture(app.commandLine, {
  isPackaged: app.isPackaged,
  env: process.env,
  isFile: isRegularFile
})

// Extensions (SOLUSDEV-235 / ADR-035 §1): the read-only solus-ext:// origin the
// sandboxed frames load their bundles from. A privileged scheme MUST be declared
// before app ready; the handler is installed after (see whenReady below).
protocol.registerSchemesAsPrivileged([{ scheme: EXT_SCHEME, privileges: EXT_SCHEME_PRIVILEGES }])

/** Open a Stripe Checkout / billing-portal URL in the system browser, refusing
 *  anything that isn't one of the Stripe-hosted surfaces our API returns
 *  (see billingUrl.ts — buy.stripe.com Payment Links are attacker-creatable). */
async function openBillingUrl(url: string): Promise<{ ok: boolean }> {
  if (!isAllowedCheckoutEntryUrl(url)) return { ok: false }
  await shell.openExternal(url)
  return { ok: true }
}

/** SOLUSDEV-168: a hosted MCP add-on's vendor App Store page. Its own narrow
 *  host allowlist rather than a reuse of the billing one — different vendor,
 *  different trust decision, and neither should widen the other. */
async function openAppStoreUrl(url: string): Promise<{ ok: boolean }> {
  if (!isAllowedAppStoreUrl(url)) return { ok: false }
  await shell.openExternal(url)
  return { ok: true }
}

// The app's own renderer window — the only legitimate sender for privileged
// IPC (billing), and the parent for the checkout window.
let mainWindow: BrowserWindow | null = null
// SOLUSDEV-323: compact signed-out window ↔ full workspace, and the reveal gate.
let mainWindowSizer: WindowSizer | null = null
let mainWindowReveal: { ready: () => void; sized: () => void } | null = null
/** How long a fresh window waits for the page's first size before showing anyway. */
const FIRST_SIZE_WAIT_MS = 700
// Extension windows (SOLUSDEV-235): closed on sign-out and with the main window.
let extensionWindows: ExtensionWindowManager | null = null
let hardwareSources: HardwareSources | null = null
// SOLUSDEV-320: tells the API which machine the member runs on and mirrors the
// shared-flagged preferences; fed by bridge:token / bridge:project / companion up.
let machineReporter: MachineReporter | null = null
// SOL window / tray / hotkeys (SOLUSDEV-252 S3): torn down on before-quit.
let solWindows: SolWindowManager | null = null
let solTray: SolTray | null = null
let hotkeys: HotkeysHandle | null = null
const keyHookThread = createKeyHookThread(() => createKeyHookWorker({}))
let quitting = false
/** How long a quit waits for the key hook's thread to answer. */
const KEY_HOOK_QUIT_LIMIT_MS = 1_000
// SOLUSDEV-319 drive slice 3: setting, availability, outline, quiet period.
let drive: DriveHandle | null = null

/**
 * The ~/.solus project registry (SOLUSDEV-166 / ADR-034): the durable
 * machine-local project→folder links the companion's workspace derives from.
 * All three channels carry private machine paths, so — like billing and
 * bridge — only the app's own renderer may invoke them. Inputs are untrusted:
 * folderLinkInput picks only the known fields, and linkProjectFolder
 * re-validates id and path before any write. A successful link/unlink of the
 * ACTIVE project respawns the companion so SOLUS_COMPANION_WORKSPACE picks up
 * the change.
 */
function registerFolderRegistryHandlers(): void {
  ipcMain.handle('folder:link', (event, projectId: unknown, link: unknown) => {
    if (!isMainRendererSender(event) || typeof projectId !== 'string') return { ok: false }
    const input = folderLinkInput(link)
    if (input === null) return { ok: false }
    const ok = linkProjectFolder(projectId, input, realLocalStateDeps)
    if (ok) {
      notifyProjectFolderChanged(projectId)
      drive?.refresh() // any project's link can change drive availability
    }
    return { ok }
  })
  ipcMain.handle('folder:unlink', (event, projectId: unknown) => {
    if (!isMainRendererSender(event) || typeof projectId !== 'string') return { ok: false }
    const ok = unlinkProjectFolder(projectId, realLocalStateDeps)
    if (ok) {
      notifyProjectFolderChanged(projectId)
      drive?.refresh()
    }
    return { ok }
  })
  ipcMain.handle('folder:links', (event) =>
    isMainRendererSender(event) ? readRegistry(realLocalStateDeps).registry.projects : {}
  )
  // This machine's identity for local-folder sources (SOLUSDEV-249): the
  // companion's instance id (~/.solus/companion_id, created here the same way
  // when the desktop runs first) plus the hostname. An unwritable home yields
  // null — the renderer then says the folder cannot be linked to the graph.
  ipcMain.handle('folder:machine', (event) => {
    if (!isMainRendererSender(event)) return null
    try {
      return machineIdentity(realMachineIdentityDeps)
    } catch {
      return null
    }
  })
}

/** The machine-local SOL chat cache (~/.solus, ADR-034 Layer 1 — SOLUSDEV-233).
 *  Ids and sizes are re-validated inside solChatCache; content is an opaque
 *  JSON string the renderer owns. */
function registerSolChatCacheHandlers(): void {
  const deps = realSolChatCacheDeps
  ipcMain.handle('solchat:read', (event, projectId: unknown, conversationId: unknown) =>
    solChatCacheIpc.read(isMainRendererSender(event), projectId, conversationId, deps)
  )
  ipcMain.handle(
    'solchat:write',
    (event, projectId: unknown, conversationId: unknown, content: unknown) =>
      solChatCacheIpc.write(isMainRendererSender(event), projectId, conversationId, content, deps)
  )
  ipcMain.handle('solchat:remove', (event, projectId: unknown, conversationId: unknown) =>
    solChatCacheIpc.remove(isMainRendererSender(event), projectId, conversationId, deps)
  )
  ipcMain.handle('solchat:clear', (event) =>
    solChatCacheIpc.clear(isMainRendererSender(event), deps)
  )
}

/** The user's engineering preferences, ~/.solus/preferences.json (ADR-034 as
 *  amended 2026-09-06 — SOLUSDEV-244 / HOME H3). Shape, caps and the
 *  newer-schema rule are enforced inside preferencesStore; the renderer's copy
 *  is re-parsed there, never trusted. */
function registerPreferencesHandlers(): void {
  const deps = {
    ...realPreferencesStoreDeps,
    onShared: (shared: SharedPreferences) => machineReporter?.sendPreferences(shared)
  }
  ipcMain.handle('prefs:read', (event) => preferencesIpc.read(isMainRendererSender(event), deps))
  ipcMain.handle('prefs:write', (event, document: unknown) =>
    preferencesIpc.write(isMainRendererSender(event), document, deps)
  )
}

/** Save and Print for the PDF viewer (SOLUSDEV-341): the main window's top frame only. */
function registerDocumentHandlers(): void {
  removeOldPrints(app.getPath('temp')).catch((error: unknown) =>
    console.warn('[documents] old print folders were not removed:', error)
  )
  const files = new PdfFiles({
    chooseSavePath: async (suggested) => {
      if (mainWindow === null) return null
      const picked = await dialog.showSaveDialog(mainWindow, {
        defaultPath: join(app.getPath('documents'), suggested),
        filters: [{ name: 'PDF', extensions: ['pdf'] }]
      })
      return picked.canceled || !picked.filePath ? null : picked.filePath
    },
    writeFile: (path, bytes) => writeFile(path, bytes),
    printPdf
  })
  const allowed = (event: Electron.IpcMainInvokeEvent): boolean =>
    isMainRendererSender(event) && event.senderFrame === mainWindow?.webContents.mainFrame
  ipcMain.handle(DOCUMENT_CHANNELS.save, (event, title: unknown, pdf: unknown) =>
    files.save(allowed(event), title, pdf)
  )
  ipcMain.handle(DOCUMENT_CHANNELS.print, (event, pdf: unknown) => files.print(allowed(event), pdf))
}

/** Private source authority stays in MAIN. The renderer gets portable references;
 * membership is independently verified against the configured API for each operation. */
function registerHardwareSourceHandlers(): void {
  const sources = new HardwareSources({
    store: new HardwareLocalStore(app.getPath('home')),
    authorize: (token, projectId, signal) =>
      authorizeHardwareScope(
        token,
        projectId,
        signal,
        resolveApiBaseUrl(import.meta.env.VITE_API_BASE_URL)
      ),
    readFile: readHardwareSource,
    pickFile: async () => {
      if (mainWindow === null) return null
      const picked = await dialog.showOpenDialog(mainWindow, {
        title: 'Choose hardware configuration',
        properties: ['openFile', 'dontAddToRecent'],
        filters: [
          { name: 'Hardware configuration', extensions: ['json', 'yaml', 'yml', 'toml', 'py'] },
          { name: 'Firmware source', extensions: ['ino', 'c', 'cc', 'cpp', 'h', 'hpp'] }
        ]
      })
      return picked.canceled || picked.filePaths.length !== 1 ? null : picked.filePaths[0]
    },
    confirmDigestChange: async ({ displayName, previousDigest, contentSha256 }) => {
      if (mainWindow === null) return false
      const result = await dialog.showMessageBox(mainWindow, {
        type: 'question',
        title: 'Review changed hardware configuration',
        message: `Use the changed ${displayName}?`,
        detail: `Previous SHA-256: ${previousDigest}\nSelected SHA-256: ${contentSha256}\nThe changed contents require a new hardware proposal before they can be applied.`,
        buttons: ['Cancel', 'Use selected file'],
        defaultId: 0,
        cancelId: 0,
        noLink: true
      })
      return result.response === 1
    }
  })
  hardwareSources = sources
  const allowed = (event: Electron.IpcMainInvokeEvent): boolean =>
    isMainRendererSender(event) && event.senderFrame === mainWindow?.webContents.mainFrame
  ipcMain.handle('hardware:sources:list', (event) => sources.list(allowed(event)))
  ipcMain.handle('hardware:sources:pick', (event, input: unknown) =>
    sources.pick(allowed(event), input)
  )
  ipcMain.handle('hardware:sources:recheck', (event, input: unknown) =>
    sources.recheck(allowed(event), input)
  )
}

/** Extensions (SOLUSDEV-235 / EXT-05, ADR-035): serve installed bundles + dev
 *  folders read-only over solus-ext://, and wire the install / dev-mode /
 *  window / network-proxy invokes. Every channel is sender-gated; every
 *  decision (ids, hashes, sizes, origins, addresses) lives in main/extensions
 *  where it is unit-tested against injected fs/net surfaces. Called after app
 *  ready — the scheme itself is declared privileged at module load above. */
function registerExtensionHandlers(): void {
  protocol.handle(EXT_SCHEME, createExtProtocolHandler(realExtensionFs))
  const windows = createExtensionWindowManager(createExtensionBrowserWindow)
  extensionWindows = windows
  registerExtensionsIpc(
    ipcMain,
    {
      isMainRenderer: isMainRendererSender,
      // SEC-M3: extension windows host the same trusted renderer and need the
      // runtime channels; the manager admits only windows it created.
      isExtensionWindow: (event) => windows.isSender(event.sender)
    },
    createExtensionsIpc({ fs: realExtensionFs, net: realNetProxyDeps, windows })
  )
}

/** True when the invoke came from the app's own renderer, not some other
 *  webContents that gained IPC reach. The decision itself lives in
 *  `senderGate.ts`, where it can be tested. */
function isMainRendererSender(event: Electron.IpcMainInvokeEvent): boolean {
  return isFromWindow(event.sender, mainWindow)
}

/** The Solus renderer's own URL base: the dev server, or the packaged index.html. */
function rendererBase(): string {
  const devUrl = process.env['ELECTRON_RENDERER_URL']
  return is.dev && devUrl ? devUrl : pathToFileURL(join(__dirname, '../renderer/index.html')).href
}

/** Diagnostics admit any Solus app window (main, SOL, overlay, extension host —
 *  one bundle) from its top frame, never the checkout window, a subframe, or a
 *  page that navigated away. */
function isAppWindowSender(event: { sender: unknown; senderFrame?: unknown }): boolean {
  const contents = event.sender as Electron.WebContents
  const win = BrowserWindow.fromWebContents(contents)
  return (
    win !== null &&
    !isCheckoutWindow(win) &&
    event.senderFrame === contents.mainFrame &&
    isAppRendererUrl(contents.getURL(), rendererBase())
  )
}

/** The SOL channels admit the main renderer OR the SOL window's own renderer
 *  (the same trusted bundle at #/sol-window); the checkout window stays out. */
function isSolSender(event: Electron.IpcMainInvokeEvent): boolean {
  return isMainRendererSender(event) || (solWindows?.isSender(event.sender) ?? false)
}

const TRAY_ICON_PX = 22

/** What the hook loader answers while the setting is off: no hook, and the
 *  status line says why (§7 — the consent surface for a global keyboard hook). */
const HOTKEYS_OFF: KeyHookLoad = {
  hook: null,
  state: { status: 'unavailable', message: 'Hold-Ctrl gestures are turned off in Settings.' }
}

/**
 * SOL window, screen capture, tray and global hotkeys (SOLUSDEV-252 S3 —
 * docs/architecture/sol-window.md §2, §6, §7; wireflow §A, §E). Settings →
 * capture → window manager → tray → hotkeys. Every platform-touching piece
 * degrades with a plain-language message rather than throwing: the app must
 * boot on a box with no hook, no indicator host and no capture.
 */
/** SOLUSDEV-318: open a capability's own OS settings pane — allowlisted, never a renderer URL. */
function openSystemSettingsPane(url: string | undefined): void {
  if (!url || !isSystemSettingsUrl(url)) return
  shell.openExternal(url).catch((err: unknown) => {
    console.warn('[sol] could not open the system settings pane', err)
  })
}

function startSol(): void {
  const basics = detectPlatformBasics(process.env, process.platform, process.arch)
  const settings = createSolSettings(realLocalStateDeps)
  const capture = createScreenCapture({
    ...realScreenCaptureDeps(basics),
    // §7 "off means no capture ever": gated inside captureRegion, not per caller.
    isEnabled: () => settings.get().screenIntelligence
  })
  // SOLUSDEV-324: the picture taken at summon, for the next turn only.
  const summonShot = createSummonShot({
    capture,
    cursor: () => screen.getCursorScreenPoint(),
    maxLatencyMs: summonShotMaxLatencyMs(process.platform)
  })
  let hotkeyStatus: HotkeyStatus | null = null
  let lastRegionRefused = false
  const state = (): SolState => {
    const { screenIntelligence, hotkeys: hotkeysEnabled } = settings.get()
    return {
      screenIntelligence,
      hotkeysEnabled,
      capture: capture.capability(),
      hotkeys: hotkeyStatus,
      lastRegionRefused
    }
  }
  const windows = createAppSolWindows()
  solWindows = windows
  windows.setSummonCapture(summonShot)
  const publish = (): void => {
    const snapshot = state()
    windows.pushState(snapshot)
    solTray?.update(snapshot)
  }
  let hotkeysOn = settings.get().hotkeys
  settings.onChange((next) => {
    if (next.screenIntelligence) lastRegionRefused = false
    else summonShot.clear()
    if (next.hotkeys !== hotkeysOn) {
      hotkeysOn = next.hotkeys
      runHotkeys()
    }
    publish()
  })
  registerSolIpcHandlers(
    ipcMain,
    {
      windows,
      settings,
      state,
      openCaptureSettings: () => openSystemSettingsPane(capture.capability().settingsUrl),
      // Re-checked at take time: off means no pixels, whatever is held.
      takeScreen: () => {
        const shot = summonShot.take()
        return settings.get().screenIntelligence ? shot : null
      }
    },
    isSolSender
  )

  drive = startDrive({
    ipc: ipcMain,
    settings,
    windows,
    isAllowedSender: isSolSender,
    isMainSender: isMainRendererSender
  })

  startSolTray(basics, settings, windows)

  // A closed loop: capture (setting on) → open + region; setting off → the
  // capture answers `disabled` and the window opens with the one-line refusal
  // (§7 "off means no capture ever"). Nothing pixel-shaped is logged or persisted.
  const onRegion = async (region: Rect): Promise<void> => {
    const result = await capture.captureRegion(region)
    windows.open()
    if ('reason' in result) {
      lastRegionRefused = result.reason === 'disabled'
      if (!lastRegionRefused) console.warn(`[sol] region capture skipped: ${result.reason}`)
      publish()
      return
    }
    lastRegionRefused = false
    publish()
    windows.pushRegion({
      pngBase64: result.png.toString('base64'),
      contextPngBase64: result.contextPng.toString('base64'),
      width: result.width,
      height: result.height,
      source: result.window,
      capturedAt: Date.now()
    })
  }

  // Boot and every flip of the hotkeys setting go through here: stop what runs,
  // then start again — with no hook at all while the setting is off.
  function runHotkeys(): void {
    if (quitting) return // a wake or a settings change must not restart them mid-teardown
    restartSolHotkeys(basics, settings, windows, onRegion, (status) => {
      hotkeyStatus = status
      publish()
    })
  }

  runHotkeys()
  publish()

  watchSolHotkeys(
    state,
    publish,
    runHotkeys,
    () => settings.get().hotkeys && hotkeyStatus?.hook.status === 'needs-permission'
  )
}

/** A late Accessibility grant or a sleep must not leave double-Ctrl dead until a
 *  relaunch; a grant made in System Settings also clears its status line. */
function watchSolHotkeys(
  state: () => SolState,
  publish: () => void,
  restart: () => void,
  hookMissingPermission: () => boolean
): void {
  let published = JSON.stringify(state())
  watchHotkeyRecovery({
    platform: process.platform,
    isTrusted: () => systemPreferences.isTrustedAccessibilityClient(false),
    hookMissingPermission,
    restart,
    refresh: () => {
      const next = JSON.stringify(state())
      if (next !== published) publish()
      published = next
    },
    onWake: (cb) => {
      powerMonitor.on('resume', cb)
      powerMonitor.on('unlock-screen', cb)
    },
    setInterval,
    clearInterval: (handle) => clearInterval(handle as ReturnType<typeof setInterval>)
  })
}

/** Preferred main-window size, clamped to the primary display's work area so a
 *  small laptop screen still gets a window that fits. */
const PREFERRED_WINDOW = { width: 1440, height: 900 } as const
const WINDOW_SCREEN_MARGIN = 40

function initialWindowSize(): { width: number; height: number } {
  const { width, height } = screen.getPrimaryDisplay().workAreaSize
  return {
    width: Math.min(PREFERRED_WINDOW.width, width - WINDOW_SCREEN_MARGIN),
    height: Math.min(PREFERRED_WINDOW.height, height - WINDOW_SCREEN_MARGIN)
  }
}

function createWindow(): void {
  // Create the browser window.
  mainWindow = new BrowserWindow({
    ...initialWindowSize(),
    minWidth: FULL_MIN.width,
    minHeight: FULL_MIN.height,
    show: false,
    // SOLUSDEV-323: the theme's dark ground behind the page while the window grows.
    backgroundColor: '#0A0C0F',
    autoHideMenuBar: true,
    // SOLUSDEV-235/326: the renderer owns the title row (project pill). The native
    // bar collapses to the controls inside that 44px row: the macOS traffic lights,
    // or the Windows caption buttons overlaid on its right end.
    ...titleBarOptions(process.platform),
    ...(process.platform === 'linux' ? { icon } : {}),
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      sandbox: false
    }
  })
  const win = mainWindow

  mainWindowSizer = new WindowSizer(win, {
    platform: process.platform,
    workArea: (bounds) => screen.getDisplayMatching(bounds).workArea,
    defaultFull: initialWindowSize
  })
  const reveal = createRevealGate(() => {
    if (!win.isDestroyed()) win.show()
  }, FIRST_SIZE_WAIT_MS)
  mainWindowReveal = reveal
  win.on('ready-to-show', () => {
    reveal.ready()
  })
  win.on('closed', () => {
    if (mainWindow === win) {
      mainWindow = null
      mainWindowSizer = null
      mainWindowReveal = null
      hardwareSources?.setToken(null)
      hardwareSources?.setProject(null)
      machineReporter?.setToken(null)
      machineReporter?.setProject(null)
    }
    // No main window → no session to host an extension bridge under.
    extensionWindows?.closeAll()
  })

  // Renderer anchors reach the OS browser only over https (SOLUSDEV-235 / H2).
  win.webContents.setWindowOpenHandler(externalOpenHandler((url) => shell.openExternal(url)))
  // Security review (SOLUSDEV-323): the main window never leaves the Solus
  // renderer — its preload and privileged IPC must not reach another origin.
  // Anchored: `http://localhost:5173.evil.test` must not pass as the dev server.
  const keepInRenderer = (event: Electron.Event, url: string): void => {
    if (!isAppRendererUrl(url, rendererBase())) event.preventDefault()
  }
  win.webContents.on('will-navigate', keepInRenderer)
  win.webContents.on('will-redirect', keepInRenderer)

  // HMR for renderer base on electron-vite cli.
  // Load the remote URL for development or the local html file for production.
  if (is.dev && process.env['ELECTRON_RENDERER_URL']) {
    win.loadURL(process.env['ELECTRON_RENDERER_URL'])
  } else {
    win.loadFile(join(__dirname, '../renderer/index.html'))
  }
}

// Single instance (SOLUSDEV-154 / BRG-04): the companion supervisor assumes
// exactly one owner per user (pidfile takeover). A second launch hands off to
// the first and quits.
if (!app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', () => {
    const win = BrowserWindow.getAllWindows()[0]
    if (win) {
      if (win.isMinimized()) win.restore()
      win.focus()
    }
  })

  // This method will be called when Electron has finished
  // initialization and is ready to create browser windows.
  // Some APIs can only be used after this event occurs.
  app.whenReady().then(() => {
    // Windows taskbar identity — must match electron-builder's appId, not the
    // scaffold's 'com.electron' leftover (SOLUSDEV-233 logo work).
    electronApp.setAppUserModelId('com.solusforge.solus')

    // macOS DEV dock: without this the dock shows the Electron binary's own
    // icon — resources/icon.png only feeds Linux windows and packaged builds
    // (which get theirs from build/icon.png via electron-builder).
    if (process.platform === 'darwin') app.dock?.setIcon(dockIcon)
    installBenchMedia(session.defaultSession, ipcMain, {
      mainContents: () => mainWindow?.webContents ?? null,
      rendererBase
    })

    // Default open or close DevTools by F12 in development
    // and ignore CommandOrControl + R in production.
    // see https://github.com/alex8088/electron-toolkit/tree/master/packages/utils
    app.on('browser-window-created', (_, window) => {
      // Never wire dev shortcuts (F12 devtools) onto windows showing remote
      // content (the Stripe checkout window) — app windows only.
      if (!isCheckoutWindow(window)) optimizer.watchWindowShortcuts(window)
    })

    diagnostics.registerIpc({
      isAppSender: isAppWindowSender,
      isMainSender: (event) =>
        isFromWindow(event.sender, mainWindow) &&
        event.senderFrame === mainWindow?.webContents.mainFrame
    })

    registerProjectFolderHandlers()

    registerFolderRegistryHandlers()
    registerSolChatCacheHandlers()
    machineReporter = startMachineReporter({
      fetcher: globalThis.fetch,
      identity: () => machineIdentity(realMachineIdentityDeps),
      platform: () => ({ os: platform(), arch: arch(), hostname: hostname() }),
      now: Date.now,
      schedule: (fn, ms) => {
        const timer = setTimeout(fn, ms)
        return () => clearTimeout(timer)
      },
      apiBaseUrl: resolveApiBaseUrl(import.meta.env.VITE_API_BASE_URL)
    })
    setCompanionUpListener(() => machineReporter?.onCompanionUp())
    registerPreferencesHandlers()
    registerDocumentHandlers()
    registerHardwareSourceHandlers()

    registerExtensionHandlers()

    registerBillingHandlers()
    registerAppInfoHandlers()

    // The SOL window, tray and hotkeys (SOLUSDEV-252 S3); the window is the
    // CTR-06 host — the orb↔overlay wire is attached to it at creation.
    startSol()

    registerOAuthHandlers()

    registerCompanionHandlers()
    // SOLUSDEV-329: Python for local tools (mcp-fork-runtime.md §9) — main
    // window's own main frame only, like the other machine-path channels.
    registerMcpRuntime({
      ipcMain,
      isAllowed: (event) =>
        isMainRendererSender(event) && event.senderFrame === mainWindow?.webContents.mainFrame,
      window: () => mainWindow
    })

    // SOLUSDEV-331: FreeCAD add-on status/install/uninstall (settings.md) — same sender gate.
    registerFreecadAddon({
      ipcMain,
      isAllowed: (event) =>
        isMainRendererSender(event) && event.senderFrame === mainWindow?.webContents.mainFrame
    })

    startCompanion()

    createWindow()

    app.on('activate', function () {
      // On macOS it's common to re-create a window in the app when the
      // dock icon is clicked and there are no other windows open.
      if (BrowserWindow.getAllWindows().length === 0) createWindow()
    })
  })

  // Tear the companion's process tree down before quitting: hold the quit once,
  // stop (SIGTERM → 3 s grace → SIGKILL), then resume it.
  const teardown = createQuitTeardown(tearDown, () => app.quit())
  app.on('before-quit', (event) => {
    quitting = true
    hotkeys?.stop()
    hotkeys = null
    drive?.dispose()
    solTray?.destroy()
    solTray = null
    machineReporter?.stop()
    teardown(event)
  })
  // Also reached by the crash path's app.exit, which skips before-quit. A thread
  // stuck in native code cannot be ended and Node waits for it on exit, so the
  // process would never go away (SOLUSDEV-342). A crash relaunch is lost then.
  app.on('quit', () => {
    if (keyHookThread.busy()) process.kill(process.pid, 'SIGKILL')
  })
}

// Quit when all windows are closed, except on macOS. There, it's common
// for applications and their menu bar to stay active until the user quits
// explicitly with Cmd + Q.
app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit()
  }
})

// In this file you can include the rest of your app's specific main process
// code. You can also put them in separate files and require them here.

function startSolTray(
  basics: ReturnType<typeof detectPlatformBasics>,
  settings: ReturnType<typeof createSolSettings>,
  windows: SolWindowManager
): void {
  // Tray: the mark at tray size, and the same mark with the sees-screen dot.
  const trayOff = nativeImage
    .createFromPath(icon)
    .resize({ width: TRAY_ICON_PX, height: TRAY_ICON_PX })
  const size = trayOff.getSize()
  const trayOn = nativeImage.createFromBitmap(
    paintDot(trayOff.toBitmap(), size.width, size.height),
    size
  )
  solTray = createTray({
    basics,
    env: process.env,
    icons: { off: trayOff, on: trayOn },
    createTray: (image) => new Tray(image as NativeImage),
    buildMenu: (template) => Menu.buildFromTemplate(template),
    onOpen: () => windows.open(),
    onSetScreenIntelligence: (on) => settings.setScreenIntelligence(on),
    onSetHotkeys: (on) => settings.setHotkeys(on),
    onQuit: () => app.quit(),
    warn: (message) => console.warn(message)
  })
}

/** Stop the companion and give the hook's thread time to stop. If the thread is
 *  stuck the `quit` handler kills the process, so save the renderer's storage. */
async function tearDown(): Promise<void> {
  await Promise.allSettled([stopCompanion(), keyHookThread.idle(KEY_HOOK_QUIT_LIMIT_MS)])
  if (!keyHookThread.busy()) return
  console.warn('[sol] the key hook thread is stuck; the process will be killed at quit')
  session.defaultSession.flushStorageData()
}

function restartSolHotkeys(
  basics: ReturnType<typeof detectPlatformBasics>,
  settings: ReturnType<typeof createSolSettings>,
  windows: SolWindowManager,
  onRegion: (region: Rect) => Promise<void>,
  onStatus: (status: HotkeyStatus) => void
): void {
  hotkeys?.stop()
  hotkeys = null
  try {
    hotkeys = startHotkeys({
      capabilities: staticCapabilities(basics),
      globalShortcut,
      getCursor: () => screen.getCursorScreenPoint(),
      displayFor: (point) => screen.getDisplayNearestPoint(point),
      now: Date.now,
      scheduler: { setInterval, clearInterval },
      loadHook: (onState) =>
        settings.get().hotkeys
          ? loadKeyHook(basics, {
              thread: keyHookThread,
              onState,
              ...(process.platform === 'darwin'
                ? {
                    isTrustedAccessibilityClient: () =>
                      systemPreferences.isTrustedAccessibilityClient(false)
                  }
                : {})
            })
          : HOTKEYS_OFF,
      isQuiet: () => drive?.isQuiet() ?? false,
      onSummon: () => {
        windows.toggle()
        windows.pushSummoned(Date.now())
      },
      onRegion: (region) => void onRegion(region),
      onStatus,
      // SOLUS_DEBUG_GESTURE=1: cursor samples + evaluations (coordinates only).
      ...(process.env['SOLUS_DEBUG_GESTURE']
        ? { debug: (line: string) => console.warn(`[gesture] ${line}`) }
        : {})
    })
  } catch (error) {
    console.warn(`[sol] hotkeys unavailable: ${error instanceof Error ? error.message : 'unknown'}`)
  }
}

function registerProjectFolderHandlers(): void {
  // Local project folder (SOLUSDEV-164): pick an existing directory, clone a
  // repo into a chosen parent, or reveal a linked folder in the OS file manager.
  // The clone input is untrusted renderer data — cloneRepo validates it.
  ipcMain.handle('folder:pick', async () => {
    const result = await dialog.showOpenDialog({
      title: 'Select a project folder',
      buttonLabel: 'Select this folder',
      properties: ['openDirectory', 'createDirectory']
    })
    return result.canceled || result.filePaths.length === 0 ? null : result.filePaths[0]
  })
  ipcMain.handle('folder:reveal', async (_event, path: string) => {
    const error = await shell.openPath(path)
    return { ok: error === '' }
  })
  // Open the linked folder in VSCode via its vscode://file URL scheme. The
  // path is untrusted renderer data — vscodeFolderUrl validates and encodes
  // it; openExternal rejects when no vscode:// handler is installed.
  ipcMain.handle('folder:open-vscode', async (_event, path: unknown) => {
    const url = typeof path === 'string' ? vscodeFolderUrl(path) : null
    if (!url) return { ok: false }
    try {
      await shell.openExternal(url)
      return { ok: true }
    } catch {
      return { ok: false }
    }
  })
  ipcMain.handle('git:clone', (_event, input: CloneInput) => cloneRepo(input, cloneDeps))
}

/** Settings › About (SOLUSDEV-318): the app version. No arguments, no secrets. */
function registerAppInfoHandlers(): void {
  ipcMain.handle('app:version', (event) => (isMainRendererSender(event) ? app.getVersion() : null))
  // SOLUSDEV-323: each screen centres the macOS lights in its own header.
  ipcMain.on(WINDOW_CHROME_CHANNEL, (event, kind: unknown) => {
    if (!isMainRendererSender(event)) return
    applyWindowChrome(BrowserWindow.fromWebContents(event.sender), kind, process.platform)
  })
  // SOLUSDEV-326: Windows caption glyphs follow the theme's text colour.
  ipcMain.on(WINDOW_CAPTION_COLOR_CHANNEL, (event, color: unknown) => {
    if (!isMainRendererSender(event)) return
    applyCaptionColor(BrowserWindow.fromWebContents(event.sender), color, process.platform)
  })
  // SOLUSDEV-323: the screen names its size; main animates the main window to it.
  ipcMain.handle(
    WINDOW_SIZE_CHANNEL,
    createWindowSizeHandler({
      isMainSender: isMainRendererSender,
      sizer: () => mainWindowSizer,
      onSized: () => mainWindowReveal?.sized()
    })
  )
}

function registerBillingHandlers(): void {
  // Billing (SOLUSDEV-83 follow-up): open a Stripe-hosted Checkout / billing
  // portal URL (returned by our API) in the system browser. Only the app's
  // own renderer may invoke either billing channel.
  ipcMain.handle('billing:open-external', (event, url: string) =>
    isMainRendererSender(event) ? openBillingUrl(url) : { ok: false }
  )
  // Hosted MCP add-ons (SOLUSDEV-168): send the user to the vendor's App
  // Store to subscribe. Sender-gated like every other privileged channel.
  ipcMain.handle('hosted:open-store', (event, url: string) =>
    isMainRendererSender(event) ? openAppStoreUrl(url) : { ok: false }
  )
  // Enterprise "Contact sales" (SOLUSDEV-236): opens a fixed mailto; any
  // renderer-supplied args are ignored (the handler declares none).
  ipcMain.handle('billing:contact-sales', (event) =>
    openContactSales({
      open: (url) => shell.openExternal(url),
      isTrustedSender: () => isMainRendererSender(event)
    })
  )
  // Billing (SOLUSDEV-114): self-contained checkout — same Stripe URL, but in
  // a sandboxed in-app window that closes itself on the return redirect.
  ipcMain.handle('billing:open-checkout', (event, url: string) =>
    isMainRendererSender(event)
      ? openCheckoutWindow(url, mainWindow ?? undefined)
      : { status: 'blocked' }
  )
}

function registerOAuthHandlers(): void {
  // GitHub OAuth (loopback): the renderer asks for the redirect URL, builds the
  // Supabase authorize URL, then hands it back for the system-browser round-trip.
  ipcMain.handle('oauth:github:redirect-url', () => getRedirectUrl())
  ipcMain.handle('oauth:github:await', (_event, authorizeUrl: string) =>
    awaitGithubCallback(authorizeUrl)
  )

  // Connector OAuth (GitHub/GitLab/Onshape/…): a CONSTANT redirect URL, since
  // strict providers match the registered URI exactly. The nonce is the
  // backend's own OAuth state, echoed back by the provider.
  ipcMain.handle('oauth:connector:redirect-url', () => getConnectorRedirectUrl())
  // Sender-gated like the other credential-bearing channels: this one RESOLVES
  // WITH THE AUTHORIZATION CODE, so any other webContents that gained IPC reach
  // could open a provider consent screen and read the code out of the result.
  // The state check inside is a CSRF defence, not a caller check.
  // SOLUSDEV-216: a GitHub App install waits on an org owner, so the renderer
  // may ask for the longer install window; main owns the actual value.
  ipcMain.handle(
    'oauth:connector:await',
    (event, authorizeUrl: string, expectedState: string, options?: { install?: boolean }) =>
      isMainRendererSender(event)
        ? awaitOAuthCallback(
            authorizeUrl,
            expectedState,
            undefined,
            options?.install === true ? { timeoutMs: INSTALL_OAUTH_TIMEOUT_MS } : undefined
          )
        : Promise.reject(new Error('unauthorized sender'))
  )
  // Cancel seam (SOLUSDEV-165): closing the connect wizard mid-handshake
  // settles the parked flow now instead of leaving the loopback armed for
  // five minutes. Sender-gated like the await it cancels.
  ipcMain.handle('oauth:connector:cancel', (event) =>
    isMainRendererSender(event)
      ? cancelActiveOAuth()
      : Promise.reject(new Error('unauthorized sender'))
  )
}

function registerCompanionHandlers(): void {
  // Local bridge companion (BRG-04): spawn/supervise, and relay the renderer's
  // Supabase access token over stdin. Renderer input is untrusted — accept
  // only a string token or null (signout); never log it. Only the app's own
  // renderer may relay a token (credential-bearing, like bridge:license — L2).
  // A null token is sign-out: the extension windows go with the session.
  ipcMain.handle('bridge:token', (event, token: unknown) => {
    if (isMainRendererSender(event) && (typeof token === 'string' || token === null)) {
      const signedIn = typeof token === 'string' && token.length > 0
      // SOLUSDEV-324: the signed-out (or next) account never gets this screen.
      if (!signedIn) solWindows?.dropSummonCapture()
      sendAccessToken(token)
      hardwareSources?.setToken(token)
      machineReporter?.setToken(token)
      if (extensionWindows) closeExtensionWindowsOnSignOut(extensionWindows, token)
    }
  })
  // The project the companion serves. The bridge route is project-scoped, so
  // without this the companion has no URL to dial and stays idle. Renderer
  // input is untrusted: a string or null only, and companionWsUrl refuses any
  // id that is not a single safe path segment.
  ipcMain.handle('bridge:project', (event, projectId: unknown) => {
    if (isMainRendererSender(event) && (typeof projectId === 'string' || projectId === null)) {
      setCompanionProject(projectId)
      drive?.setProject(projectId)
      hardwareSources?.setProject(projectId)
      machineReporter?.setProject(projectId)
    }
  })
  // BYO-license capture (SOLUSDEV-102 / MCP-05): relay license credentials
  // to the companion's stdin. Renderer input is untrusted — writeCredential
  // validates shape; values are never logged, never persisted, and flow
  // renderer → preload → main → child stdin only. Only the app's own
  // renderer may invoke this channel (credential-bearing, like billing).
  ipcMain.handle('bridge:license', (event, server: unknown, secrets: unknown) =>
    isMainRendererSender(event)
      ? writeCredential(server, secrets)
      : { ok: false, error: 'unauthorized sender' }
  )
}

function createAppSolWindows(): SolWindowManager {
  return createSolWindowManager({
    createWindow: (bounds) =>
      createSolBrowserWindow(bounds, ipcMain, process.platform === 'linux' ? icon : undefined),
    screen,
    // The main window only (the manager adds the SOL window itself). Never the
    // checkout window (remote Stripe content) nor extension windows (third-party
    // bundles) — sol:state is for the app's own renderers (security M2).
    allWindows: () => (mainWindow ? [mainWindow] : []),
    appActive: () => BrowserWindow.getFocusedWindow() !== null,
    // macOS raises the main window when the pill hides; app.hide() returns to
    // the app the pill was summoned over instead (Windows/Linux need nothing).
    yieldFocus: () => {
      if (process.platform === 'darwin') app.hide()
    }
  })
}
