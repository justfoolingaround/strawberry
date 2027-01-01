// A stand-in for the webtorrent library: the same few calls the bridge makes, no network.
// Links are test words: `silent` never gets metadata, `broken` fails, `slow` files are
// served forever, `huge` has many files, `noisy` prints long lines, `wedge` blocks Node,
// `picky` refuses to select its fourth file.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { EventEmitter } from 'node:events'
import http from 'node:http'

await new Promise(resolve => setTimeout(resolve, Number(process.env.STUB_START_DELAY_MS ?? 0)))

const PATH = '/webtorrent'
const label = link => /^[A-Za-z]+$/.test(link) ? ` ${link}` : ''
// The bytes of file `index` of every stub torrent: easy to check, different per file.
const byteAt = (index, offset) => (offset * 7 + index) % 251

function filesFor (link) {
  if (link.includes('huge')) {
    return Array.from({ length: 1000 }, (_, i) => `Stub/${'long name '.repeat(8)}${i}.mkv`)
  }
  return ['Stub/Movie.mkv', 'Stub/Movie.en.srt', 'Stub/readme.txt', 'Stub/Extra.mkv']
}

class Torrent extends EventEmitter {
  constructor (link) {
    super()
    this.link = link
    this.destroyed = false
    console.error(`torrent added${label(link)}`)
    this.infoHash = createHash('sha1').update(link).digest('hex')
    this.name = 'Stub'
    const hash = this.infoHash
    this.files = filesFor(link).map((path, i) => ({
      path,
      length: 1000 * (i + 1),
      select () {
        if (link.includes('picky') && i === 3) throw new Error('cannot select that file')
        console.error(`file ${i} selected`)
      },
      deselect () { console.error(`file ${i} deselected`) },
      get streamURL () {
        return `${PATH}/${hash}/${path.split('/').map(encodeURIComponent).join('/')}`
      }
    }))
    if (link === 'late') {
      queueMicrotask(() => {
        this.emit('error', new Error('failed before ready'))
        this.emit('ready')
      })
    } else if (link.includes('broken')) {
      queueMicrotask(() => this.emit('error', new Error(
        `bad torrent ${link} from udp://tracker.example:1337/announce?key=SECRET`
      )))
    } else if (link.includes('wedge')) {
      queueMicrotask(() => { for (;;);})
    } else if (!link.includes('silent')) {
      if (link.includes('noisy')) {
        process.stdout.write('x'.repeat(300_000) + '\n')
        console.error('y'.repeat(300_000))
      }
      queueMicrotask(() => this.emit('ready'))
    }
  }

  destroy ({ destroyStore }) {
    assert.equal(destroyStore, true)
    assert.equal(this.destroyed, false)
    this.destroyed = true
    console.error(`torrent destroyed${label(this.link)}`)
  }
}

function serve (client, request, response) {
  const [hash, ...parts] = new URL(request.url, 'http://x').pathname
    .slice(PATH.length + 1).split('/')
  const torrent = client.torrents.find(t => t.infoHash === hash && !t.destroyed)
  const path = parts.map(decodeURIComponent).join('/')
  const index = torrent?.files.findIndex(f => f.path === path) ?? -1
  if (index < 0) {
    response.writeHead(404).end()
    return
  }
  const { length } = torrent.files[index]
  const [, first, last] = /bytes=(\d*)-(\d*)/.exec(request.headers.range ?? '') ?? []
  const start = Number(first || 0)
  const end = last ? Math.min(Number(last), length - 1) : length - 1
  const body = Buffer.from(Array.from({ length: end - start + 1 }, (_, k) => byteAt(index, start + k)))
  const headers = { 'Content-Length': body.length, 'Accept-Ranges': 'bytes' }
  if (request.headers.range) headers['Content-Range'] = `bytes ${start}-${end}/${length}`
  response.writeHead(request.headers.range ? 206 : 200, headers)
  if (torrent.link.includes('slow')) response.write(body.subarray(0, 10))
  else response.end(body)
}

export default class WebTorrent {
  torrents = []
  createServer ({ hostname }) {
    assert.equal(hostname, '127.0.0.1')
    const server = http.createServer((request, response) => serve(this, request, response))
    return {
      server,
      pathname: PATH,
      listen (port, host, done) {
        assert.equal(host, '127.0.0.1')
        assert.equal(port, 0)
        server.listen(port, host, done)
      },
      address () { return server.address() }
    }
  }

  add (link, options) {
    assert.equal(options.destroyStoreOnDestroy, true)
    assert.equal(options.deselect, true)
    if (link === 'throw' && !this.refused) {
      this.refused = true
      throw new Error('invalid link')
    }
    if (link === 'crash') process.exit(1)
    const torrent = new Torrent(link)
    this.torrents.push(torrent)
    return torrent
  }

  destroy (done) {
    console.error('client destroying')
    for (const torrent of this.torrents) {
      if (!torrent.destroyed) torrent.destroy({ destroyStore: true })
    }
    setImmediate(() => {
      console.error('client destroyed')
      done()
    })
  }
}
