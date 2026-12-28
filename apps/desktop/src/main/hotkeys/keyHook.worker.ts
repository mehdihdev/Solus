// The worker_threads entry point (built with `?nodeWorker`): all logic is in keyHookWorker.ts.
import { createRequire } from 'node:module'
import { parentPort } from 'node:worker_threads'
import { serveKeyHook } from './keyHookWorker'

// Non-literal so neither rollup (electron-vite bundles anything outside
// `dependencies`) nor a static scan ever inlines the native module.
const HOOK_MODULE = 'uiohook-napi'

if (parentPort) serveKeyHook(parentPort, () => createRequire(__filename)(HOOK_MODULE))
