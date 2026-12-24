// Runs one command in a box: node box.mjs <rules.json> <seconds> <command...>
//
// The box is Anthropic's sandbox runtime. bot/code_tools.py writes the rules and explains
// them. Exit code 97: the box could not be built and the command never ran. 124: time was up.
import { spawn } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { BlockList, isIP } from 'node:net'

const [rulesPath, seconds, ...command] = process.argv.slice(2)
const quote = s => `'${s.replaceAll("'", `'\\''`)}'`

// An address written out as numbers is not checked by the runtime: refuse the private ones.
// Two lists: one holding both would match every IPv4 address against ::/8.
const local = { 4: new BlockList(), 6: new BlockList() }
for (const range of ['0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16',
  '172.16.0.0/12', '192.168.0.0/16', '224.0.0.0/3']) local[4].addSubnet(...split(range), 'ipv4')
for (const range of ['::/8', 'fc00::/7', 'fe80::/10', 'ff00::/8', '64:ff9b::/96'])
  local[6].addSubnet(...split(range), 'ipv6')
function split(range) {
  const [address, bits] = range.split('/')
  return [address, Number(bits)]
}

let SandboxManager, wrapped
try {
  ;({ SandboxManager } = await import('@anthropic-ai/sandbox-runtime'))
  // The runtime swaps the login in wherever its stand-in turns up in a request. In a message
  // the model would read the real one and could repeat it, and services quote other headers
  // back in their errors. So it is swapped only where it is the login: --selftest checks this.
  const { SentinelRegistry: { prototype: registry } } = await import(
    './node_modules/@anthropic-ai/sandbox-runtime/dist/sandbox/credential-sentinel.js')
  const swap = registry.substituteInHeaders
  registry.sentinelsForHost = () => [] // what it would replace in a body
  registry.substituteInHeaders = function (headers, ...where) {
    for (const [name, value] of Object.entries(headers)) {
      if (!/^(authorization|x-api-key)$/i.test(name) || !/^(Bearer )?[\w-]+$/.test(value)) continue
      const login = { [name]: value }
      swap.call(this, login, ...where)
      headers[name] = login[name]
    }
  }
  const rules = JSON.parse(readFileSync(rulesPath, 'utf8'))
  // Asked about each host no rule names. Anything public is allowed, and its traffic passes
  // through unopened: only the model's own address is opened, to swap the login in.
  const untouched = new Set()
  await SandboxManager.initialize(rules, async ({ host }) => {
    const name = host.replace(/^\[|\]$/g, '')
    if (isIP(name) && local[isIP(name)].check(name, `ipv${isIP(name)}`)) return false
    if (!untouched.has(host)) {
      untouched.add(host)
      rules.network.tlsTerminate.excludeDomains = [...untouched]
      SandboxManager.updateConfig(rules)
    }
    return true
  })
  // The relay for the fallback is on this machine, so the CLI must not go round the proxy to it.
  const relay = rules.network.allowedDomains[0].startsWith('127.') ? ['env', 'NO_PROXY=', 'no_proxy='] : []
  wrapped = await SandboxManager.wrapWithSandbox([...relay, ...command].map(quote).join(' '))
} catch (error) {
  console.error(`the box could not start: ${error?.message ?? error}`)
  process.exit(97)
}

// Its own process group, so that stopping it leaves nothing of it running.
const child = spawn(wrapped, { shell: '/bin/bash', stdio: 'inherit', detached: true })
const stop = code => {
  try { process.kill(-child.pid, 'SIGKILL') } catch { /* already gone */ }
  process.exit(code)
}
setTimeout(() => stop(124), Number(seconds) * 1000).unref()
for (const signal of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(signal, () => stop(143))
child.on('error', () => process.exit(97))
child.on('exit', async code => {
  // Tidying up waits for every open connection, and a stuck download would hold a finished
  // run here until its time was up.
  const tidied = SandboxManager.reset().catch(() => {})
  await Promise.race([tidied, new Promise(done => setTimeout(done, 3000))])
  process.exit(code ?? 1)
})
