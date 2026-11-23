// Shared by the OpenUI node scripts: bundles src/openui/library.tsx with esbuild and imports it,
// so the scripts use exactly the component library the app renders with.
import { build } from 'esbuild'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

export const root = join(dirname(fileURLToPath(import.meta.url)), '..')

export async function loadLibrary() {
  const out = mkdtempSync(join(tmpdir(), 'openui-lib-'))
  const bundle = join(out, 'library.mjs')
  try {
    await build({
      entryPoints: [join(root, 'src/openui/library.tsx')],
      bundle: true, platform: 'node', format: 'esm', outfile: bundle, jsx: 'automatic',
      loader: { '.css': 'empty' }, logLevel: 'error',
      nodePaths: [join(root, 'node_modules')],
    })
    const mod = await import(pathToFileURL(bundle).href)
    const core = await import(pathToFileURL(join(root, 'node_modules/@openuidev/react-lang/dist/index.mjs')).href)
    return { ...mod, core }
  } finally {
    rmSync(out, { recursive: true, force: true })
  }
}
