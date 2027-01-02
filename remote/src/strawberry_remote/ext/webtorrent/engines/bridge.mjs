import { createInterface } from 'node:readline'
import { pathToFileURL } from 'node:url'

const [, , modulePath, downloadDir, maxLine] = process.argv
const HOST = '127.0.0.1'
// Torrents kept only for their file table, not held for playback or being read.
const KEEP_IDLE = 2
const MS_PER_SECOND = 1000
const MAX_LINE = Number(maxLine) || 1024 * 1024
const SERVER_PATH = '/webtorrent'

function send (message) {
  let line = JSON.stringify(message)
  if (Buffer.byteLength(line) >= MAX_LINE) {
    line = JSON.stringify({ id: message.id, ok: false, error: 'the answer is too large' })
  }
  process.stdout.write(line + '\n')
}

async function load () {
  try {
    const { default: WebTorrent } = await import(pathToFileURL(modulePath).href)
    if (typeof WebTorrent?.prototype?.createServer === 'function') return WebTorrent
    return 'the webtorrent library has no streaming server (too old?)'
  } catch (error) {
    return `the webtorrent library did not load (${error?.code ?? error?.name ?? 'error'})`
  }
}

const WebTorrent = await load()
if (typeof WebTorrent === 'string') {
  send({ ready: false, error: WebTorrent })
  process.stdout.end(() => process.exit(1))
  await new Promise(() => {})
}
const client = new WebTorrent()
// Binding limits peers. The hostname check rejects rebinding through a foreign Host.
const server = client.createServer({ hostname: HOST })
await new Promise((resolve) => server.listen(0, HOST, resolve))
const origin = `http://${HOST}:${server.address().port}`

// link -> promise of the torrent, while it is added or ready
const torrents = new Map()
// link -> { torrent, held, selected }; insertion order is least recently used first
const ready = new Map()
// info hash -> HTTP responses still open for it
const readers = new Map()

const noInformation = timeoutMs => new Error(
  `no torrent information arrived within ${+(timeoutMs / MS_PER_SECOND).toFixed(1)}` +
  ' seconds (no peers?)'
)

function touch (link) {
  const entry = ready.get(link)
  if (!entry) return undefined
  ready.delete(link)
  ready.set(link, entry)
  return entry
}

function forget (link) {
  torrents.delete(link)
  ready.delete(link)
}

function open (link, timeoutMs) {
  const known = torrents.get(link)
  if (known) {
    touch(link)
    return known
  }
  const opened = new Promise((resolve, reject) => {
    const torrent = client.add(link, {
      path: downloadDir,
      deselect: true,
      destroyStoreOnDestroy: true
    })
    const fail = error => {
      clearTimeout(timer)
      forget(link)
      if (!torrent.destroyed) torrent.destroy({ destroyStore: true })
      reject(error)
    }
    const timer = setTimeout(() => fail(noInformation(timeoutMs)), timeoutMs)
    torrent.once('error', fail)
    torrent.once('ready', () => {
      if (torrent.destroyed) return
      clearTimeout(timer)
      ready.set(link, { torrent, held: false, selected: new Set() })
      retire()
      resolve(torrent)
    })
  })
  torrents.set(link, opened)
  opened.catch(() => torrents.delete(link))
  return opened
}

// Answer within the request's own budget, even if an earlier request added the torrent.
function within (promise, timeoutMs) {
  let timer
  const late = new Promise((resolve, reject) => {
    timer = setTimeout(() => reject(noInformation(timeoutMs)), timeoutMs)
  })
  return Promise.race([promise, late]).finally(() => clearTimeout(timer))
}

const reading = entry => (readers.get(entry.torrent.infoHash) ?? 0) > 0

function retire () {
  const idle = [...ready].filter(([, entry]) => !entry.held && !reading(entry))
  for (const [link, entry] of idle.slice(0, Math.max(0, idle.length - KEEP_IDLE))) {
    forget(link)
    entry.torrent.destroy({ destroyStore: true })
  }
}

function linkOf (infoHash) {
  for (const [link, entry] of ready) if (entry.torrent.infoHash === infoHash) return link
  return undefined
}

function watchReaders (http) {
  const base = server.pathname ?? SERVER_PATH
  http.on('request', (request, response) => {
    const path = new URL(request.url, origin).pathname
    if (!path.startsWith(base + '/')) return
    const infoHash = path.slice(base.length + 1).split('/')[0]
    readers.set(infoHash, (readers.get(infoHash) ?? 0) + 1)
    const link = linkOf(infoHash)
    if (link) touch(link)
    response.once('close', () => {
      const left = (readers.get(infoHash) ?? 1) - 1
      if (left > 0) readers.set(infoHash, left)
      else readers.delete(infoHash)
      const still = linkOf(infoHash)
      if (still) touch(still)
      retire()
    })
  })
}
// Libraries whose server has no Node HTTP server to watch rely on release alone.
if (typeof server.server?.on === 'function') watchReaders(server.server)

let stopping
function shutdown () {
  stopping ??= new Promise(resolve => client.destroy(resolve))
  return stopping
}

const filesOf = torrent => torrent.files.map(({ path, length }, index) => ({
  index, path, length
}))

function urlOf (torrent, index) {
  const file = Number.isInteger(index) ? torrent.files[index] : undefined
  if (!file) throw new Error(`the torrent has no file number ${index}`)
  return { file, url: origin + file.streamURL }
}

const operations = {
  async inspect ({ link, timeoutMs }) {
    const torrent = await within(open(link, timeoutMs), timeoutMs)
    return { infoHash: torrent.infoHash, name: torrent.name, files: filesOf(torrent) }
  },
  async stream ({ link, index, subtitles = [], timeoutMs }) {
    const torrent = await within(open(link, timeoutMs), timeoutMs)
    const entry = touch(link)
    if (!entry) throw new Error('the torrent was closed')
    const { file, url } = urlOf(torrent, index)
    // Every file asked for stays selected until the torrent is let go: the next
    // episode opened ahead must not stop the one playing from downloading.
    if (!entry.selected.has(index)) {
      file.select()
      entry.selected.add(index)
    }
    // Held only once the selection stands: a request that fails holds nothing.
    entry.held = true
    // Subtitles are read on demand; a missing one never costs the video.
    const found = []
    for (const number of subtitles) {
      try {
        found.push({ index: number, url: urlOf(torrent, number).url })
      } catch {
        console.error('subtitle file missing')
      }
    }
    return { url, subtitles: found }
  },
  async release ({ link }) {
    const entry = touch(link)
    if (entry) {
      entry.held = false
      for (const index of entry.selected) entry.torrent.files[index]?.deselect()
      entry.selected.clear()
      retire()
    }
    return {}
  },
  async stop () {
    await shutdown()
    return {}
  }
}

const input = createInterface({ input: process.stdin })
input.on('line', async (line) => {
  let request
  try { request = JSON.parse(line) } catch {
    console.error('invalid bridge request')
    return
  }
  try {
    const operation = Object.hasOwn(operations, request.op) && operations[request.op]
    if (!operation) throw new Error(`unknown operation ${request.op}`)
    send({ id: request.id, ok: true, ...(await operation(request)) })
    if (request.op === 'stop') input.close()
  } catch (error) {
    send({ id: request.id, ok: false, error: String(error?.message ?? error) })
  }
}).on('close', async () => {
  await shutdown()
  process.stdout.end(() => process.exit(0))
})

send({ ready: true })
