import { createInterface } from 'node:readline'
import { pathToFileURL } from 'node:url'

const [, , modulePath, downloadDir] = process.argv
const HOST = '127.0.0.1'
const KEEP_TORRENTS = 2
const MS_PER_SECOND = 1000

const { default: WebTorrent } = await import(pathToFileURL(modulePath).href)
const client = new WebTorrent()
// Binding limits peers. The hostname check rejects rebinding through a foreign Host.
const server = client.createServer({ hostname: HOST })
await new Promise((resolve) => server.listen(0, HOST, resolve))
const origin = `http://${HOST}:${server.address().port}`

const active = new Map()
const torrents = new Map()

function send (message) {
  process.stdout.write(JSON.stringify(message) + '\n')
}

function open (link, timeoutMs) {
  const known = torrents.get(link)
  if (known) return known
  const opened = new Promise((resolve, reject) => {
    const torrent = client.add(link, {
      path: downloadDir,
      deselect: true,
      destroyStoreOnDestroy: true
    })
    const fail = error => {
      clearTimeout(timer)
      torrents.delete(link)
      active.delete(link)
      if (!torrent.destroyed) torrent.destroy({ destroyStore: true })
      reject(error)
    }
    const seconds = +(timeoutMs / MS_PER_SECOND).toFixed(1)
    const timer = setTimeout(() => fail(new Error(
      `no torrent information arrived within ${seconds} seconds (no peers?)`
    )), timeoutMs)
    torrent.once('error', fail)
    torrent.once('ready', () => {
      if (torrent.destroyed) return
      clearTimeout(timer)
      active.set(link, torrent)
      retire()
      resolve(torrent)
    })
  })
  torrents.set(link, opened)
  opened.catch(() => torrents.delete(link))
  return opened
}

function retire () {
  for (const [link, torrent] of active) {
    if (active.size <= KEEP_TORRENTS) break
    active.delete(link)
    torrents.delete(link)
    torrent.destroy({ destroyStore: true })
  }
}

let stopping
function shutdown () {
  stopping ??= new Promise(resolve => client.destroy(resolve))
  return stopping
}

const filesOf = torrent => torrent.files.map(({ path, length }, index) => ({
  index, path, length
}))

const operations = {
  async inspect ({ link, timeoutMs }) {
    const torrent = await open(link, timeoutMs)
    return { infoHash: torrent.infoHash, name: torrent.name, files: filesOf(torrent) }
  },
  async stream ({ link, index, timeoutMs }) {
    const torrent = await open(link, timeoutMs)
    const file = torrent.files[index]
    if (!file) throw new Error(`the torrent has no file number ${index}`)
    file.select()
    return { url: origin + file.streamURL }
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
