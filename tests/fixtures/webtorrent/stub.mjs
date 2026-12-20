// A stand-in for the webtorrent library: the same few calls the bridge makes, no network.
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'

class Torrent extends EventEmitter {
  constructor (link) {
    super()
    this.destroyed = false
    console.error('torrent added')
    this.infoHash = 'a'.repeat(40)
    this.name = 'Stub'
    this.files = ['Stub/Movie.mkv', 'Stub/Movie.en.srt', 'Stub/readme.txt'].map((path, i) => ({
      path,
      length: 1000 * (i + 1),
      selected: false,
      select () { this.selected = true },
      get streamURL () { return `/webtorrent/${'a'.repeat(40)}/${path}` }
    }))
    if (link === 'late') queueMicrotask(() => {
      this.emit('error', new Error('failed before ready'))
      this.emit('ready')
    })
    else if (link.includes('broken')) queueMicrotask(() => this.emit('error', new Error('bad torrent')))
    else if (!link.includes('silent')) queueMicrotask(() => this.emit('ready'))
  }

  destroy ({ destroyStore }) {
    assert.equal(destroyStore, true)
    assert.equal(this.destroyed, false)
    this.destroyed = true
    console.error('torrent destroyed')
  }
}

export default class WebTorrent {
  torrents = []
  createServer ({ hostname }) {
    assert.equal(hostname, '127.0.0.1')
    return {
      listen (port, host, done) {
        assert.equal(host, '127.0.0.1')
        assert.equal(port, 0)
        done()
      },
      address () { return { port: 4242 } }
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
    for (const torrent of this.torrents) {
      if (!torrent.destroyed) torrent.destroy({ destroyStore: true })
    }
    setImmediate(() => {
      console.error('client destroyed')
      done()
    })
  }
}
