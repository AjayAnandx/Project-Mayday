// Contract check: parses OpenUI Lang specs (from the Python builder) with the REAL parser and
// the REAL component library, and fails on any parse error, unresolved/orphaned reference or
// dropped component. Usage: node scripts/openui-contract.mjs <specs.json>
// specs.json = [{"name": "...", "lang": "..."}]
import { readFileSync } from 'node:fs'
import { loadLibrary } from './openui-lib.mjs'

const { library, core } = await loadLibrary()
const parser = core.createParser(library.toJSONSchema(), library.root)

function count(node, acc) {
  acc ??= { elements: 0, types: new Set() }
  if (Array.isArray(node)) node.forEach(n => count(n, acc))
  else if (node && typeof node === 'object') {
    if (node.type === 'element') {
      acc.elements++; acc.types.add(node.typeName)
      Object.values(node.props ?? {}).forEach(v => count(v, acc))
    } else {
      // plain objects (e.g. Tabs' {label, children}) can hold components too
      Object.values(node).forEach(v => count(v, acc))
    }
  }
  return acc
}

const specs = JSON.parse(readFileSync(process.argv[2], 'utf8'))
let failed = 0
const report = []
for (const s of specs) {
  const r = parser.parse(s.lang)
  const statements = s.lang.split('\n').filter(l => /^\s*\w+\s*=/.test(l)).length
  const c = count(r.root)
  const problems = [
    ...r.meta.errors.map(e => `error: ${JSON.stringify(e)}`),
    ...(r.meta.unresolved.length ? [`unresolved: ${r.meta.unresolved.join(',')}`] : []),
    ...(r.meta.orphaned.length ? [`orphaned: ${r.meta.orphaned.join(',')}`] : []),
    ...(r.meta.incomplete ? ['incomplete'] : []),
    // Fewer rendered than written = a statement was dropped. More is fine: components may be
    // written inline, e.g. Items([Item(...), Item(...)]) is one statement but three components.
    ...(c.elements < statements ? [`rendered ${c.elements} of ${statements} components`] : []),
  ]
  if (problems.length) failed++
  report.push({ name: s.name, ok: !problems.length, problems, root: r.root })
}
console.log(JSON.stringify({ failed, report }))
process.exit(failed ? 1 : 0)
