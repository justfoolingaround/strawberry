//! The clients a node knows: each has a name, a token of its own and limits.
//!
//! They come from a JSON file (`{"clients": [...]}`) that holds only the SHA-256 of each token,
//! so the file gives nobody access. Tokens are long and random (see [`new_token`]): a slow,
//! salted hash would protect them no better.

use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};

use rand::Rng;
use rand::distr::Alphanumeric;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use straw_protocol::ClientInfo;

/// Letters and digits in a token: over 250 bits.
const TOKEN_LENGTH: usize = 43;

/// A client and what it may do, as the node's list of clients has it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ClientSpec {
    /// What logs and the client itself call it.
    pub name: String,
    /// The SHA-256 of its token, in lowercase hexadecimal.
    pub token_sha256: String,
    /// Sessions it may have at once; none given: any number.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sessions: Option<u32>,
    /// Sessions with a picture it may have at once; none given: any number.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub streams: Option<u32>,
    /// Whether it may play files of the node's media folders.
    #[serde(default)]
    pub local_files: bool,
    /// Whether it may drain the node.
    #[serde(default)]
    pub operator: bool,
}

impl ClientSpec {
    /// A client with this token and no limits, but without local files or the node's controls.
    #[must_use]
    pub fn new(name: impl Into<String>, token: &str) -> Self {
        Self {
            name: name.into(),
            token_sha256: hash(token.as_bytes()),
            sessions: None,
            streams: None,
            local_files: false,
            operator: false,
        }
    }

    /// The same client, trusted with the media folders and with draining the node.
    #[must_use]
    pub fn trusted(mut self) -> Self {
        self.local_files = true;
        self.operator = true;
        self
    }

    pub(crate) fn info(&self) -> ClientInfo {
        ClientInfo {
            name: self.name.clone(),
            sessions: self.sessions,
            streams: self.streams,
            local_files: self.local_files,
            operator: self.operator,
        }
    }
}

/// A new random token.
#[must_use]
pub fn new_token() -> String {
    rand::rng().sample_iter(&Alphanumeric).take(TOKEN_LENGTH).map(char::from).collect()
}

pub(crate) fn hash(token: &[u8]) -> String {
    format!("{:x}", Sha256::digest(token))
}

/// What is wrong with a list of clients.
#[derive(Debug, thiserror::Error)]
pub enum ClientsError {
    /// The file could not be read or written.
    #[error("{path}: {source}")]
    File {
        /// The file.
        path: PathBuf,
        /// The underlying error.
        source: std::io::Error,
    },
    /// The file does not hold a list of clients.
    #[error("{path} is not a list of clients: {source}")]
    Format {
        /// The file.
        path: PathBuf,
        /// What does not fit.
        source: serde_json::Error,
    },
    /// Two clients of one name: they could not be told apart.
    #[error("there are two clients named {0}")]
    SameName(String),
    /// Two clients of one token: which of them is asking could not be told.
    #[error("{0} has the same token as another client")]
    SameToken(String),
    /// Not a name.
    #[error("a client needs a name")]
    NoName,
    /// The hash cannot be one.
    #[error("the tokenSha256 of {0} is not 64 lowercase hexadecimal digits")]
    BadHash(String),
    /// Nobody could use the node.
    #[error("there are no clients")]
    None,
}

#[derive(Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct File {
    clients: Vec<ClientSpec>,
}

/// Checks that the clients can be told apart.
pub(crate) fn check(clients: &[ClientSpec]) -> Result<(), ClientsError> {
    for (n, client) in clients.iter().enumerate() {
        if client.name.trim().is_empty() {
            return Err(ClientsError::NoName);
        }
        let digits = client.token_sha256.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
        if client.token_sha256.len() != 64 || !digits {
            return Err(ClientsError::BadHash(client.name.clone()));
        }
        for earlier in &clients[..n] {
            if earlier.name == client.name {
                return Err(ClientsError::SameName(client.name.clone()));
            }
            if earlier.token_sha256 == client.token_sha256 {
                return Err(ClientsError::SameToken(client.name.clone()));
            }
        }
    }
    Ok(())
}

/// The clients listed in `path`.
///
/// # Errors
/// If it cannot be read, is not such a list, or the clients cannot be told apart.
pub fn read_clients(path: &Path) -> Result<Vec<ClientSpec>, ClientsError> {
    let bytes = std::fs::read(path).map_err(|source| ClientsError::File { path: path.into(), source })?;
    let file: File =
        serde_json::from_slice(&bytes).map_err(|source| ClientsError::Format { path: path.into(), source })?;
    check(&file.clients)?;
    Ok(file.clients)
}

/// Adds `client` to the list in `path`, which is made if there is none.
///
/// # Errors
/// As [`read_clients`]; the file is then as it was.
pub fn add_client(path: &Path, client: ClientSpec) -> Result<(), ClientsError> {
    let file_error = |source| ClientsError::File { path: path.into(), source };
    let mut clients = if path.exists() { read_clients(path)? } else { Vec::new() };
    clients.push(client);
    check(&clients)?;
    let mut text = serde_json::to_string_pretty(&File { clients }).unwrap_or_default();
    text.push('\n');
    let mut partial = path.as_os_str().to_owned();
    partial.push(".part");
    let partial = PathBuf::from(partial);
    let write = || {
        let mut file =
            std::fs::OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(&partial)?;
        file.write_all(text.as_bytes())?;
        file.sync_all()?;
        std::fs::rename(&partial, path)
    };
    write().map_err(file_error)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tokens_are_hashed_and_never_repeat() {
        let (one, two) = (new_token(), new_token());
        assert_ne!(one, two);
        assert_eq!(hash(b"abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        assert!(!format!("{:?}", ClientSpec::new("a", &one)).contains(&one));
    }

    #[test]
    fn a_list_grows_and_reads_back() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("clients.json");
        let mut first = ClientSpec::new("web", "one");
        first.streams = Some(2);
        add_client(&path, first.clone()).unwrap();
        add_client(&path, ClientSpec::new("bot", "two").trusted()).unwrap();
        let read = read_clients(&path).unwrap();
        assert_eq!((&read[0], read[1].name.as_str(), read[1].local_files), (&first, "bot", true));
        assert!(!std::fs::read_to_string(&path).unwrap().contains("\"two\""), "only hashes are kept");
        let before = std::fs::read(&path).unwrap();
        assert!(matches!(add_client(&path, ClientSpec::new("web", "three")), Err(ClientsError::SameName(_))));
        assert!(matches!(add_client(&path, ClientSpec::new("new", "one")), Err(ClientsError::SameToken(_))));
        assert_eq!(std::fs::read(&path).unwrap(), before, "a refused client changes nothing");
    }

    #[test]
    fn broken_lists_are_refused() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("clients.json");
        assert!(matches!(read_clients(&path), Err(ClientsError::File { .. })));
        std::fs::write(&path, r#"{"clients": [{"name": "a", "tokenSha256": "abc"}]}"#).unwrap();
        assert!(matches!(read_clients(&path), Err(ClientsError::BadHash(_))));
        std::fs::write(&path, r#"{"clients": [{"name": "a", "tokenSha256": "abc", "stream": 1}]}"#).unwrap();
        assert!(matches!(read_clients(&path), Err(ClientsError::Format { .. })), "a misspelt limit is no limit");
    }
}
