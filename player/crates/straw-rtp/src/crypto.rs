use crate::Error;
use aes_gcm::{Aes256Gcm, KeyInit, aead::AeadInPlace};
use chacha20poly1305::XChaCha20Poly1305;

/// Negotiated rtpsize mode.
#[derive(Clone, Copy)]
pub enum Mode {
    /// aead_aes256_gcm_rtpsize.
    Aes,
    /// aead_xchacha20_poly1305_rtpsize.
    XChaCha,
}

enum Cipher {
    Aes(Box<Aes256Gcm>),
    XChaCha(XChaCha20Poly1305),
}

/// One nonce sequence shared across audio, video, reports and RTX.
pub struct Transport {
    cipher: Cipher,
    next: u32,
    remaining: u64,
}

impl Transport {
    /// Supply a fresh session key and first counter (Python starts at 0x8000_0001).
    #[must_use]
    pub fn new(mode: Mode, key: &[u8; 32], first: u32) -> Self {
        let cipher = match mode {
            Mode::Aes => Cipher::Aes(Box::new(Aes256Gcm::new(key.into()))),
            Mode::XChaCha => Cipher::XChaCha(XChaCha20Poly1305::new(key.into())),
        };
        Self { cipher, next: first, remaining: 1 << 32 }
    }

    fn seal(&mut self, mut data: Vec<u8>, clear: usize) -> Result<Vec<u8>, Error> {
        if data.len() < clear {
            return Err(Error::Invalid);
        }
        self.remaining = self.remaining.checked_sub(1).ok_or(Error::Exhausted)?;
        let mut nonce = [0; 24];
        nonce[..4].copy_from_slice(&self.next.to_le_bytes());
        self.next = self.next.wrapping_add(1);
        let (aad, body) = data.split_at_mut(clear);
        let tag = match &self.cipher {
            Cipher::Aes(c) => c.encrypt_in_place_detached((&nonce[..12]).into(), aad, body),
            Cipher::XChaCha(c) => c.encrypt_in_place_detached((&nonce).into(), aad, body),
        }
        .map_err(|_| Error::Crypto)?;
        data.extend(tag);
        data.extend_from_slice(&nonce[..4]);
        Ok(data)
    }

    /// Authenticate the fixed header, CSRCs and extension preamble.
    pub fn seal_rtp(&mut self, data: Vec<u8>) -> Result<Vec<u8>, Error> {
        let first = *data.first().ok_or(Error::Invalid)?;
        self.seal(data, 12 + 4 * usize::from(first & 15) + 4 * usize::from(first & 16 != 0))
    }

    /// Authenticate the first eight control bytes.
    pub fn seal_rtcp(&mut self, data: Vec<u8>) -> Result<Vec<u8>, Error> {
        self.seal(data, 8)
    }

    /// Return the entire authenticated RTCP packet, including its clear prefix.
    pub fn open_rtcp(&self, packet: &[u8]) -> Result<Vec<u8>, Error> {
        if packet.len() < 28 {
            return Err(Error::Invalid);
        }
        let (message, suffix) = packet.split_at(packet.len() - 4);
        let mut nonce = [0; 24];
        nonce[..4].copy_from_slice(suffix);
        let (data, tag) = message.split_at(message.len() - 16);
        let mut out = data.to_vec();
        let (aad, body) = out.split_at_mut(8);
        match &self.cipher {
            Cipher::Aes(c) => c.decrypt_in_place_detached((&nonce[..12]).into(), aad, body, tag.into()),
            Cipher::XChaCha(c) => c.decrypt_in_place_detached((&nonce).into(), aad, body, tag.into()),
        }
        .map_err(|_| Error::Crypto)?;
        Ok(out)
    }
}

#[test]
fn refuses_counter_reuse() {
    let mut transport = Transport::new(Mode::Aes, &[0; 32], 0);
    transport.remaining = 1;
    transport.seal_rtcp(vec![0; 8]).unwrap();
    assert!(matches!(transport.seal_rtcp(vec![0; 8]), Err(Error::Exhausted)));
}
